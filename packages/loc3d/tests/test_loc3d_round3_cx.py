"""3D-P0 第 3 轮:RES 独立核验反例的闭环测试
(``research/navbench/p3d/v1_counterexamples.py`` @e31a70d2)。

每条用 RES 的场景和「期望」(expect)原样;只把请求翻成 ``loc3d/3`` 工程模式。代理端的反例
(``shadow_*``、代理摘要缓存)在 ``packages/robot-agent/tests/test_3dp0r3_cx.py``。
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("scipy")
pytest.importorskip("small_gicp")

sys.path.insert(0, str(Path(__file__).parent))

import loc3dreq
import synth
from nexwar_loc3d import engine as ENG
from nexwar_loc3d import evidence as EV
from nexwar_loc3d.budget import Budget
from nexwar_loc3d.engine import U3Engine
from nexwar_loc3d.mapident import MapIdentityError, d81_digest, migrate_legacy, snapshot
from nexwar_loc3d.mapmodel import manifest_digest
from nexwar_loc3d.query import motion_proof
from nexwar_loc3d.sources import RingSource
from test_loc3d_engine import BBS2, TRUTH, FakeSource, run

TRUST = {"verified": True, "source": "test"}


# ------------------------------------------------------------------ 世界(照 RES)
def hall_world(L=240.0, W=8.0, period=8.0):
    """长厅,两侧每 8 m 一对一样的柱子 → 很多一模一样的地方(构造)。"""
    xs = np.arange(0, L + 1e-9, 0.1)
    zs = np.arange(0, 3.0 + 1e-9, 0.1)
    X, Z = np.meshgrid(xs, zs)
    pts = [np.c_[X.ravel(), np.zeros(X.size), Z.ravel()], np.c_[X.ravel(), np.full(X.size, W),
                                                                 Z.ravel()]]
    ys = np.arange(0, W + 1e-9, 0.1)
    Y, Z2 = np.meshgrid(ys, zs)
    pts += [np.c_[np.zeros(Y.size), Y.ravel(), Z2.ravel()],
            np.c_[np.full(Y.size, L), Y.ravel(), Z2.ravel()]]
    obst = []
    for x in np.arange(period, L - 1e-9, period):
        for y0 in (0.6, W - 1.2):
            obst.append((x - 0.3, y0, x + 0.3, y0 + 0.6))
    for b in obst:
        pts.append(np.asarray(synth._box(*b, 3.0), float))
    FX, FY = np.meshgrid(np.arange(0, L, 0.5), np.arange(0, W, 0.5))
    pts.append(np.c_[FX.ravel(), FY.ravel(), np.zeros(FX.size)])
    return np.vstack(pts), (0.0, 0.0, L, W), obst


def write_world(d, world):
    from nexwar_localizer.frames import Frames
    from nexwar_localizer.slioloc import write_pcd
    d.mkdir(parents=True, exist_ok=True)
    P, (x0, y0, x1, y1), obst = world
    write_pcd(d / "superlio_map.pcd", P.astype(np.float32))
    Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
           sensor_height=0.5).save(d / "frames.json")
    R = synth.RES_FLOOR
    ox, oy = x0 - 1.0, y0 - 1.0
    w, h = int(round((x1 - x0 + 2.0) / R)), int(round((y1 - y0 + 2.0) / R))
    X = ox + (np.arange(w) + 0.5) * R
    Y = oy + (h - 1 - np.arange(h) + 0.5) * R
    XX, YY = np.meshgrid(X, Y)
    inside = (XX > x0) & (XX < x1) & (YY > y0) & (YY < y1)
    wall = inside & (np.minimum.reduce([XX - x0, x1 - XX, YY - y0, y1 - YY]) < 0.15)
    ob = np.zeros_like(inside)
    for a, c0, b, d0 in obst:
        ob |= (XX >= a - 0.1) & (XX <= b + 0.1) & (YY >= c0 - 0.1) & (YY <= d0 + 0.1)
    img = np.full((h, w), 205, np.uint8)
    img[inside] = 254
    img[wall | ob] = 0
    (d / "floor.pgm").write_bytes(f"P5\n{w} {h}\n255\n".encode() + img.tobytes())
    (d / "floor.yaml").write_text(f"image: floor.pgm\nresolution: {R}\norigin: [{ox}, {oy}, 0.0]\n"
                                  "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n",
                                  encoding="utf-8")
    (d / "build.json").write_text(json.dumps({"synthetic": "research-v1"}), encoding="utf-8")
    return d, P


@pytest.fixture(scope="module")
def maps(tmp_path_factory):
    root = tmp_path_factory.mktemp("loc3d-r3")
    room, P = synth.write_map(root / "room", "room")
    return {"room": (room, P), "root": root}


@pytest.fixture(scope="module")
def hall(maps):
    return write_world(maps["root"] / "hall", hall_world())


@pytest.fixture(scope="module")
def engine(maps):
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache", threads=2, bbs_cli2=BBS2)
    yield e
    e.close()


def _found_or_escalated(out, truth, tol=0.5):
    f = out["forms"]["L"]
    pos = f["position"]
    if pos.get("x") is not None:
        err = math.hypot(pos["x"] - truth[0], pos["y"] - truth[1])
        if err <= tol:
            return True, err
    # 没找到:要么升级全局,要么不给种子 / 位置不记有效(不冒充)
    return (out["escalate"] or {}).get("to") == "global" and f["seed"] is None, None


# ------------------------------------------------------------------ 局部(RES 第 2 项)
def test_cx_local_topk_truncation_长厅柱阵_窗口内能找到(engine, hall):
    """RES:正确位姿在先验 2.5 m 处(半径 3 m 内),局部应找到(≤ 0.5 m)或明确报告没找到。"""
    d, Ph = hall
    truth = (124.0, 4.0, 0.0)
    out = run(engine, d, FakeSource(Ph, truth), level="local", prior=[126.5, 4.0, 0.0],
              local_radius_m=3.0, yaw_half_deg=30.0, trust=TRUST, forms=["L"])
    ok, err = _found_or_escalated(out, truth)
    assert ok, (out["forms"]["L"]["position"], out["escalate"])
    assert err is not None and err <= 0.5          # 窗口里的前 K 不再被窗口外挤掉:真的找到


@pytest.mark.parametrize("tag,prior,radius,yh", [
    ("prior_4.5m_off", (128.5, 4.0, 0.0), 5.0, 30.0),
    ("prior_yaw40_off", (125.0, 4.0, 40.0), 3.0, 60.0),
])
def test_cx_local_topk_hard(engine, hall, tag, prior, radius, yh):
    d, Ph = hall
    truth = (124.0, 4.0, 0.0)
    out = run(engine, d, FakeSource(Ph, truth), level="local", prior=list(prior),
              local_radius_m=radius, yaw_half_deg=yh, trust=TRUST, forms=["L"])
    ok, err = _found_or_escalated(out, truth)
    assert ok and err is not None and err <= 0.5, (tag, out["forms"]["L"]["position"],
                                                   out["escalate"])


@pytest.mark.parametrize("prior", [(3.0, 15.0, 0.0), (14.5, 9.0, 35.0), (12.0, 11.5, 35.0)])
def test_cx_local_outside_radius_escape_出窗的解不报成局部解(engine, maps, prior):
    room, P = maps["room"]
    radius = 2.0
    out = run(engine, room, FakeSource(P, TRUTH), level="local", prior=list(prior),
              local_radius_m=radius, yaw_half_deg=30.0, trust=TRUST, forms=["L"])
    f = out["forms"]["L"]
    pos = f["position"]
    if pos.get("x") is not None:
        assert math.hypot(pos["x"] - prior[0], pos["y"] - prior[1]) <= radius + 1e-6
        yaw = f["heading"]["yaw_deg"]
        assert abs((yaw - prior[2] + 180) % 360 - 180) <= 30.0 + 1e-6
    per = f["search"]["per_source"]
    dropped = sum((per[k].get("window_check") or {}).get("out_of_window", 0) for k in per)
    if dropped:
        assert f["search"]["per_source"]["T3"]["window_check"] is not None   # 丢了多少有记录


# ------------------------------------------------------------------ 截止(RES 第 4 项)
def test_cx_deadline_wallclock_forward_墙钟前跳不误作废(engine, maps, monkeypatch):
    room, P = maps["room"]
    loc3dreq.warm(engine, room)
    real, n = time.time, {"n": 0}

    def fwd():
        n["n"] += 1
        return real() + (0 if n["n"] == 1 else 300.0)
    monkeypatch.setattr(ENG.time, "time", fwd)
    out = run(engine, room, FakeSource(P, TRUTH), forms=["S"], deadline_s=120.0)
    assert out["status"] == "done", (out["void"], out["reason"])


def test_cx_deadline_wallclock_backward_墙钟后跳截止照样生效(engine, maps, monkeypatch):
    room, P = maps["room"]
    loc3dreq.warm(engine, room)
    real, n = time.time, {"n": 0}

    def back():
        n["n"] += 1
        return real() - (0 if n["n"] == 1 else 3600.0)
    monkeypatch.setattr(ENG.time, "time", back)
    t0 = time.monotonic()
    out = run(engine, room, FakeSource(P, TRUTH), forms=["S", "L"], deadline_s=0.1)
    took = time.monotonic() - t0
    assert out["status"] == "void" and out["void"] == "timeout" and out["forms"] == {}, took


def test_cx_t5_hang_overruns_deadline_卡死的T5不拖过截止(maps, tmp_path):
    room, P = maps["room"]
    fake = tmp_path / "bbs_hang.sh"
    fake.write_text("#!/bin/sh\nexec sleep 1000\n")
    fake.chmod(0o755)
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache-hang", threads=2, bbs_cli2=str(fake))
    try:
        loc3dreq.warm(e, room)
        t0 = time.monotonic()
        out = run(e, room, FakeSource(P, TRUTH), forms=["S"], deadline_s=3.0)
        took = time.monotonic() - t0
        assert took <= 3.0 + 1.0, took                       # 截止 + 一步以内
        assert out["status"] == "void" or \
            out["forms"]["S"]["search"]["per_source"]["T5"]["status"] == "TIMEOUT"
        p = e._bundle.t5._p
        assert p is None or p.poll() is not None              # 子进程杀了
    finally:
        e.close()


def test_cx_截止不够跑T5_记NOT_RUN不补时(maps):
    from nexwar_loc3d.candidates import T5BbsWin
    t5 = object.__new__(T5BbsWin)
    r = T5BbsWin.run(t5, None, np.zeros((5, 3)), Budget.relative(0.2), None)
    assert r.status == "NOT_RUN" and not r.ran and "不补时" in r.reason


# ------------------------------------------------------------------ 地图身份(RES 第 5 项)
def test_cx_digest_binding_D81看到的改动三维影子也当不同的图(maps, tmp_path):
    room, _ = maps["room"]
    d = tmp_path / "dig"
    shutil.copytree(room, d)
    base81, base63 = d81_digest(d), manifest_digest(d)
    ident = loc3dreq.ident_of(d, base81)
    (d / "prior.mm").write_bytes(b"x" * 64)                  # 5 个文件以外
    assert manifest_digest(d) == base63                      # D63 看不见(派生记录而已)
    assert d81_digest(d) != base81                           # D81 看得见
    with pytest.raises(MapIdentityError) as e:               # 拿旧身份去用新内容 → 拒
        snapshot(d, ident, tmp_path / "cache")
    assert e.value.void == "map_mismatch"


def test_cx_快照_不可变_每次加载全量核_原目录改了不影响(maps, tmp_path):
    """第 4 轮 D3 改:stat 不再当复用依据(第 3 轮这条断言「stat 对上就复用」恰是 RES 认定的缺陷)。"""
    room, _ = maps["room"]
    d = tmp_path / "m"
    shutil.copytree(room, d)
    ident = loc3dreq.ident_of(d, d81_digest(d))
    s1 = snapshot(d, ident, tmp_path / "c")
    assert s1.verified_full and not s1.reused and s1.digest_d63 == manifest_digest(d)
    assert not (s1.path / "superlio_map.pcd").stat().st_mode & 0o222      # 只读
    s2 = snapshot(d, ident, tmp_path / "c")
    assert s2.verified_full and s2.reused                                  # 复用也是全量核过的
    (d / "build.json").write_text("{}")                                    # 原目录改了
    assert d81_digest(s2.path) == ident.digest                              # 快照不变
    p = s2.path / "floor.yaml"                                             # 快照被动过 → 全量核出来
    p.chmod(0o644)
    p.write_text(p.read_text() + "\n")
    with pytest.raises(MapIdentityError):
        snapshot(d, ident, tmp_path / "c")                                 # 原目录也变了:对不上


def _cal(tmp_path, cid="cal-1", model="d1max", **kw):
    rec = {"calibration_id": cid, "robot_model": model, "robot_serial": "SN-TEST-ONLY",
           "sensor": "lidar_top", "method": "target_board", "performed_at": "2026-12-01",
           "data_sha256": "0" * 64, **kw}
    p = tmp_path / f"{cid}-{model}.json"
    p.write_text(json.dumps(rec))
    return p


def test_旧图离线迁移_不改原目录_要真实标定记录(maps, tmp_path):
    """第 4 轮 D5:只填标定编号不算标定 —— 要标定记录文件(字段齐、不是占位 / 合成)。"""
    room, _ = maps["room"]
    d = tmp_path / "legacy"
    shutil.copytree(room, d)
    before = {p.name: p.read_bytes() for p in d.iterdir()}
    with pytest.raises(MapIdentityError):
        migrate_legacy(d, tmp_path / "store", map_id="hall", version="v1", calibration_records=[])
    with pytest.raises(MapIdentityError, match="占位"):
        migrate_legacy(d, tmp_path / "store", map_id="hall", version="v1",
                       calibration_records=[_cal(tmp_path, placeholder=True)])
    bad = tmp_path / "ids-only.json"
    bad.write_text(json.dumps({"calibration_id": "cal-1"}))
    with pytest.raises(MapIdentityError, match="缺字段"):
        migrate_legacy(d, tmp_path / "store", map_id="hall", version="v1",
                       calibration_records=[bad])
    out = migrate_legacy(d, tmp_path / "store", map_id="hall", version="v1",
                         calibration_records=[_cal(tmp_path)])
    assert {p.name: p.read_bytes() for p in d.iterdir()} == before          # 原目录一字未改
    m = json.loads(out.read_text())
    assert m["digest"] == d81_digest(d) and m["digest_alg"] == "tree_sha256/v1"
    assert m["calibration_ids"] == ["cal-1"]
    assert m["calibration_evidence"][0]["robot_model"] == "d1max"
    assert len(m["calibration_evidence"][0]["record_sha256"]) == 64
    from nexwar_loc3d.mapident import load_manifest
    assert load_manifest(d, tmp_path / "store", ("hall", "v1"))["digest"] == m["digest"]
    assert load_manifest(d) is None                                          # 原目录里没有清单


# ------------------------------------------------------------------ 输入(RES 第 1 项)
def test_cx_stuck_driver_same_content_同内容新时间戳不算有效(maps):
    room, P = maps["room"]
    pts = synth.scan_at(P, *TRUTH, rng=0)
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(30):
        ring.push_scan(T0 + i * 100_000_000, pts)
        ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
    cap, _v, _w = ring.capture(T0 + 29 * 100_000_000, "odom_header", 1.0, str(room))
    t0 = cap.t_end_ns - int(1e9)
    mok, mwhy, mdet = motion_proof(cap.odom, t0, cap.t_end_ns, max_move=0.05, max_rot_deg=2.0,
                                   max_gap_s=0.25)
    assert EV.integrity(cap, "L", mok, mwhy, mdet, 0.25)["status"] != "VALID"
    phys = EV.capture_physical(cap)
    assert phys["status"] == "UNKNOWN"                       # 没有原生身份:判不了,不冒充


def test_原生采集身份_重打时间戳判无效_齐全判有效(maps):
    room, P = maps["room"]
    T0 = 5_000_000_000

    def ring_with(native_of):
        ring = RingSource()
        for i in range(30):
            ring.push_scan(T0 + i * 100_000_000, synth.scan_at(P, *TRUTH, rng=i),
                           native=native_of(i))
            ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
        return ring.capture(T0 + 29 * 100_000_000, "odom_header", 1.0, str(room))[0]
    good = ring_with(lambda i: {"sensor_seq": i, "hw_stamp_ns": i * 100, "driver_boot": "b",
                                "clock_verified": True})
    assert EV.capture_physical(good)["status"] == "VALID"
    # SRC-02:驱动级身份齐了、雷达时钟没核实 → 物理采集仍 UNKNOWN
    unver = ring_with(lambda i: {"sensor_seq": i, "hw_stamp_ns": i * 100, "driver_boot": "b"})
    assert EV.capture_physical(unver)["status"] == "UNKNOWN"
    stuck = ring_with(lambda i: {"sensor_seq": min(i, 20), "hw_stamp_ns": min(i, 20) * 100,
                                 "driver_boot": "b"})
    assert EV.capture_physical(stuck)["status"] == "INVALID"
    reboot = ring_with(lambda i: {"sensor_seq": i, "hw_stamp_ns": i * 100,
                                  "driver_boot": "a" if i < 25 else "b"})
    assert EV.capture_physical(reboot)["status"] == "INCOMPLETE"


def test_cx_live_lag_not_judged_在线滞后_没门槛UNKNOWN_有门槛判(maps):
    room, P = maps["room"]
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(60):
        ring.push_scan(T0 + i * 100_000_000, synth.scan_at(P, *TRUTH, rng=i))
        ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
    t_req = T0 + 10 * 100_000_000                           # 比缓冲最新数据老 4.9 s
    cap, _v, _w = ring.capture(t_req, "odom_header", 1.0, str(room))
    cap_live = {"source": "live", "t_ns": t_req, "t_kind": "odom_header"}
    r = loc3dreq.req(room, capture=cap_live)
    assert EV.freshness_eng(r, cap, Budget.relative(10))["status"] == "UNKNOWN"
    r2 = loc3dreq.req(room, capture=cap_live, max_lag_s=1.0)
    assert EV.freshness_eng(r2, cap, Budget.relative(10))["status"] == "STALE"
    assert "recv_age_s" in cap.integrity                    # 本机收包年龄也记了


def test_cx_protocol_old_client_旧请求作废_进程不死():
    from nexwar_loc3d.protocol import SCHEMA
    from nexwar_loc3d.worker import serve

    class NoEngine:
        def handle(self, r, s):
            return {"schema": SCHEMA, "req_id": r.req_id, "status": "done", "forms": {}}

        def close(self):
            pass
    lines = [json.dumps({"schema": "u3-shadow/1", "req_id": "old1"}),
             json.dumps({"schema": "loc3d/2", "req_id": "old2", "map_dir": "/m",
                         "map_digest": "d", "capture": {"source": "live", "t_ns": 1}}),
             json.dumps({"req_id": "nos"}), "garbage{"]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        serve(lines, NoEngine(), {})
    outs = [json.loads(x) for x in buf.getvalue().splitlines()]
    assert len(outs) == 4 and all(o["status"] == "void" and o["forms"] == {} for o in outs)


# ------------------------------------------------------------------ 窗口裁剪等价
def test_T3窗口实例_窗口内分数与全图逐格相同(maps):
    from nexwar_loc3d.candidates import T3_SIGMA, T3Elev
    from nexwar_loc3d.mapmodel import MapModel
    from nexwar_loc3d.query import build_query
    room, P = maps["room"]
    m = MapModel(room)
    full = T3Elev(m)
    sub = full.window(12.0, 9.0, 3.0)
    cap = FakeSource(P, TRUTH).capture(10_000_000_000, "bag", 1.0, str(room))[0]
    q, _ = build_query(cap, "L")
    yaws = np.array([35.0])
    hf, _ = full.search(q.Q, yaws=yaws, topk=1, sigma=T3_SIGMA)
    X, Y = np.meshgrid(sub.gx, sub.gy, indexing="ij")
    mask = np.hypot(X - 12.0, Y - 9.0) <= 3.0
    hs, _ = sub.search(q.Q, yaws=yaws, topk=1, sigma=T3_SIGMA, cell_mask=mask)
    assert math.hypot(hf[0][0] - TRUTH[0], hf[0][1] - TRUTH[1]) < 0.5
    assert hs[0][:3] == hf[0][:3] and abs(hs[0][3] - hf[0][3]) < 1e-9
