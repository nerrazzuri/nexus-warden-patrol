"""3D-P0 第 4 轮收口整改(RES 复测 9513ffdd 的 12 项确认缺陷)—— 代理一侧。

保留 RES 原反例的输入和判读口径(``research/navbench/p3d/v2_retest_agent.py`` @9513ffdd);
真实类:``AgentRuntime`` 的方法(桩 ``self``,缺的方法回落到真实方法)、``BridgeLocalizer``、
``Shadow3D``、``Loc3DProvider``;另有一条**真代理 + 仿真机器人 + 仿真定位器**的运行时接线
(可信 → 短暂丢失 → 局部 → 核对 → 恢复)。

| RES 缺陷 | 用例 |
|---|---|
| 1 短暂丢失清掉锚点 | ``test_缺陷1_*``、``test_接线_*`` |
| 2 重新核对判错没清锚点 | ``test_缺陷2_*`` |
| 3 冻结里程照样预测 | ``test_缺陷3_*`` |
| 4 核验阶段自开窗口 | ``test_缺陷4_*``、``test_接线_*`` |
| 5 排队时间不算截止 | ``test_缺陷5_*`` |
| 6 各阶段各自计时 | ``test_缺陷6_*`` |
| 7 探针间隔里的身份变化 | ``test_缺陷7_*`` |
| 8 代理清单缓存不失效 | ``test_缺陷8_*`` |
| 10 L 不可用时 S 当主结论 | ``test_缺陷10_*`` |
| 11 UNKNOWN 证据照样给位姿 | ``test_缺陷11_*`` |
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace as _NS

import pytest
from test_runtime_localizer import (
    _候选不等时间,  # noqa: F401 - autouse 夹具跟着用
    台子,
)

from nexwar_agent import runtime as RT
from nexwar_agent import shadow3d as SH
from nexwar_agent.bridge_localizer import BridgeLocalizer
from nexwar_agent.loc3d_lifecycle import (
    BRIEF_LOSS_KINDS,
    TrustedPose,
    anchor_after_void,
    classify3,
    predict,
)

_VALID = {"status": "VALID"}
IDA = ("hall", "1", "tree_sha256/v1", "D1")


class NS(_NS):
    """桩 ``self``:没有的方法回落到真实 ``AgentRuntime`` 的方法(跟 RES 复测脚本的适配一样)。"""

    def __getattr__(self, name):
        f = getattr(RT.AgentRuntime, name, None)
        if callable(f):
            return f.__get__(self)
        raise AttributeError(name)


def mkq(i, *, gen=0, mref=("hall", "1"), digest="D1", sess=1, epoch="e1", attempt="a1",
        stage="verify", **kw):
    base = dict(qid=f"q{i}", wall_ms=0, mono_s=time.monotonic(), map_ref=mref,
                map_dir="/nonexistent", loc_session=sess, src_epoch=epoch, src_seq=i,
                candidate=(1.0, 2.0, 0.0), candidate_gen=i, prod_verify_ok=False,
                prod_verify_why="", prod_ambiguous=False, prod_detail_json="{}",
                prod_committed=False, prod_verify_s=0.0, icp_quality=None, stage=stage,
                outcome="", attempt_id=attempt, bag_id="/b", capture_sensor_ns=1,
                align_err_s=0.0, map_digest=None, gen=gen,
                map_identity=(mref[0], mref[1], "tree_sha256/v1", digest))
    base.update(kw)
    return SH.ShadowQuery(**base)


class Stub:
    name, hard_timeout_s, queue_max = "stub", 10.0, 4

    def __init__(self, dt=0.4, budget_s=None, escalate=None):
        self.dt = dt if isinstance(dt, dict) else {}
        self.dt0 = dt if not isinstance(dt, dict) else 0.4
        self.seen, self.killed, self.esc = [], 0, escalate
        if budget_s is not None:
            self._real = SH.Loc3DProvider(["true"], query_budget_s=budget_s)
            self.deadline_for = self._real.deadline_for

    async def evaluate(self, q):
        self.seen.append({"qid": q.qid, "level": q.level, "purpose": q.purpose,
                          "window": q.window, "attempt_deadline_ns": q.attempt_deadline_ns,
                          "start_ns": time.monotonic_ns()})
        await asyncio.sleep(self.dt.get(q.qid, self.dt0))
        return SH.ShadowResult(provider="stub", proxy=True, decision="accept",
                               pose=(1.0, 2.0, 0.0),
                               escalate=self.esc if q.level == "local" else None)

    def kill(self):
        self.killed += 1


def rows_of(d):
    return [json.loads(x) for f in sorted(Path(d).glob("shadow3d.*.jsonl"))
            for x in f.read_text().splitlines()]


def row(d, qid):
    r = [x for x in rows_of(d) if x["query"]["qid"] == qid]
    return r[0] if r else None


def tp(**kw):
    d = dict(pose=(10.0, 5.0, 0.0), odom=(0.0, 0.0, 0.0), segment=3, path=100.0, turned=2.0,
             at=time.monotonic(), map_key=("hall", "1", "D1"), session=1, how="verify")
    d.update(kw)
    return TrustedPose(**d)


# ================================================================== A 历史锚点与里程
@pytest.mark.parametrize("kind", BRIEF_LOSS_KINDS)
def test_缺陷1_短暂失锁_留历史锚点_只给恢复搜索(tmp_path, kind):
    """RES loss_clears_trusted 原输入:可信 → 定位器说 lost → 真 ``_loc_revoke``。"""
    bl = BridgeLocalizer(monotonic=time.monotonic)
    shd = SH.Shadow3D(Stub(), tmp_path)
    rt = NS(shadow3d=shd, _sh_trusted=tp(), _sh_anchor={},
            arbiter=_NS(moving=False, revoke=lambda why: False), parts=None,
            _tasks_idle=lambda: True, _recovering=False)
    rt._anchor_now = lambda: bl                          # 真运行时:锚就是这个定位器
    bl.on_void = lambda why: RT.AgentRuntime._loc_revoke(rt, why)
    if kind == "lost":
        bl.on_state(_NS(state="lost", reason="短暂失锁", fatal=None))
    else:
        bl._void("构造", kind)
    assert bl.void_kind == kind
    assert rt._sh_trusted is not None                    # 留着,只给恢复搜索
    assert rt._sh_anchor["current"] is False and rt._sh_anchor["kept"] is True
    pr, why = predict(rt._sh_trusted, odom=(0.5, 0.0, 0.0), segment=3, path=100.5, turned=2.0,
                      now=time.monotonic() + 2.0, map_key=("hall", "1", "D1"),
                      odom_health=_VALID)
    plan = classify3(committed=False, tracking=False, last_trusted=pr, why_no_pred=why)
    assert plan.level == "local" and plan.purpose != "disambiguation"
    assert shd.identity_gen == 1                          # 当前可信度照样清(身份代次 +1)


@pytest.mark.parametrize("kind", ["map_switch", "reset_pose", "moved", "fatal", "unknown", ""])
def test_缺陷1_换图_重设位置_搬动_严重异常_不知道_锚点作废(tmp_path, kind):
    assert anchor_after_void(kind or "unknown")[0] is False
    bl = BridgeLocalizer(monotonic=time.monotonic)
    rt = NS(shadow3d=SH.Shadow3D(Stub(), tmp_path), _sh_trusted=tp(), _sh_anchor={},
            arbiter=_NS(moving=False, revoke=lambda why: False), parts=None,
            _tasks_idle=lambda: True, _recovering=False)
    rt._anchor_now = lambda: bl
    bl.void_kind = kind
    RT.AgentRuntime._loc_revoke(rt, "构造")
    assert rt._sh_trusted is None and rt._sh_anchor["kept"] is False


def test_缺陷1_不认识的作废种类_一律按未知作废():
    assert anchor_after_void("什么都不是")[0] is False


async def _true():
    return True


@pytest.mark.parametrize("ok,why,kept", [(False, "点云对不上(当前位姿错)", False),
                                          (True, "过了但定位器已离开", True)])
async def test_缺陷2_重新核对判错_锚点作废_过期不动(tmp_path, ok, why, kept):
    """RES prior_rejection:renew_rejected 原输入。"""
    async def _v(pose):
        return _NS(ok=ok, why=why, detail={})
    rt = NS(_sh_trusted=tp(at=time.monotonic()), _sh_anchor={},
            shadow3d=SH.Shadow3D(Stub(), tmp_path), hal=_NS(stopped=_true),
            verifier=_NS(verify=_v), loc_stats=_NS(check=lambda *a, **k: None),
            _mono=time.monotonic, _verify_next=0.0)
    a = _NS(budget_pose=lambda: _NS(pose=(10.0, 5.0, 0.0), map_ref=("hall", "1"), fix=None),
            renew_absolute=lambda t, w: False)
    await RT.AgentRuntime._renew(rt, a)
    assert (rt._sh_trusted is not None) is kept


async def test_缺陷2_重新核对出错_套错图_锚点作废(tmp_path):
    async def _boom(pose):
        raise RuntimeError("核对坏了")

    async def _wrong(pose):
        return _NS(ok=True, why="", detail={"map": ["other", "1"]})
    for v in (_boom, _wrong):
        rt = NS(_sh_trusted=tp(), _sh_anchor={}, shadow3d=SH.Shadow3D(Stub(), tmp_path),
                hal=_NS(stopped=_true), verifier=_NS(verify=v),
                loc_stats=_NS(check=lambda *a, **k: None), _mono=time.monotonic,
                _verify_next=0.0)
        a = _NS(budget_pose=lambda: _NS(pose=(10.0, 5.0, 0.0), map_ref=("hall", "1"), fix=None))
        await RT.AgentRuntime._renew(rt, a)
        assert rt._sh_trusted is None, v


def _feed(bl, clock, n, *, stamp=None, dt=0.1, step=0.0, frame="odom"):
    for i in range(n):
        clock[0] += dt
        st = stamp if stamp is not None else int(clock[0] * 1e9)
        bl.update((1.0 + step * i, 2.0, 0.3), True, stamp_ns=st, frame_id=frame)


def test_缺陷3_冻结里程_同一段也不预测():
    """RES frozen_odom_segment:驱动一直发同一份「有效」里程(时间戳不动)。"""
    clock = [100.0]
    bl = BridgeLocalizer(monotonic=lambda: clock[0])
    _feed(bl, clock, 5)                                   # 正常:源端时间在走
    assert bl.odom_health()["status"] == "VALID"
    seg0 = bl._odom_seg
    _feed(bl, clock, 30, stamp=int(clock[0] * 1e9))       # 冻住 3 秒
    h = bl.odom_health()
    assert h["status"] != "VALID", h
    t = tp(odom=(1.0, 2.0, 0.3), segment=seg0, path=bl._path, at=clock[0])
    p, why = predict(t, odom=tuple(bl._odom), segment=bl._odom_seg, path=bl._path,
                     turned=bl._turned, now=clock[0] + 1.0, map_key=("hall", "1", "D1"),
                     odom_health=h)
    assert p is None and why
    _feed(bl, clock, 3)                                   # 解冻:另起一段,旧锚点对不上段
    assert bl._odom_seg != seg0


def test_缺陷3_只有读取时间_没有源端时间_里程连续性UNKNOWN():
    """D1 Max HAL 的里程时间是代理读的时刻(``stamp_kind = "read"``):判不了冻结 → UNKNOWN。"""
    bl = BridgeLocalizer(monotonic=time.monotonic)
    for _ in range(5):
        bl.update((1.0, 2.0, 0.3), True)
    assert bl.odom_health()["status"] == "UNKNOWN"
    t = tp(odom=(1.0, 2.0, 0.3), segment=bl._odom_seg)
    assert predict(t, odom=(1.0, 2.0, 0.3), segment=bl._odom_seg, path=bl._path,
                   turned=bl._turned, now=time.monotonic(), map_key=("hall", "1", "D1"),
                   odom_health=bl.odom_health())[0] is None


@pytest.mark.parametrize("change", ["frame", "backwards", "invalid", "epoch"])
def test_缺陷3_里程身份变了_时间倒退_无效_后端代次_都另起一段(change):
    clock = [100.0]
    bl = BridgeLocalizer(monotonic=lambda: clock[0])
    _feed(bl, clock, 5)
    seg0 = bl._odom_seg
    if change == "frame":
        _feed(bl, clock, 2, frame="odom2")
    elif change == "backwards":
        _feed(bl, clock, 1, stamp=int((clock[0] - 50) * 1e9))
    elif change == "invalid":
        bl.update((1.0, 2.0, 0.3), False)
    else:
        bl._epoch += 1
        _feed(bl, clock, 1)
    assert bl._odom_seg != seg0


def test_A6_锚点取被核那一帧配上的里程_不是核完那一刻的():
    """RES trusted_time_mismatch:核对期间车走了 0.8 m —— 锚点的里程必须是被核那一帧的。"""
    rt = NS(shadow3d=object(), _sh_trusted=None, _sh_anchor={}, _mono=time.monotonic)
    rt._sh_map_identity = lambda a: IDA
    fix = _NS(pose=(10.0, 5.0, 0.0), odom=(0.0, 0.0, 0.0), seg=3, path=100.0, turned=2.0,
              at=time.monotonic())
    a = _NS(map_ref=("hall", "1"), session=1, _odom=(0.8, 0.0, 0.0), _odom_id="odom")
    RT.AgentRuntime._sh_trust(rt, a, fix, "verify")
    t = rt._sh_trusted
    assert t.odom == (0.0, 0.0, 0.0) and t.segment == 3 and t.path == 100.0
    p, _ = predict(t, odom=(1.8, 0.0, 0.0), segment=3, path=101.8, turned=2.0,
                   now=time.monotonic() + 3.0, map_key=("hall", "1", "D1"), odom_health=_VALID,
                   odom_id="odom")
    assert abs(p.pose[0] - 11.8) < 1e-9                   # 没有 0.8 m 的偏
    RT.AgentRuntime._sh_trust(rt, a, _NS(pose=(1, 2, 3), odom=None, seg=3), "verify")
    assert rt._sh_trusted is None                         # 那一帧没配上里程:不记


# ================================================================== B 独立核验
def test_缺陷4_核验阶段_不以候选开窗口_走全局消歧加一致性检查():
    pr, _ = predict(tp(), odom=(0.0, 0.0, 0.0), segment=3, path=100.0, turned=2.0,
                    now=time.monotonic(), map_key=("hall", "1", "D1"), odom_health=_VALID)
    p = classify3(committed=False, tracking=False, last_trusted=pr, candidate=(132.0, 4.0, 0.0),
                  stage="verify")
    assert p.level == "global" and p.window is None and p.purpose == "disambiguation"
    assert p.consistency_deg is not None and abs(p.consistency_deg[0] - 132.0) < 1e-9
    # 这次尝试自己刚核过的锚点不给它开窗口
    t = tp(attempt_id="att-9")
    assert predict(t, odom=(0.0, 0.0, 0.0), segment=3, path=100.0, turned=2.0,
                   now=time.monotonic(), map_key=("hall", "1", "D1"), odom_health=_VALID,
                   exclude_attempt="att-9")[0] is None


async def test_缺陷4_运行时核对_先交影子_后记锚点(tmp_path):
    """真 ``_verify``:生产核过 → 先交影子(那一刻还没有这次的锚点),之后才记可信锚点。"""
    order = []

    async def _v(pose):
        return _NS(ok=True, why="ok", detail={}, ambiguous=False)
    fix = _NS(pose=(132.0, 4.0, 0.0), odom=(0.0, 0.0, 0.0), seg=3, path=1.0, turned=0.0,
              at=time.monotonic())
    rt = NS(shadow3d=object(), _sh_trusted=None, _sh_anchor={}, _sh_attempts={7: "att-7"},
            verifier=_NS(verify=_v), loc_stats=_NS(check=lambda *a, **k: None),
            _mono=time.monotonic, _verify_next=0.0)
    rt._sh_map_identity = lambda a: IDA
    rt._shadow_offer = lambda *a, **k: order.append(("offer", rt._sh_trusted))
    a = _NS(verify_fix=fix, confirm_verified=lambda g, p, w: True, map_ref=("hall", "1"),
            session=1, _odom_id="odom")
    await RT.AgentRuntime._verify(rt, a, (7, (132.0, 4.0, 0.0)))
    assert order == [("offer", None)]
    assert rt._sh_trusted is not None and rt._sh_trusted.attempt_id == "att-7"


async def test_缺陷4_候选在锚点窗口里核对没过_锚点作废(tmp_path):
    async def _v(pose):
        return _NS(ok=False, why="对不上", detail={}, ambiguous=False)
    rt = NS(shadow3d=object(), _sh_trusted=tp(at=time.monotonic()), _sh_anchor={},
            _sh_attempts={}, verifier=_NS(verify=_v),
            loc_stats=_NS(check=lambda *a, **k: None), _mono=time.monotonic, _verify_next=0.0)
    rt._sh_map_identity = lambda a: IDA
    rt._shadow_offer = lambda *a, **k: None
    a = _NS(verify_fix=None, verify_failed=lambda g, w: None, map_ref=("hall", "1"),
            _odom=(0.0, 0.0, 0.0), _odom_seg=3, _path=100.0, _turned=2.0, _odom_id=None,
            odom_health=lambda: _VALID)
    await RT.AgentRuntime._verify(rt, a, (1, (40.0, 40.0, 0.0)))       # 窗口外:不动
    assert rt._sh_trusted is not None
    await RT.AgentRuntime._verify(rt, a, (2, (10.5, 5.0, 0.0)))        # 窗口里:作废
    assert rt._sh_trusted is None


# ================================================================== C 截止 / 身份 / 并发
async def test_缺陷5_排队时间算进截止(tmp_path):
    """RES queue_time 原输入:单次预算 2 s,q2 排在 1.5 s 的 q1 后面。"""
    p = Stub(dt={"q1": 1.5, "q2": 0.05}, budget_s=2.0)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    sh.offer(mkq(1))
    await asyncio.sleep(0.05)
    t_q2 = time.monotonic_ns()
    sh.offer(mkq(2))
    await asyncio.sleep(2.5)
    await sh.close()
    s2 = [s for s in p.seen if s["qid"] == "q2"][0]
    assert (s2["attempt_deadline_ns"] - t_q2) / 1e9 <= 2.05


async def test_缺陷6_同一尝试的各阶段共用一个截止_过了就不再起查询(tmp_path):
    """RES attempt_stages 原输入:find / reloc / verify 三个阶段,各隔 1.1 s,单次预算 2 s。"""
    p = Stub(dt=1.0, budget_s=2.0)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    t_first = time.monotonic_ns()
    for i, stage in enumerate(("find", "reloc", "verify"), 1):
        sh.offer(mkq(i, attempt="att-1", stage=stage))
        await asyncio.sleep(1.1)
    await sh.close()
    dl = {s["attempt_deadline_ns"] for s in p.seen}
    assert len(dl) == 1 and max(dl) - t_first <= 2.05e9
    assert sh.stats["attempt_expired"] >= 1                   # 第三个阶段:截止已过,不另起
    assert row(tmp_path, "q3")["discard"] == "attempt_expired"


async def test_缺陷6_运行时给的尝试截止_后来阶段带更晚的也不认(tmp_path):
    p = Stub(dt=0.05)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    t0 = time.monotonic_ns()
    sh.offer(mkq(1, attempt="a", attempt_deadline_ns=t0 + int(5e9)))
    sh.offer(mkq(2, attempt="a", attempt_deadline_ns=t0 + int(50e9)))
    await asyncio.sleep(0.3)
    await sh.close()
    assert {s["attempt_deadline_ns"] for s in p.seen} == {t0 + int(5e9)}


async def test_局部没找到_升级全局_同一个截止_身份核实不了也照样升级但证据记不足(tmp_path):
    """RES escalation 原输入(桩 worker 回 escalate = global;没有探针)。"""
    p = Stub(dt=0.2, budget_s=5.0, escalate="global")
    sh = SH.Shadow3D(p, tmp_path)
    sh.offer(mkq(1, level="local", window=(10.0, 5.0, 0.0, 3.9, 19.0),
                 window_trust_json='{"verified": true}'))
    await asyncio.sleep(1.0)
    await sh.close()
    assert [(s["qid"], s["level"]) for s in p.seen] == [("q1", "local"), ("q1/global", "global")]
    assert p.seen[0]["attempt_deadline_ns"] == p.seen[1]["attempt_deadline_ns"]
    assert {r["discard"] for r in rows_of(tmp_path)} == {"identity_unverifiable"}
    assert {r["evidence_class"] for r in rows_of(tmp_path)} == {"void"}


async def test_缺陷7_收结果那一刻身份变了_作废(tmp_path):
    """RES probe_race 原输入:结果回来前 50 ms 后端代次变了(没走钩子,探针 0.2 s 一次)。"""
    p = Stub(dt=0.5)
    sh = SH.Shadow3D(p, tmp_path)
    key = {"k": (("hall", "1"), "D1", "e1")}
    sh.probe = lambda: key["k"]
    sh.offer(mkq(1))
    await asyncio.sleep(0.45)
    key["k"] = (("hall", "1"), "D1", "e2")
    await asyncio.sleep(0.6)
    await sh.close()
    r = row(tmp_path, "q1")
    assert r["discard"] == "identity_changed_at_accept" and r["agree"] == "n/a"
    assert r["evidence_class"] == "historical_diagnostic"
    assert r["cost"]["identity_at_accept"] == "CHANGED"
    ev = [json.loads(x) for f in (tmp_path / "events").glob("identity_events.*.jsonl")
          for x in f.read_text().splitlines()]
    assert any(e["reason"] == "probe_at_accept" for e in ev)       # 身份事件流落盘


async def test_C4_首次提交也推进代次_提交前发出的只进历史诊断(tmp_path):
    """RES commit_attribution:first_commit 原输入 + 负责人决定(提交不保留代次)。"""
    p = Stub(dt=0.5)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    sess = {"n": None}
    sh.session_probe = lambda: sess["n"]
    rt = NS(arbiter=_NS(session=None, switch=lambda n: sess.update(n=n)), parts=None,
            shadow3d=sh, _recovering=False, permits=_NS(hold_after_recovery=lambda n: None))
    sh.offer(mkq(1, sess=None, stage="commit_wait"))
    await asyncio.sleep(0.1)
    RT.AgentRuntime._loc_commit(rt, 7)
    assert sh.identity_gen == 1 and p.killed == 0          # 首次提交:推进代次,不杀在算的
    await asyncio.sleep(0.8)
    await sh.close()
    r = row(tmp_path, "q1")
    # N1:输入已冻结的在算查询,提交后算完 → historical_commit(历史诊断)
    assert r["discard"] == "historical_commit" and r["evidence_class"] == "historical_diagnostic"
    assert r["session_at_done"] == 7 and r["query"]["loc_session"] is None


def test_缺陷8_同名清单内容变了_代理看得见(tmp_path):
    """RES agent_manifest_cache 原输入。"""
    md = tmp_path / "mapdir"
    md.mkdir()

    def man(dig):
        (md / "map_manifest.json").write_text(json.dumps({
            "schema": "nexwar.backend/1", "map_id": "hall", "version": "1",
            "sensor_kind": "3d", "backend": "nav3d", "digest_alg": "tree_sha256/v1",
            "digest": dig, "calibration_ids": ["cal-research-fake"]}))
    man("a" * 64)
    rt = NS(_sh_ident={})
    a = _NS(_dir=str(md), map_ref=("hall", "1"))
    first = RT.AgentRuntime._sh_map_identity(rt, a)
    man("b" * 64)
    second = RT.AgentRuntime._sh_map_identity(rt, a)
    assert first[3] == "a" * 64 and second[3] == "b" * 64


# ================================================================== 客户端:L 主输入 / 证据
def _form(**over):
    f = {"research_gate": {"decision": "accept", "research_only": True},
         "position": {"status": "VALID", "x": 1.0, "y": 2.0},
         "heading": {"status": "VALID", "yaw_deg": 90.0},
         "search": {"status": "VALID"}, "freshness": {"status": "NOT_APPLICABLE"},
         "input_integrity": {"status": "VALID"}, "capture_physical": {"status": "VALID"},
         "seed": {"x": 1.0, "y": 2.0, "yaw_deg": 90.0, "authoritative": False},
         "engineering": {"role": "primary", "usable": True, "blockers": []}}
    f.update(over)
    return f


_ECHO = {"ident": {"gen": 1, "loc_session": 3}, "map": {"dir": "/m", "identity": {
    "map_id": "m", "version": "v", "digest_alg": "tree_sha256/v1", "digest": "d"}},
    "clock": {"boot_id": "b", "deadline_mono_ns": 10**18}}
_REQ = {"req_id": "r", "level": "global", "op": "query", **_ECHO}


def _reply(forms, ident="VALID"):
    return {"schema": SH.LOC3D_SCHEMA, "req_id": "r", "status": "done", "void": "",
            "forms": forms, "identity": {"status": ident}, **_ECHO}


def test_对照_全对才给接受():
    r = SH.Loc3DProvider(["true"]).parse(_reply({"L": _form()}), req=_REQ, received_ns=1,
                                         calibration="VALID")
    assert r.decision == "accept" and r.pose is not None


def test_缺陷10_L不可用_S不顶上(tmp_path):
    s = _form(engineering={"role": "candidate_diagnostic", "usable": False,
                           "blockers": ["S_candidate_diagnostic_only"]})
    bad_l = _form(input_integrity={"status": "INVALID"}, seed=None,
                  engineering={"role": "primary", "usable": False,
                               "blockers": ["input_integrity_invalid"]})
    for forms in ({"S": s}, {"S": s, "L": bad_l}, {"S": _form()}):
        r = SH.Loc3DProvider(["true"]).parse(_reply(forms), req=_REQ, received_ns=1,
                                             calibration="VALID")
        assert r.decision != "accept" and r.pose is None, forms.keys()
        assert "S_diagnostic" in r.registration or "S" not in forms


@pytest.mark.parametrize("over,ident,cal", [
    ({"freshness": {"status": "UNKNOWN"}}, "VALID", "VALID"),
    ({"capture_physical": {"status": "UNKNOWN"}}, "VALID", "VALID"),
    ({"search": {"status": "INCOMPLETE"}}, "VALID", "VALID"),
    ({}, "INCOMPLETE", "VALID"),
    ({"engineering": {"role": "primary", "usable": False, "blockers": ["ambiguous"]}},
     "VALID", "VALID"),
    ({}, "VALID", "UNKNOWN:没有地图清单"),
    ({}, "VALID", "INVALID:标定是别的机型的"),
])
def test_缺陷11_证据不全_身份不全_有歧义_标定不适用_都不给位姿(over, ident, cal):
    """worker 甚至说「可用」:客户端自己逐项再核(纵深防御)。"""
    r = SH.Loc3DProvider(["true"]).parse(_reply({"L": _form(**over)}, ident), req=_REQ,
                                         received_ns=1, calibration=cal)
    assert r.decision != "accept" and r.pose is None, (over, ident, cal)


# ================================================================== B7 / F / G
def test_B7_已知跟踪_周期三维核验默认关(monkeypatch):
    import inspect
    src = inspect.getsource(RT.AgentRuntime.__init__)
    assert '"NEXWAR_SHADOW3D_TRACK_S", "0"' in src
    assert "_shadow_track_tick" in inspect.getsource(RT.AgentRuntime.step)
    p = classify3(committed=True, tracking=True, last_trusted=None, current=(1.0, 2.0, 0.0))
    assert p.level == "tracking" and p.op == "check" and p.window is None


def test_F_实际写回监控_分得出影子发起的(tmp_path):
    from nexwar_agent import prod_log as PL
    log = PL.ProdLog(str(tmp_path / "prod.jsonl"))
    obj = _NS(switch=lambda n: n, revoke=lambda w: True)
    log.watch(obj, ("switch", "revoke"), "arbiter")
    obj.switch(3)                                         # 生产自己
    fake = str(tmp_path / "nexwar_agent" / "shadow3d.py")
    exec(compile("def go(o):\n    return o.revoke('x')\n", fake, "exec"), g := {})
    g["go"](obj)                                          # 「影子」发起的
    log.close()
    rows = [json.loads(x) for x in (tmp_path / "prod.jsonl").read_text().splitlines()]
    w = [(r["target"], r["from_shadow"]) for r in rows if r["kind"] == "write"]
    assert w == [("arbiter.switch", False), ("arbiter.revoke", True)]
    assert any(r["kind"] == "monitor" for r in rows)


def test_F_导出_有监控才给writes_代理循环不冒充执行端(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "s2v", Path(__file__).resolve().parents[3] / "tools" / "shadow3d_to_v3b.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    row_ = {"query": {"qid": "q1"}, "shadow": {"decision": "accept", "pose": [1, 2, 3]},
            "cost": {"t_in": 1.0, "t_done": 2.0}, "discard": "", "evidence_class": "current_run"}
    r0 = m.shadow_row(row_)                                         # 没日志:UNKNOWN
    assert r0["writes_detail"] is None and r0["writes"] == ["UNKNOWN:log_missing"]
    prod = [{"kind": "monitor", "t": 0.0, "monitored": ["anchor.x"]},
            {"kind": "write", "t": 1.5, "target": "anchor.x", "from_shadow": True},
            {"kind": "write", "t": 1.6, "target": "arbiter.switch", "from_shadow": False},
            {"kind": "sample", "t": 3.0}]
    assert m.shadow_row(row_, prod)["writes_detail"] == [{"t": 1.5, "target": "anchor.x"}]
    assert m.shadow_row(row_, prod)["writes"] == ["anchor.x"]
    assert m.shadow_row(row_, prod[:1] + prod[3:])["writes"] == []   # 测过:真的没有
    h = dict(row_, discard="revoked_gen", evidence_class="historical_diagnostic")
    assert m.outcome8(h) == "historical_diagnostic"
    assert m.outcome8(dict(row_, discard="x")) == "void"
    cyc = tmp_path / "c.jsonl"
    cyc.write_text(json.dumps({"loop": "agent_ctl", "t": 1.0, "period_ms": 50.0}) + "\n")
    assert m.main(["--shadow", str(tmp_path), "--cycle-on", str(cyc),
                   "--out", str(tmp_path / "o")]) == 0
    assert (tmp_path / "o" / "timing_on.jsonl").read_text() == ""


def test_G_标定按机型_没有或别的机型都不算(tmp_path, monkeypatch):
    from nexwar_contract.backend_manifest import SCHEMA
    md = tmp_path / "m"
    md.mkdir()
    ev = [{"id": "cal-1", "robot_model": "d1max", "robot_serial": "SN-TEST-ONLY",
           "sensor": "lidar_top", "record_sha256": "0" * 64}]
    (md / "map_manifest.json").write_text(json.dumps({
        "schema": SCHEMA, "map_id": "hall", "version": "1", "sensor_kind": "3d",
        "backend": "nav3d", "digest_alg": "tree_sha256/v1", "digest": "a" * 64,
        "calibration_ids": ["cal-1"], "calibration_evidence": ev}))
    f = SH.map_calibration
    assert f(str(md), ("hall", "1"), {SH.ENV_ROBOT_MODEL: "d1max"}) == "VALID"
    assert f(str(md), ("hall", "1"), {SH.ENV_ROBOT_MODEL: "d1ultra"}).startswith("INVALID")
    assert f(str(md), ("hall", "1"), {}).startswith("UNKNOWN")
    assert f(str(tmp_path / "none"), None, {SH.ENV_ROBOT_MODEL: "d1max"}).startswith("UNKNOWN")


# ================================================================== 真实运行时接线(A7 / B1)
class 记录者:
    name, hard_timeout_s, queue_max = "rec", 5.0, 8

    def __init__(self):
        self.seen = []

    async def evaluate(self, q):
        self.seen.append(q)
        return SH.ShadowResult(provider="rec", proxy=True, decision="no_result")


@pytest.fixture
def _源端里程(monkeypatch):
    """仿真里程带**源端**时间(D1 Max 现在没有 → 现场是 UNKNOWN,见报告)。"""
    from nexwar_adapter_sim.robot import SimRobot
    orig = SimRobot.odometry

    async def odo(self):
        return dataclasses.replace(await orig(self), stamp_kind="source")
    monkeypatch.setattr(SimRobot, "odometry", odo)


async def test_接线_可信_短暂丢失_局部_核对_恢复_许可不因锚点延长(tmp_path, monkeypatch,
                                                            _源端里程):
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", None)   # 走运行时核对那一路
    t = await 台子().起(tmp_path)
    try:
        p = 记录者()
        sh = t.rt.shadow3d = SH.Shadow3D(p, tmp_path / "sh")
        sh.probe = t.rt._sh_probe
        sh.session_probe = lambda: t.rt.arbiter.session
        t.rt._sh_map_identity = lambda a: ("m", "1", "tree_sha256/v1", "D1")
        await t.连()
        x, y, yaw = t.loc.truth()
        await t.rt._on_cmd(RT_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r1", t))
        await t.拍(40)
        a = t.rt.parts.nav.anchor
        assert a.session is not None and t.rt._sh_trusted is not None, "核过 → 有可信锚点"
        assert a.odom_health()["status"] == "VALID"
        ver = [q for q in p.seen if q.stage == "verify" and q.purpose != "consistency"]
        assert ver and all(q.level == "global" and q.window is None
                           and q.purpose == "disambiguation" for q in ver)   # B1:不自开窗口
        cons = [q for q in p.seen if q.purpose == "consistency"]
        assert cons and all(q.level == "consistency" and q.window is None for q in cons)
        n0 = len(p.seen)
        # ---- 短暂丢失
        await t.loc.lose("短暂失锁")
        await t.拍(3)
        assert a.void_kind == "lost"
        assert t.rt._sh_trusted is not None                           # 锚点留着(只给恢复)
        assert t.rt._sh_anchor["current"] is False and t.rt._sh_anchor["kept"] is True
        assert t.rt.arbiter.permit is None                            # 许可没有因锚点延长
        assert t.rt.arbiter.session is None or t.rt.arbiter.session != a.session or \
            t.rt.permits.new_task_why(True)
        # ---- 恢复:定位器回来 → 候选 → 局部(锚点 + 里程预测)→ 核对 → 提交
        await t.loc.recover()
        await t.拍(60)
        after = p.seen[n0:]
        lv = [(q.stage, q.level) for q in after]
        assert any(q.level == "local" and q.window is not None for q in after), lv
        assert a.session is not None and t.rt.arbiter.session == a.session   # 恢复了
        assert all(q.level != "local" for q in after if q.stage == "verify"), lv
    finally:
        await t.收()


def RT_cmd(kind, args, cid, t):
    from test_runtime_maps import _cmd
    return _cmd(kind, args, cid, t.c)
