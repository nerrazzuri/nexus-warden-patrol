"""3D-P0 第 4 轮收口整改 —— 引擎 / worker 一侧(RES 复测 9513ffdd)。

保留 RES 原反例输入(``research/navbench/p3d/v2_retest_engine.py`` @9513ffdd 的世界、真值、窗口):

- 8 m 自开窗反例(B3):大厅每 8 m 一模一样,生产误接受在 (132, 4),真值 (124, 4)。
  全局消歧(第 4 轮核验阶段走的路)→ 歧义,不可用;局部窗口的结果标明「唯一性只在窗口里」。
- 单槽位(R-V2-04 warm_switch_and_same_name):旧身份的迟到查询不许把已预热好的当前图挤掉。
- 快照位翻转(R-V2-04 snapshot_corruption):同 inode / 大小 / 修改时间,内容变了 → 全量核出来。
- E6:局部配置 ``local_eng/v2`` 的回归工具(合成数据上验工具本身;真样本要窗口)。
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

import loc3dreq
import numpy as np
import pytest
import synth
from nexwar_loc3d.engine import U3Engine
from nexwar_loc3d.mapident import MapIdentityError, d81_digest, snapshot
from nexwar_loc3d.protocol import MapIdentity, parse_request
from test_loc3d_engine import BBS2, TRUTH, FakeSource

from nexwar_contract.digest import tree_sha256

BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()


# ------------------------------------------------------------------ RES 的大厅世界(原样)
def hall_world(L=240.0, W=8.0, period=8.0):
    pts = []
    for x in np.arange(0, L + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((x, 0.0, z))
            pts.append((x, W, z))
    for y in np.arange(0, W + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((0.0, y, z))
            pts.append((L, y, z))
    obst = []
    for x in np.arange(period, L - 1e-9, period):
        for y0 in (0.6, W - 1.2):
            obst.append((x - 0.3, y0, x + 0.3, y0 + 0.6))
    for b in obst:
        pts += synth._box(*b, 3.0)
    for x in np.arange(0, L, 0.5):
        for y in np.arange(0, W, 0.5):
            pts.append((x, y, 0.0))
    return np.asarray(pts, float), (0.0, 0.0, L, W), obst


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
    (d / "floor.yaml").write_text(
        f"image: floor.pgm\nresolution: {R}\norigin: [{ox}, {oy}, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n", encoding="utf-8")
    (d / "build.json").write_text(json.dumps({"synthetic": "research-v1"}), encoding="utf-8")
    return d, P


def _ident(d, map_id="h"):
    return {"map_id": map_id, "version": "1", "digest_alg": "tree_sha256/v1",
            "digest": tree_sha256(Path(d), skip="map_manifest.json")}


def _req(map_dir, idd, *, level="global", window=None, forms=("L",), rid="r"):
    d = {"schema": "loc3d/3", "mode": "engineered", "op": "query", "req_id": rid,
         "map": {"dir": str(map_dir), "identity": dict(idd)},
         "clock": {"boot_id": BOOT, "deadline_mono_ns": time.monotonic_ns() + int(300e9)},
         "ident": {"gen": 0, "loc_session": 1, "backend_epoch": "e1", "attempt_id": "a1",
                   "query_id": rid, "stage": "verify"},
         "level": level, "forms": list(forms),
         "capture": {"source": "bag", "bag": "/synthetic", "t_ns": 10**10, "t_kind": "bag"}}
    if window is not None:
        x, y, yw, r, yh = window
        d["window"] = {"x": x, "y": y, "yaw_deg": yw, "radius_m": r, "yaw_half_deg": yh,
                       "trust": {"verified": True, "source": "research_retest"}}
    return parse_request(json.dumps(d))


@pytest.mark.skipif(BBS2 is None, reason="没有 bbs_cli2:全局搜索不完整,判不了歧义")
def test_B3_8米自开窗反例_全局消歧判歧义不给种子_局部标明只在窗口里唯一(tmp_path):
    hall, Ph = write_world(tmp_path / "hall", hall_world())
    idd = _ident(hall)
    eng = U3Engine(bbs_cli=None, bbs_cli2=BBS2, cache=tmp_path / "c", threads=4)
    try:
        assert eng.warm(MapIdentity(**idd), str(hall), wait_s=600) == "ready"
        truth, prod = (124.0, 4.0, 0.0), (132.0, 4.0, 0.0)
        # 原生采集身份齐:排除「采集 UNKNOWN」这道偶然挡板
        src = FakeSource(Ph, truth, native=True)
        g = eng.handle(_req(hall, idd), src)["forms"]["L"]
        assert g["engineering"]["usable"] is False and "ambiguous" in g["engineering"]["blockers"]
        assert g["seed"] is None                      # 核验阶段(第 4 轮)走这条:不会双接受
        loc = eng.handle(_req(hall, idd, level="local", window=(*prod, 3.9, 19.0)),
                         src)["forms"]["L"]
        # 旧运行时(第 3 轮)在核验阶段开的就是这个窗口:窗口里「找得到」生产那个错位置。
        # 第 4 轮运行时不再开它;引擎把局限写明,交给使用方
        assert loc["engineering"]["uniqueness"] == "window_only"
        assert loc["engineering"]["ambiguity_scope"] == "window"
        assert g["engineering"]["uniqueness"] == "whole_map"
    finally:
        eng.close()


@pytest.fixture(scope="module")
def room(tmp_path_factory):
    root = tmp_path_factory.mktemp("r4")
    return synth.write_map(root / "room", "room")


def test_单槽位_旧身份查询不挤掉当前图(room, tmp_path):
    """RES warm_switch_and_same_name 原输入:A 预热中切到 B(同名不同内容)。"""
    import shutil
    rd, P = room
    e = U3Engine(bbs_cli=None, bbs_cli2=None, cache=tmp_path / "c6", threads=2)
    try:
        dA = tmp_path / "mapA"
        shutil.copytree(rd, dA)
        idA = _ident(dA, "same-name")
        e.warm(MapIdentity(**idA), str(dA))
        dB = tmp_path / "mapB"
        shutil.copytree(rd, dB)
        (dB / "build.json").write_text('{"synthetic":"B"}')
        idB = _ident(dB, "same-name")
        assert e.warm(MapIdentity(**idB), str(dB), wait_s=300) == "ready"
        oA = e.handle(_req(dA, idA, forms=("S",)), FakeSource(P, TRUTH))
        assert oA["status"] == "void" and oA["void"] == "map_not_ready"
        oB = e.handle(_req(dB, idB, forms=("S",)), FakeSource(P, TRUTH))
        assert oB["status"] == "done", oB.get("void")    # 当前图没被旧查询挤掉
    finally:
        e.close()


def test_快照内容变了_大小和修改时间不变_也核得出来(room, tmp_path):
    """RES snapshot_corruption 原输入:改一个字节、恢复修改时间。"""
    import shutil
    rd, _ = room
    d = tmp_path / "src"
    shutil.copytree(rd, d)
    idd = _ident(d, "snap")
    mi = MapIdentity(**idd)
    s1 = snapshot(d, mi, tmp_path / "cache")
    f = s1.path / "floor.yaml"
    st = f.stat()
    os.chmod(s1.path, 0o700)
    os.chmod(f, 0o600)
    b = bytearray(f.read_bytes())
    i = b.index(b"0.1")
    b[i:i + 3] = b"0.2"
    f.write_bytes(bytes(b))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.chmod(f, 0o440)
    os.chmod(s1.path, 0o550)
    s2 = snapshot(d, mi, tmp_path / "cache")             # 全量核出坏快照 → 从原目录重建,核过
    assert s2.verified_full and not s2.reused and d81_digest(s2.path) == idd["digest"]
    s3 = snapshot(d, mi, tmp_path / "cache")             # 好快照:复用,也是全量核过的
    assert s3.verified_full and s3.reused
    for p in [s3.path, *s3.path.rglob("*")]:
        os.chmod(p, 0o700)
    (s3.path / "floor.yaml").write_text("bad\n")         # 快照坏了、原目录也变了:对不上
    (d / "floor.yaml").write_text("changed\n")
    with pytest.raises(MapIdentityError):
        snapshot(d, mi, tmp_path / "cache")


# ------------------------------------------------------------------ E6 局部配置回归工具
def _tool():
    import importlib.util
    p = Path(__file__).resolve().parents[3] / "tools" / "loc3d_regress_eng.py"
    sys.path.insert(0, str(p.parent))
    spec = importlib.util.spec_from_file_location("lre", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_E6_局部配置_召回_歧义_升级_时间_分母固定(room):
    from nexwar_loc3d.budget import Budget
    from nexwar_loc3d.candidates import T3Elev
    from nexwar_loc3d.mapmodel import MapModel
    from nexwar_loc3d.protocol import Window
    from nexwar_loc3d.query import build_query
    m = _tool()
    rd, P = room
    mm = MapModel(rd)
    t3 = T3Elev(mm)
    cap, _v, _w = FakeSource(P, TRUTH).capture(10**10, "bag", 1.0, str(rd))
    q, why = build_query(cap, "L")
    assert q is not None, why
    hb = [TRUTH[0], TRUTH[1], math.degrees(TRUTH[2])]
    rows = []
    for off, r in ((0.5, 3.0), (6.0, 2.0)):              # 窗口里有 / 窗口偏太远
        win = Window(hb[0] + off, hb[1], hb[2], r, 20.0, trust={"verified": True})
        rows.append(m.local_row(mm, q.Q, hb, win, Budget.relative(60.0), t3))
    expired = Budget.relative(0.0)
    time.sleep(0.01)
    rows.append(m.local_row(mm, q.Q, hb, Window(hb[0], hb[1], hb[2], 3.0, 20.0,
                                                trust={"verified": True}), expired, t3))
    assert rows[0]["recall"] and rows[0]["escalate"] is None
    assert not rows[1]["recall"] and rows[1]["escalate"] == "global"
    assert not rows[2]["complete"] and not rows[2]["recall"] and rows[2]["escalate"] is None
    s = m.summarize_local(rows)
    assert s["units"] == 3 and s["recall"] == "1/3" and s["complete"] == "2/3"   # 超时不剔除
    assert s["config"] == "local_eng/v2" and s["escalations"] == 1
    assert "不跑" in s["t5"]


def test_E_局部配置登记_旧配置失败照旧留着():
    from nexwar_loc3d.engine import LOCAL_CONFIG, LOCAL_CONFIG_PREV
    assert LOCAL_CONFIG == "local_eng/v2" and LOCAL_CONFIG_PREV["applicable"] == ["T3", "T5"]
    assert "R-V2-05" in LOCAL_CONFIG_PREV["finding"]


def test_引擎_查询不切图_只有warm切(room, tmp_path):
    rd, P = room
    e = U3Engine(bbs_cli=None, bbs_cli2=None, cache=tmp_path / "c", threads=2)
    try:
        idd = _ident(rd, "room")
        o = e.handle(_req(rd, idd, forms=("S",)), FakeSource(P, TRUTH))
        assert o["void"] == "map_not_ready" and e._want is None      # 查询没触发预热
        loc3dreq.warm(e, rd)
        assert e.handle(_req(rd, idd, forms=("S",)), FakeSource(P, TRUTH))["status"] == "done"
    finally:
        e.close()
