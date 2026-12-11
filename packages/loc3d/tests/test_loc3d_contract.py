"""3D-D03 / D06:协议、分项证据、在线来源的合成契约测试(只要 numpy)。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from nexwar_loc3d import evidence as EV
from nexwar_loc3d.protocol import SCHEMA, ProtocolError, check_reply, parse_request, void_reply
from nexwar_loc3d.query import Capture, Frame, OdomSample, motion_proof
from nexwar_loc3d.sources import RingSource

sys.path.insert(0, str(Path(__file__).parent))


def _req(**kw):
    d = {"schema": SCHEMA, "mode": "engineered", "req_id": "r1",
         "map": {"dir": "/m", "identity": {"map_id": "m", "version": "v1",
                                            "digest_alg": "tree_sha256/v1", "digest": "d"}},
         "clock": {"boot_id": "b", "deadline_mono_ns": 10**12},
         "ident": {"gen": 1, "loc_session": 3, "backend_epoch": "e"},
         "capture": {"source": "bag", "bag": "/b", "t_ns": 5, "t_kind": "odom_header"}}
    d.update(kw)
    return json.dumps(d)


def _repro(**kw):
    d = json.loads(_req())
    d.pop("clock")
    d["ident"].pop("gen")
    d.update(mode="research_repro", map={"dir": "/m", "digest_d63": "d"}, deadline_s=45.0)
    d.update(kw)
    return json.dumps(d)


_WIN = {"x": 1, "y": 2, "yaw_deg": 30, "radius_m": 3, "yaw_half_deg": 20}


# ------------------------------------------------------------------ 协议
def test_协议_合法请求解析():
    r = parse_request(_req(level="local", window={**_WIN, "trust": {"verified": True}},
                           forms=["L"]))
    assert r.level == "local" and r.prior == (1.0, 2.0, 30.0) and r.forms == ("L",)
    assert r.window.yaw_half_deg == 20.0 and r.window.verified is True
    assert r.deadline_mono_ns == 10**12 and r.boot_id == "b" and r.ident["gen"] == 1
    assert r.map_identity.digest == "d" and r.max_lag_s is None
    rr = parse_request(_repro())
    assert rr.mode == "research_repro" and rr.map_digest == "d" and rr.deadline_s == 45.0
    w = parse_request(json.dumps({k: v for k, v in json.loads(_req(op="warm")).items()
                                  if k != "capture"}))
    assert w.op == "warm"
    c = parse_request(_req(op="check", level="tracking", pose=[1, 2, 3]))
    assert c.pose == (1.0, 2.0, 3.0)


@pytest.mark.parametrize("schema", [None, "u3-shadow/1", "loc3d/1", "loc3d/2"])
def test_协议_不认的版本不算(schema):
    d = json.loads(_req())
    if schema is None:
        d.pop("schema")
    else:
        d["schema"] = schema
    with pytest.raises(ProtocolError) as e:
        parse_request(json.dumps(d))
    assert e.value.void == "unsupported_schema"


def test_协议_工程模式没有D81身份_旧图要先迁移():
    d = json.loads(_req())
    d["map"] = {"dir": "/m", "digest_d63": "d"}
    with pytest.raises(ProtocolError) as e:
        parse_request(json.dumps(d))
    assert e.value.void == "legacy_map_no_manifest"


@pytest.mark.parametrize("bad", [
    {"capture": {"source": "bag", "bag": "/b", "t_ns": -1}},          # 负时间戳
    {"capture": {"source": "bag", "t_ns": 5}},                         # 录包没给包
    {"capture": {"source": "live", "t_ns": 5, "t_kind": "bag"}},       # 在线只认机器人钟
    {"capture": {"source": "bag", "bag": "/b", "t_ns": 1.5}},          # 不是整数纳秒
    {"level": "local"},                                                # 局部没窗口
    {"level": "teleport"},
    {"forms": ["S", "S"]}, {"forms": []}, {"forms": ["X"]},
    {"local_s": 0.5}, {"local_s": float("nan")},
    {"deadline_s": 3.0},                                               # 工程模式不收相对截止
    {"clock": {"boot_id": "b"}}, {"clock": {"deadline_mono_ns": 5}},   # 绝对截止 + 启动号都要
    {"clock": {"boot_id": "b", "deadline_mono_ns": 1.5}},
    {"ident": {"loc_session": 3}},                                     # 没有身份代次
    {"ident": {"gen": 1, "who": "x"}},                                 # 不认识的身份字段
    {"mode": "fast"}, {"op": "jump"},
    {"level": "local", "window": {**_WIN, "radius_m": 80}},            # 窗口太大
    {"level": "local", "window": {**_WIN, "yaw_half_deg": 0.1}},
    {"level": "local", "window": {**_WIN, "trust": "yes"}},
    {"window": _WIN},                                                  # 不是局部却带窗口
    {"level": "tracking"},                                             # known / tracking 只能 check
    {"op": "check", "level": "tracking"},                              # check 没给位姿
    {"op": "check", "level": "global", "pose": [1, 2, 3]},
    {"max_lag_s": -1.0}, {"prod2d_hint": [[1, 2]]},
])
def test_协议_不合法请求作废(bad):
    with pytest.raises(ProtocolError) as e:
        parse_request(_req(**bad))
    assert e.value.void == "bad_request"


@pytest.mark.parametrize("bad", [
    {"deadline_s": True}, {"deadline_s": 0.0},
    {"level": "local", "window": _WIN},                                # 复现模式只有全图
    {"map": {"dir": "/m"}},
])
def test_协议_复现模式_不合法请求作废(bad):
    with pytest.raises(ProtocolError) as e:
        parse_request(_repro(**bad))
    assert e.value.void == "bad_request"


def test_协议_结果核对_旧版本_迟到_带decision都不用():
    ok = void_reply("r1", "timeout", "x")
    assert "decision" not in ok and ok["forms"] == {}                 # 作废不带任何位姿
    assert check_reply(ok, "r1") == (True, "")
    assert check_reply({**ok, "schema": "loc3d/2"}, "r1")[1] == "unsupported_schema"
    assert check_reply(ok, "r2")[1] == "stale_reply"
    assert check_reply({**ok, "decision": "accept"}, "r1")[1] == "bad_reply"
    assert check_reply([], "r1")[1] == "bad_reply"


def test_协议_作废结果回显请求身份():
    r = parse_request(_req())
    v = void_reply("r1", "timeout", "x", r)
    assert v["ident"]["gen"] == 1 and v["map"]["identity"]["digest"] == "d"
    assert v["clock"]["deadline_mono_ns"] == 10**12 and v["forms"] == {}


# ------------------------------------------------------------------ 证据
def _cap(frames=3, **integ):
    fr = [Frame(i * 100_000_000, np.zeros((60, 3))) for i in range(frames)]
    base = {"n_frames": frames, "max_gap_s": 0.1, "seq_gaps": 0, "neg_stamps": 0,
            "resends": 0, "reordered": 0}
    base.update(integ)
    return Capture("bag:x", 300_000_000, 1.0, fr, [], base)


def test_证据_只有VALID算有效():
    for s in EV.STATUSES:
        assert EV.is_valid(EV.item(s)) is (s == "VALID")
    assert not EV.is_valid(None) and not EV.is_valid({"status": "valid"})


@pytest.mark.parametrize("integ,form,mok,mwhy,want", [
    ({}, "S", True, "", "VALID"),
    ({}, "L", True, "", "VALID"),
    ({}, "L", False, "moving", "INVALID"),            # 跨运动的窗口不能拼可信局部图
    ({}, "L", False, "motion_unknown", "INCOMPLETE"),
    ({"max_gap_s": 0.6}, "L", True, "", "INCOMPLETE"),  # 断档
    ({"resends": 2}, "S", True, "", "INCOMPLETE"),      # 扫描重发
    ({"neg_stamps": 1}, "S", True, "", "INCOMPLETE"),   # 负时间戳
    ({"reordered": 1}, "S", True, "", "INCOMPLETE"),
    ({"seq_gaps": 3}, "S", True, "", "INCOMPLETE"),     # 丢帧
])
def test_证据_输入完整(integ, form, mok, mwhy, want):
    it = EV.integrity(_cap(**integ), form, mok, mwhy, {}, 0.25)
    assert it["status"] == want


def test_证据_没有帧_无采集():
    assert EV.integrity(_cap(frames=0), "S", True, "", {})["status"] == "INVALID"
    assert EV.integrity(None, "S", True, "", {})["status"] == "NOT_RUN"


def test_证据_身份_换图_缺会话():
    req = SimpleNamespace(req_id="r", attempt_id="a", query_id="q", stage="verify",
                          map_ref=None, map_digest="d1", loc_session=3, backend_epoch="e",
                          src_seq=7, capture_source="bag", t_ns=1, t_kind="odom_header")
    w = {"boot": "b", "code": {}}
    assert EV.identity(req, "d1", _cap(), w)["status"] == "VALID"
    assert EV.identity(req, "d2", _cap(), w)["status"] == "INVALID"
    assert EV.identity(req, "d1", None, w)["status"] == "INVALID"
    assert EV.identity(req, None, _cap(), w)["status"] == "UNKNOWN"
    req.loc_session = None
    assert EV.identity(req, "d1", _cap(), w)["status"] == "INCOMPLETE"


def test_证据_新鲜_召回_位姿正确永远不冒充有效():
    req = SimpleNamespace(capture_source="live")
    assert EV.freshness(req, _cap(), 0.0, 50.0, 45.0)["status"] == "STALE"
    assert EV.freshness(req, _cap(), 0.0, 1.0, 45.0)["status"] == "VALID"
    req.capture_source = "bag"
    assert EV.freshness(req, _cap(), 0.0, 1.0, 45.0)["status"] == "NOT_APPLICABLE"
    assert EV.recall()["status"] == "UNKNOWN"
    assert EV.pose_correctness()["status"] == "UNKNOWN"
    assert EV.ambiguity(None, [], 1)["status"] == "UNKNOWN"      # 一个解 ≠ 没有歧义


def test_证据_搜索超时_不完整_与召回分开():
    from nexwar_loc3d.candidates import SourceRun
    ok = SourceRun("T1", ran=True, complete=True, status="OK")
    to = SourceRun("T5", ran=True, complete=False, status="TIMEOUT")
    er = SourceRun("T3", ran=True, complete=False, status="ERROR")
    assert EV.search({"T1": ok}, "global", None)["status"] == "VALID"
    assert EV.search({"T1": ok, "T5": to}, "global", None)["status"] == "TIMEOUT"
    assert EV.search({"T1": ok, "T3": er}, "global", None)["status"] == "INCOMPLETE"
    assert EV.search({}, "global", None)["status"] == "NOT_RUN"


# ------------------------------------------------------------------ 站定证明
def test_站定_缺里程_断档_在动_转动():
    od = [OdomSample(t, 0.0, 0.0, 0.0) for t in range(0, 1_000_000_001, 100_000_000)]
    assert motion_proof(od, 0, 1_000_000_000)[0]
    assert motion_proof(od[:1], 0, 1_000_000_000)[1] == "motion_unknown"
    assert motion_proof(od[:3] + od[-2:], 0, 1_000_000_000)[1] == "motion_unknown"
    mv = od[:-1] + [OdomSample(1_000_000_000, 0.3, 0.0, 0.0)]
    assert motion_proof(mv, 0, 1_000_000_000)[1] == "moving"
    rot = od[:-1] + [OdomSample(1_000_000_000, 0.0, 0.0, 0.2)]     # 原地转 11°
    assert motion_proof(rot, 0, 1_000_000_000)[1] == "moving"


# ------------------------------------------------------------------ 在线环形缓冲
@pytest.fixture()
def mapdir(tmp_path):
    from nexwar_localizer.frames import Frames
    Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
           sensor_height=0.5).save(tmp_path / "frames.json")
    return str(tmp_path)


def _fill(ring, n=30, t0=1_000_000_000, period=100_000_000):
    for i in range(n):
        t = t0 + i * period
        ring.push_scan(t, np.full((10, 3), float(i)), seq=i)
        ring.push_odom(t, 0.0, 0.0, 0.0)


def test_缓冲_正常窗口(mapdir):
    ring = RingSource()
    _fill(ring)
    cap, void, _ = ring.capture(2_000_000_000, "odom_header", 1.0, mapdir)
    assert void == "" and cap is not None
    assert len(cap.frames) == 11 and cap.integrity["max_gap_s"] <= 0.1001
    assert cap.integrity["resends"] == 0 and cap.integrity["neg_stamps"] == 0


def test_缓冲_重发_负时间戳_乱序_丢掉并记在窗口里(mapdir):
    ring = RingSource()
    _fill(ring, n=15)
    last = 1_000_000_000 + 14 * 100_000_000
    assert not ring.push_scan(last, np.ones((5, 3)))                 # 重发
    assert not ring.push_scan(-5, np.ones((5, 3)))                   # 负时间戳
    assert not ring.push_scan(last - 50_000_000, np.ones((5, 3)))    # 乱序
    for i in range(15, 25):
        t = 1_000_000_000 + i * 100_000_000
        ring.push_scan(t, np.full((10, 3), float(i)), seq=i)
        ring.push_odom(t, 0.0, 0.0, 0.0)
    cap, _, _ = ring.capture(1_000_000_000 + 20 * 100_000_000, "odom_header", 1.0, mapdir)
    assert cap.integrity["resends"] == 1 and cap.integrity["neg_stamps"] == 1
    assert cap.integrity["reordered"] == 1
    it = EV.integrity(cap, "S", True, "", {})
    assert it["status"] == "INCOMPLETE"


def test_缓冲_丢帧_序号跳号和时间断档(mapdir):
    ring = RingSource()
    for i in list(range(0, 12)) + list(range(17, 30)):
        t = 1_000_000_000 + i * 100_000_000
        ring.push_scan(t, np.full((10, 3), float(i)), seq=i)
    for i in range(30):
        ring.push_odom(1_000_000_000 + i * 100_000_000, 0.0, 0.0, 0.0)
    cap, _, _ = ring.capture(3_000_000_000, "odom_header", 1.0, mapdir)   # 窗口 2.0–3.0 s
    assert cap.integrity["seq_gaps"] == 5 and cap.integrity["max_gap_s"] >= 0.59
    assert EV.integrity(cap, "L", True, "", {})["status"] == "INCOMPLETE"


def test_缓冲_迟到_对不上_钟不一致(mapdir):
    ring = RingSource(keep_s=1.5)
    _fill(ring, n=40)
    cap, void, _ = ring.capture(1_500_000_000, "odom_header", 1.0, mapdir)
    assert cap is None and void == "stale"                           # 已滚出缓冲
    newest = 1_000_000_000 + 39 * 100_000_000
    cap, void, _ = ring.capture(newest + 10**9, "odom_header", 1.0, mapdir)
    assert void == "unaligned"                                       # 比最新还新
    cap, void, _ = ring.capture(newest - 50_000_000, "odom_header", 1.0, mapdir)
    assert void == "unaligned"                                       # 没有这个报文头的里程
    assert RingSource().capture(5, "odom_header", 1.0, mapdir)[1] == "no_scan"
    assert ring.capture(newest, "bag", 1.0, mapdir)[1] == "bad_request"


def test_工程模式_搜索充分性_分母是该跑的源_超时不剔除():
    from nexwar_loc3d.candidates import SourceRun
    ok = SourceRun("T3", ran=True, complete=True, status="OK")
    to = SourceRun("T5", ran=True, complete=False, status="TIMEOUT")
    sk = SourceRun("T1", status="SKIPPED")
    g = EV.search_eng({"T1": ok, "T3": ok, "T5": to}, "global", ("T1", "T3", "T5"), None, {})
    assert g["status"] == "TIMEOUT" and g["denominator"] == 3
    assert g["complete_sources"] == ["T1", "T3"]
    loc = EV.search_eng({"T1": sk, "T3": ok, "T5": ok}, "local", ("T3", "T5"), None, {})
    assert loc["status"] == "VALID" and loc["per_source"]["T1"]["applicable"] is False
    nr = EV.search_eng({"T3": ok}, "local", ("T3", "T5"), None, {})
    assert nr["status"] == "INCOMPLETE"                     # 没跑的源不从分母拿掉
