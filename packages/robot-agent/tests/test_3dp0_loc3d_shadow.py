"""3D-P0 D04 / D05 / D06:代理这一侧 —— 四级生命周期、``loc3d`` 客户端(第 3 轮起
``loc3d/3``;版本核对、新旧协议互不误读)、换图 / 换会话撤销正在算的那条、
有任务时不问三维。影子开关生产判定一样见 D63 测试。"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import sys

import pytest
from test_d54_shadow3d import _q, _rows

from nexwar_agent import shadow3d
from nexwar_agent.loc3d_lifecycle import LAST_TRUSTED_MAX_AGE_S, LOCAL_MAX_M, classify
from nexwar_agent.shadow3d import LOC3D_SCHEMA, Loc3DProvider, Shadow3D, ShadowResult, U3Provider


# ------------------------------------------------------------ D05 生命周期
def test_生命周期_四级():
    assert classify(committed=True, tracking=True).level == "tracking"
    assert classify(committed=True, tracking=False).level == "known"
    for p in (classify(committed=True, tracking=True), classify(committed=True, tracking=False)):
        assert not p.query_3d                                          # 已知 / 跟踪不问三维
    p = classify(committed=False, tracking=False, candidate=(1.0, 2.0, math.pi / 2))
    assert p.level == "local" and p.query_3d and p.prior_deg == (1.0, 2.0, 90.0)
    p = classify(committed=False, tracking=False, last_trusted=((1.0, 2.0, 0.0), 10.0, 2.0))
    assert p.level == "local" and p.radius_m == 5.0
    p = classify(committed=False, tracking=False, last_trusted=((1.0, 2.0, 0.0), 10.0, 4.9))
    assert p.radius_m <= LOCAL_MAX_M
    for lt in (((1.0, 2.0, 0.0), LAST_TRUSTED_MAX_AGE_S + 1, 0.0),   # 太久
               ((1.0, 2.0, 0.0), 1.0, 50.0),                          # 走太远
               ((1.0, 2.0, 0.0), float("nan"), 0.0)):
        assert classify(committed=False, tracking=False, last_trusted=lt).level == "global"
    assert classify(committed=False, tracking=False,
                    candidate=(float("nan"), 0.0, 0.0)).level == "global"
    assert classify(committed=False, tracking=False).level == "global"   # 最后手段


# ------------------------------------------------------------ 协议版本
def test_协议版本_代理与worker一致():
    proto = pytest.importorskip("nexwar_loc3d.protocol")
    assert proto.SCHEMA == LOC3D_SCHEMA


FAKE = r'''
import json, sys, time
for line in sys.stdin:
    r = json.loads(line)
    how = r.get("ident", {}).get("query_id", "")
    echo = {"ident": r.get("ident"), "map": r.get("map"), "clock": r.get("clock"),
            "mode": r.get("mode"), "op": r.get("op")}
    if r.get("op") == "warm":
        out = {"schema": "loc3d/3", "req_id": r.get("req_id"), "status": "warm", "warm": "ready",
               "forms": {}, **echo}
        sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush()
        continue
    if "sleep" in how:
        time.sleep(30)
    form = {"research_gate": {"decision": "accept", "research_only": True},
            "position": {"status": "VALID", "x": 1.0, "y": 2.0},
            "heading": {"status": "VALID", "yaw_deg": 90.0},
            "search": {"status": "VALID"}, "freshness": {"status": "NOT_APPLICABLE"},
            "seed": {"x": 1.0, "y": 2.0, "yaw_deg": 90.0, "authoritative": False},
            "direction_degeneracy": {"status": "VALID", "hmin": 1.0},
            # 第 4 轮:工程结论 + 分项证据齐(这个替身 = 「证据都有效」的 worker)
            "input_integrity": {"status": "VALID"}, "capture_physical": {"status": "VALID"},
            "engineering": {"role": "primary", "usable": True, "blockers": []}}
    out = {"schema": "loc3d/3", "req_id": r.get("req_id"), "status": "done", "void": "",
           "forms": {"L": form}, "identity": {"status": "VALID"}, **echo}
    if "oldschema" in how:
        out = {"req_id": r.get("req_id"), "decision": "accept", "pose": [1, 2, 90]}
    if "void" in how:
        out = {"schema": "loc3d/3", "req_id": r.get("req_id"), "status": "void",
               "void": "moving", "reason": "在动", "forms": {}, **echo}
    if "badecho" in how:
        out["ident"] = dict(out["ident"], gen=999)
    sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush()
'''


def _prov(tmp_path, cls=Loc3DProvider, **kw):
    w = tmp_path / "fake_loc3d.py"
    w.write_text(FAKE)
    return cls([sys.executable, str(w)], **kw)


def _aq(qid="q1", **kw):
    d = dict(qid=qid, bag_id="bag", capture_sensor_ns=1_700_000_000_000_000_000,
             map_digest="d" * 64, map_dir="/maps/m", attempt_id="A1", stage="reloc",
             level="local", prior_deg=(1.0, 2.0, 90.0), local_radius_m=3.0,
             map_identity=("m", "1", "tree_sha256/v1", "e" * 64),
             window=(1.0, 2.0, 90.0, 3.0, 20.0),
             window_trust_json=json.dumps({"verified": True, "source": "trusted_verify"}))
    d.update(kw)
    return dataclasses.replace(_q(), **d)


async def test_客户端_请求带版本和生命周期_证据原样收(tmp_path):
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_aq())
    finally:
        await p.close()
    assert r.void == "" and r.decision == "accept" and r.pose == (1.0, 2.0, math.pi / 2)
    echo = r.raw.get("worker")                      # 没带 worker 也不报错
    assert echo is None
    assert r.evidence["forms"]["L"]["research_gate"]["research_only"] is True
    req = p.request(_aq(), "x#1")
    assert req["schema"] == LOC3D_SCHEMA and req["level"] == "local"
    assert req["mode"] == "engineered" and req["clock"]["boot_id"]
    w = req["window"]
    assert (w["x"], w["y"], w["yaw_deg"], w["radius_m"], w["yaw_half_deg"]) == \
        (1.0, 2.0, 90.0, 3.0, 20.0) and w["trust"]["verified"] is True
    idn = req["ident"]
    assert idn["backend_epoch"] == "e-1" and idn["loc_session"] == 3 and idn["src_seq"] == 7
    assert req["map"]["identity"]["digest"] == "e" * 64
    r2 = await _prov(tmp_path).evaluate(_aq(window=None))
    assert r2.void == "bad_query"                              # 局部没窗口:不装局部


async def test_客户端_身份回显对不上_不当证据(tmp_path):
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_aq("q-badecho"))
    finally:
        await p.close()
    assert r.void == "identity_mismatch" and r.pose is None and p.stats["ident_mismatch"] == 1


async def test_客户端_旧图没有D81身份_不算(tmp_path):
    p = _prov(tmp_path)
    r = await p.evaluate(_aq(map_identity=None))
    assert r.void == "legacy_map_no_manifest" and p.stats["started"] == 0


async def test_客户端_旧协议结果_作废不当证据(tmp_path):
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_aq("q-oldschema"))
    finally:
        await p.close()
    assert r.void == "unsupported_schema" and r.decision == "no_result" and r.pose is None
    assert p.stats["bad_schema"] == 1
    assert p.parse({"schema": LOC3D_SCHEMA, "status": "done", "decision": "accept"}).void \
        == "unsupported_schema"                          # 新协议顶层不该有 decision


async def test_旧客户端读到新结果_不会当成接受(tmp_path):
    """旧 D63 客户端(``u3-shadow/1``)收到 ``loc3d/2`` 的结果:顶层没有 decision
    → 只得到默认的没结果。"""
    w = tmp_path / "fake_new.py"
    w.write_text(r'''
import json, sys
for line in sys.stdin:
    r = json.loads(line)
    sys.stdout.write(json.dumps({"schema": "loc3d/2", "req_id": r["req_id"], "status": "done",
        "forms": {"L": {"research_gate": {"decision": "accept"}}}}) + "\n"); sys.stdout.flush()
''')
    old = U3Provider([sys.executable, str(w)])
    try:
        r = await old.evaluate(_aq())
    finally:
        await old.close()
    assert r.decision == "no_result" and r.pose is None


async def test_客户端_worker作废_原因原样(tmp_path):
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_aq("q-void"))
    finally:
        await p.close()
    assert r.void == "moving" and r.decision == "no_result"


async def test_客户端_已知跟踪不问_没对齐不送(tmp_path):
    p = _prov(tmp_path)
    for lv in ("known", "tracking"):
        r = await p.evaluate(_aq(level=lv))
        assert r.void == "not_needed"
    r = await p.evaluate(_aq(bag_id=None))
    assert r.void == "unaligned"
    r = await p.evaluate(_aq(bag_id=None, capture_source="live"))   # 在线来源不要录包号
    assert r.void == ""
    r = await p.evaluate(_aq(level="tracking", check_pose_deg=(1.0, 2.0, 90.0)))
    assert r.void == "" and r.decision == "no_result" and r.evidence["op"] == "check"
    await p.close()
    assert p.stats["not_needed"] == 2 and p.stats["started"] == 1


def test_装配_loc3d_走环境变量(tmp_path):
    s = shadow3d.from_env(tmp_path, {"NEXWAR_SHADOW3D": "1", "NEXWAR_SHADOW3D_PROVIDER": "loc3d",
                                     "NEXWAR_SHADOW3D_LOC3D_PY": "/py",
                                     "NEXWAR_SHADOW3D_LOC3D_ARGS": "--bbs-cli /b --live"})
    assert isinstance(s.provider, Loc3DProvider)
    assert s.provider.cmd == ["/py", "-m", "nexwar_loc3d.worker", "--bbs-cli", "/b", "--live"]
    assert s.provider.env["OPENBLAS_NUM_THREADS"] == "2"       # 线程数一定限住
    assert shadow3d.from_env(tmp_path, {}) is None               # 默认关


# ------------------------------------------------------------ D06 撤销 / 忙时不问
class _慢可杀:
    name = "slowkill"
    queue_max = 1
    hard_timeout_s = 5.0

    def __init__(self):
        self.kills = 0
        self.seen = []

    def kill(self):
        self.kills += 1

    async def evaluate(self, q):
        self.seen.append(q.qid)
        await asyncio.sleep(0.2)
        return ShadowResult(provider="slowkill", proxy=False, decision="accept",
                            pose=(1.0, 2.0, 0.1))


@pytest.mark.parametrize("change,want", [("map", "revoked_map"), ("session", "revoked_session")])
async def test_换图换会话_撤销正在算的那条(tmp_path, change, want):
    p = _慢可杀()
    s = Shadow3D(p, tmp_path)
    s.probe = lambda: s._latest[:3]                        # 第 4 轮 C8:运行时的身份探针(跟着 offer)
    s.offer(_q(1))
    await asyncio.sleep(0.05)                               # 第 1 条在算
    q2 = dataclasses.replace(_q(2), qid="q2")
    q2 = dataclasses.replace(q2, map_ref=("m", "2")) if change == "map" \
        else dataclasses.replace(q2, loc_session=99)
    s.offer(q2)
    await asyncio.sleep(0.6)
    rows = _rows(tmp_path)
    assert p.kills == 1 and s.stats["revoked"] == 1
    assert rows[0]["query"]["qid"] == "q1" and rows[0]["discard"] == want
    assert rows[0]["agree"] == "n/a"                        # 撤销的不进对照
    assert rows[-1]["query"]["qid"] == "q2" and rows[-1]["discard"] == ""
    await s.close()


async def test_有任务在跑_不问三维_记下跳过(tmp_path):
    p = _慢可杀()
    s = Shadow3D(p, tmp_path)
    s.busy = lambda: True
    s.offer(_q(1))
    await asyncio.sleep(0.1)
    rows = _rows(tmp_path)
    assert p.seen == [] and rows[0]["discard"] == "task_active" and rows[0]["shadow"] is None
    s.busy = lambda: 1 / 0                                   # 探不了忙闲:当作忙
    s.offer(dataclasses.replace(_q(2), qid="q2"))
    await asyncio.sleep(0.1)
    assert p.seen == [] and s.stats["skipped_busy"] == 2
    s.busy = lambda: False
    s.offer(dataclasses.replace(_q(3), qid="q3"))
    await asyncio.sleep(0.4)
    assert p.seen == ["q3"]
    await s.close()


def test_影子仍没有回写接口():
    import inspect
    src = inspect.getsource(shadow3d)
    for bad in ("set_pose", "commit(", "motion_permit", "grant(", ".trusted ="):
        assert bad not in src, bad
    assert json.dumps(classify(committed=False, tracking=False).__dict__)  # 计划是纯值
