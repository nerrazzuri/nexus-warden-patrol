"""3D-P0 第 3 轮代理一侧:RES 反例(``v1_counterexamples.py`` @e31a70d2 的 ``shadow_*``)闭环 +
身份代次、可信先验预测、升级不延长总预算、客户端截止封顶、进程树资源。"""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import math
import os
import sys
import time

import pytest
from test_d54_shadow3d import _q, _rows

from nexwar_agent import runtime as RT
from nexwar_agent import shadow3d as SH
from nexwar_agent.loc3d_lifecycle import (
    LAST_TRUSTED_MAX_AGE_S,
    LOCAL_MAX_M,
    TrustedPose,
    classify3,
    predict,
)
from nexwar_agent.shadow3d import Loc3DProvider, Shadow3D, ShadowResult


class Slow:
    """照 RES 的桩:0.4 s 才回「接受」;记杀了几次。"""
    name, hard_timeout_s, queue_max = "stub", 5.0, 1

    def __init__(self, dt=0.4, escalate=None):
        self.killed, self.seen, self.dt, self.esc = 0, [], dt, escalate

    async def evaluate(self, q):
        self.seen.append(q)
        await asyncio.sleep(self.dt)
        return ShadowResult(provider="stub", proxy=True, decision="accept", pose=(1.0, 2.0, 0.0),
                            escalate=self.esc if q.level == "local" else None)

    def kill(self):
        self.killed += 1


def mkq(i, mref=("hall", "1"), sess=1, digest="D1", gen=0, **kw):
    return dataclasses.replace(_q(i), qid=f"q{i}", map_ref=mref, loc_session=sess,
                               map_identity=("hall", "1", "tree_sha256/v1", digest), gen=gen,
                               **kw)


def _q1(tmp_path):
    rows = _rows(tmp_path)
    return [r for r in rows if r["query"]["qid"] == "q1"]


# ------------------------------------------------------------ RES shadow_*
async def test_cx_shadow_change_without_offer_没有新查询也作废(tmp_path):
    """RES:运行时换图 / 换会话又换回来,中间没有任何 offer —— 旧查询 q1 必须作废。"""
    p = Slow()
    sh = Shadow3D(p, tmp_path)
    sh.offer(mkq(1))
    await asyncio.sleep(0.1)
    sh.on_identity_change("map_switch:other")            # 运行时钩子(换图 → 换回)
    sh.on_identity_change("map_switch:hall")
    await asyncio.sleep(0.6)
    await sh.close()
    r1 = _q1(tmp_path)
    assert r1 and r1[0]["discard"].startswith("revoked_gen") and r1[0]["agree"] == "n/a"
    assert p.killed == 1


async def test_cx_shadow_change_without_offer_探针兜底(tmp_path):
    """没有钩子也没有 offer:在算期间的身份探针发现后端代次变了 → 作废。"""
    p = Slow()
    sh = Shadow3D(p, tmp_path)
    now = {"k": (("hall", "1"), "D1", "e-1")}
    sh.probe = lambda: now["k"]
    q = mkq(1)
    assert Shadow3D._key(q) == now["k"]
    sh.offer(q)
    await asyncio.sleep(0.05)
    now["k"] = (("hall", "1"), "D1", "e-2")
    await asyncio.sleep(0.8)
    await sh.close()
    assert _q1(tmp_path)[0]["discard"].startswith("revoked_gen") and sh.identity_gen == 1


async def test_cx_shadow_ABA_with_offers(tmp_path):
    p = Slow()
    sh = Shadow3D(p, tmp_path)
    sh.offer(mkq(1))
    await asyncio.sleep(0.1)
    sh.offer(mkq(2, mref=("other", "1")))
    sh.offer(mkq(3))
    await asyncio.sleep(1.5)
    await sh.close()
    assert _q1(tmp_path)[0]["discard"] in ("revoked_map", "revoked_session") \
        or _q1(tmp_path)[0]["discard"].startswith("revoked")


async def test_cx_shadow_same_ref_new_digest_同名图换内容也撤销(tmp_path):
    p = Slow()
    sh = Shadow3D(p, tmp_path)
    sh.offer(mkq(1))
    await asyncio.sleep(0.1)
    sh.offer(mkq(2, digest="D2"))
    await asyncio.sleep(1.2)
    await sh.close()
    assert _q1(tmp_path)[0]["discard"] == "revoked_map" and p.killed == 1


async def test_快照之后身份变了_交来时就作废(tmp_path):
    """判定那一刻记的代次;等里程的 0.2 s 里换了图 → 交来时代次对不上 → 不排队。"""
    p = Slow(dt=0.01)
    sh = Shadow3D(p, tmp_path)
    old = mkq(1, gen=sh.identity_gen)
    sh.on_identity_change("map_switch")
    sh.offer(old)
    await asyncio.sleep(0.2)
    await sh.close()
    assert not p.seen and _q1(tmp_path)[0]["discard"] == "revoked_before_offer"


async def test_在算期间开始任务_当场取消(tmp_path):
    p = Slow(dt=2.0)
    sh = Shadow3D(p, tmp_path)
    busy = {"b": False}
    sh.busy = lambda: busy["b"]
    sh.offer(mkq(1))
    await asyncio.sleep(0.1)
    t0 = time.monotonic()
    busy["b"] = True
    while p.killed == 0 and time.monotonic() - t0 < 1.0:
        await asyncio.sleep(0.02)
    assert p.killed == 1 and time.monotonic() - t0 <= 0.5     # 不等算完、不等下一次 offer
    await asyncio.sleep(2.2)
    await sh.close()
    assert _q1(tmp_path)[0]["discard"] == "task_active" and sh.stats["busy_cancel"] == 1


# ------------------------------------------------------------ 升级不延长总预算
class Deadlined(Slow):
    def __init__(self):
        super().__init__(dt=0.05, escalate="global")

    def deadline_for(self, q):
        return q.attempt_deadline_ns if q.attempt_deadline_ns is not None \
            else time.monotonic_ns() + int(45e9)


async def test_局部没找到_升级全局_用同一个尝试截止(tmp_path):
    p = Deadlined()
    sh = Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]                     # 第 4 轮 C8:运行时的身份探针
    sh.offer(mkq(1, level="local", window=(1.0, 2.0, 0.0, 3.0, 20.0)))
    await asyncio.sleep(0.5)
    await sh.close()
    assert [q.level for q in p.seen] == ["local", "global"] and sh.stats["escalated"] == 1
    assert p.seen[0].attempt_deadline_ns == p.seen[1].attempt_deadline_ns is not None
    assert p.seen[1].window is None


# ------------------------------------------------------------ 客户端截止封顶
HANG = r'''
import json, sys, time
for line in sys.stdin:
    r = json.loads(line)
    if r.get("op") == "warm":
        continue
    time.sleep(1000)
'''


async def test_worker卡住_按整次尝试截止返回_不加60秒(tmp_path):
    w = tmp_path / "hang.py"
    w.write_text(HANG)
    p = Loc3DProvider([sys.executable, str(w)])
    q = dataclasses.replace(mkq(1), bag_id="b", capture_sensor_ns=1, map_dir="/m",
                            attempt_deadline_ns=time.monotonic_ns() + int(1.0e9))
    t0 = time.monotonic()
    try:
        r = await p.evaluate(q)
    finally:
        await p.close()
    took = time.monotonic() - t0
    assert r.void == "timeout" and r.pose is None
    assert took <= 1.0 + SH.CLEANUP_GRACE_S + 0.5, took
    assert p.stats["killed"] == 1


def test_收到时已过截止_不当证据():
    p = Loc3DProvider(["true"])
    req = {"req_id": "r", "level": "global", "op": "query", "ident": {"gen": 1},
           "map": {"identity": {"digest": "d"}}, "clock": {"boot_id": "b",
                                                           "deadline_mono_ns": 100}}
    d = {"schema": SH.LOC3D_SCHEMA, "req_id": "r", "status": "done", "forms": {},
         "ident": {"gen": 1}, "map": {"identity": {"digest": "d"}}, "clock": req["clock"]}
    assert p.parse(d, req=req, received_ns=101).void == "late"
    assert p.parse(dict(d, clock={"boot_id": "x", "deadline_mono_ns": 100}), req=req,
                   received_ns=50).void == "identity_mismatch"


def test_单次查询截止不超过整次尝试():
    p = Loc3DProvider(["true"], query_budget_s=45.0)
    dl = time.monotonic_ns() + int(2e9)
    assert p.deadline_for(mkq(1, attempt_deadline_ns=dl)) == dl
    assert p.deadline_for(mkq(1)) > dl


# ------------------------------------------------------------ 可信先验
def _tp(**kw):
    d = dict(pose=(10.0, 5.0, math.pi / 2), odom=(1.0, 1.0, 0.0), segment=3, path=100.0,
             turned=2.0, at=50.0, map_key=("hall", "1", "D1"), session=4, how="verify")
    d.update(kw)
    return TrustedPose(**d)


#: 第 4 轮 A5:里程连续性契约确认过(身份、新鲜、有效、没冻结)
_OH = {"status": "VALID"}


def test_预测_同一段里程_SE2相对变换():
    # 里程前进 2 m(里程系 x 方向);可信位姿朝北 → 地图里往北 2 m
    pr, why = predict(_tp(), odom=(3.0, 1.0, 0.0), segment=3, path=102.0, turned=2.1,
                      now=55.0, map_key=("hall", "1", "D1"), odom_health=_OH)
    assert why == "" and pr is not None
    assert abs(pr.pose[0] - 10.0) < 1e-9 and abs(pr.pose[1] - 7.0) < 1e-9
    assert pr.sigma_pos_m > 0 and pr.sigma_yaw_deg > 0 and pr.sigma_pos_m != pr.sigma_yaw_deg
    assert pr.trust["verified"] is True and pr.trust["segment"] == 3


@pytest.mark.parametrize("kw,frag", [
    ({"segment": 4}, "里程断过"),
    ({"map_key": ("hall", "1", "D2")}, "别的图"),
    ({"now": 50.0 + LAST_TRUSTED_MAX_AGE_S + 1}, "太旧"),
    ({"path": 200.0}, "太远"),
])
def test_预测_断段_换图_太旧_太远_都不给(kw, frag):
    args = dict(odom=(3.0, 1.0, 0.0), segment=3, path=102.0, turned=2.0, now=55.0,
                map_key=("hall", "1", "D1"), odom_health=_OH)
    args.update(kw)
    pr, why = predict(_tp(), **args)
    assert pr is None and frag in why
    assert predict(None, **args)[0] is None


def test_分级_没核过的候选只当提示_不开窗口():
    p = classify3(committed=False, tracking=False, last_trusted=None,
                  candidate=(1.0, 2.0, 0.5))
    assert p.level == "global" and p.window is None and p.hint_deg is not None
    pr, _ = predict(_tp(), odom=(3.0, 1.0, 0.0), segment=3, path=102.0, turned=2.0, now=55.0,
                    map_key=("hall", "1", "D1"), odom_health=_OH)
    p = classify3(committed=False, tracking=False, last_trusted=pr, candidate=(1.0, 2.0, 0.5))
    assert p.level == "local" and p.window[3] <= LOCAL_MAX_M and p.trust["verified"] is True
    p = classify3(committed=True, tracking=True, last_trusted=pr, current=(1.0, 2.0, 0.0))
    assert p.level == "tracking" and p.op == "check" and p.window is None


# ------------------------------------------------------------ 地图身份(D81)
def test_地图身份_读清单_旁路库_旧图没有(tmp_path):
    from nexwar_contract.backend_manifest import SCHEMA
    m = {"schema": SCHEMA, "map_id": "hall", "version": "1", "sensor_kind": "3d",
         "backend": "nav3d", "digest_alg": "tree_sha256/v1", "digest": "a" * 64,
         "calibration_ids": ["cal"]}
    d = tmp_path / "m"
    d.mkdir()
    assert SH.map_identity(str(d), ("hall", "1"), env={}) is None           # 旧图
    store = tmp_path / "store" / "hall"
    store.mkdir(parents=True)
    (store / "1.json").write_text(json.dumps(m))
    env = {SH.ENV_MANIFEST_STORE: str(tmp_path / "store")}
    assert SH.map_identity(str(d), ("hall", "1"), env=env) == ("hall", "1", "tree_sha256/v1",
                                                                  "a" * 64)
    (d / "map_manifest.json").write_text(json.dumps(dict(m, digest="b" * 64)))
    assert SH.map_identity(str(d), ("hall", "1"), env=env)[3] == "b" * 64    # 目录里的优先


# ------------------------------------------------------------ 资源
def test_进程树资源_含子进程():
    import subprocess
    p = subprocess.Popen([sys.executable, "-c",
                          "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',"
                          "'import time; t=time.time()\\nwhile time.time()-t<0.6: pass']);"
                          "time.sleep(1.0)"])
    try:
        time.sleep(0.8)
        u = SH.proc_tree_usage(p.pid)
        assert u["pids"] >= 2 and u["cpu_s"] > 0.2 and u["rss_mb"] > 1
    finally:
        p.wait(5)
    assert SH.proc_tree_usage(None)["pids"] == 0


def test_CPU约束_解析和装配():
    assert SH.parse_cpus("4-7") == {4, 5, 6, 7} and SH.parse_cpus("1,3") == {1, 3}
    assert SH.parse_cpus("") is None
    s = SH.from_env(__import__("pathlib").Path("/tmp/pxd-unused"),
                    {"NEXWAR_SHADOW3D": "1", "NEXWAR_SHADOW3D_PROVIDER": "loc3d",
                     "NEXWAR_SHADOW3D_LOC3D_PY": "/py", "NEXWAR_SHADOW3D_CPUS": "2-3",
                     "NEXWAR_SHADOW3D_WRAP": "nice -n 5"})
    assert s.provider.cpus == {2, 3} and s.provider.cmd[:3] == ["nice", "-n", "5"]


async def test_CPU约束_子进程真的被绑住(tmp_path):
    if len(os.sched_getaffinity(0)) < 2:
        pytest.skip("单核")
    cpu = min(os.sched_getaffinity(0))
    w = tmp_path / "aff.py"
    w.write_text("import os,sys,json\nfor l in sys.stdin:\n"
                 "    print(json.dumps(sorted(os.sched_getaffinity(0))), flush=True)\n")
    p = Loc3DProvider([sys.executable, str(w)], cpus={cpu})
    try:
        pr = await p._ensure()
        pr.stdin.write(b"x\n")
        await pr.stdin.drain()
        line = await asyncio.wait_for(pr.stdout.readline(), 5)
    finally:
        await p.close()
    assert json.loads(line) == [cpu]


# ------------------------------------------------------------ 运行时接线(源码事实)
def _src(name):
    return "".join(inspect.getsource(getattr(c, name)) for c in vars(RT).values()
                   if inspect.isclass(c) and hasattr(c, name))


def test_运行时_会话作废和换会话都通知影子():
    assert "on_identity_change" in _src("_loc_revoke")
    assert "on_identity_change" in _src("_loc_commit")
    assert "on_identity_change" in _src("_switch_map")


def test_运行时_只有核过才记可信先验():
    v = _src("_verify")
    i = v.index("confirm_verified")
    assert "_sh_trust" in v[i:] and "_sh_trust" not in v[:i]
    assert "_sh_trust" in _src("_renew")
    b = _src("_shadow_stage")
    assert "sgen=sh.identity_gen" in b                    # 代次在判定那一刻取


# ------------------------------------------------------------ C6:周期记录 + v3b 导出
def test_周期记录_默认关_开了记周期(tmp_path, monkeypatch):
    from nexwar_agent import cycle_log as CL
    CL.reset_for_test()
    monkeypatch.delenv(CL.ENV, raising=False)
    CL.tick("ctl")
    assert CL._LOG is None                                  # 默认关
    CL.reset_for_test()
    f = tmp_path / "cyc.jsonl"
    monkeypatch.setenv(CL.ENV, str(f))
    for _ in range(3):
        CL.tick("ctl")
        CL.tick("loc")
        time.sleep(0.01)
    CL.reset_for_test()
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    assert {r["loop"] for r in rows} == {"ctl", "loc"} and len(rows) == 4
    assert all(r["period_ms"] >= 5 for r in rows)


async def test_影子记录导出成v3b格式(tmp_path):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "s2v", Path(__file__).resolve().parents[3] / "tools" / "shadow3d_to_v3b.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    p = Slow(dt=0.01)
    sh = Shadow3D(p, tmp_path / "sh")
    sh.probe = lambda: sh._latest[:3]
    sh.offer(mkq(1))
    await asyncio.sleep(0.2)
    await sh.close()
    cyc = tmp_path / "c.jsonl"
    cyc.write_text("\n".join(json.dumps(r) for r in (
        {"loop": "agent_ctl", "t": 1.0, "period_ms": 50.0},          # 代理循环:不冒充执行端
        {"loop": "loc_backend", "t": 1.1, "period_ms": 100.0})) + "\n")
    assert m.main(["--shadow", str(tmp_path / "sh"), "--cycle-on", str(cyc),
                   "--out", str(tmp_path / "o")]) == 0
    # N2:台账保留每一行;这条没有点数 / 帧数,冻结 v3b 判不了 → 不进 shadow.jsonl,单列
    r = json.loads((tmp_path / "o" / "ledger.jsonl").read_text().splitlines()[0])
    assert (tmp_path / "o" / "shadow.jsonl").read_text() == ""
    assert json.loads((tmp_path / "o" / "v3b_unjudgeable.jsonl").read_text())["v3b_excluded"] \
        == "completeness_fields_missing"
    for k in ("req_id", "epoch", "seq", "session", "map_digest", "t_req", "t_in", "t_done",
              "outcome", "n_pts", "sectors", "frames", "frames_expected", "best", "writes"):
        assert k in r
    # 第 4 轮 F / N2:没给生产记录 → 写回 UNKNOWN(log_missing),不是写死的空数组
    assert r["outcome"] == "accept_shadow" and r["writes"] == ["UNKNOWN:log_missing"]
    assert r["writes_detail"] is None and r["map_digest"] == "D1"
    tim = (tmp_path / "o" / "timing_on.jsonl").read_text()
    assert tim.count('"loc"') == 1 and '"ctl"' not in tim
