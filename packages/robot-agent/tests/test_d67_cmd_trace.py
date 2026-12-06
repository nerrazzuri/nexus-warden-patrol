"""D67(开发第 6 阶段):逐条运动指令追踪 —— 离线最小链路。

| 要验证 | 测试 |
|---|---|
| 默认关;关着时 HAL 方法原样不动、运动结果一样(开关中性) | ``默认关_*``、``开关中性_*`` |
| 一条命令的因果链:任务 / 许可上下文 → 上游(控制器、守卫、限速)→ 仲裁 → SDK 回执 | ``链_*`` |
| 拒绝原因:迟到的旧会话、致命故障下遥控、故障不明压速 | ``链_*`` |
| 停车单独一条、SDK 回执不冒充物理执行、里程反馈按时间关联 | ``停车_*``、``反馈_*`` |
| 我方没发、里程在动 → 外来运动(来源未知) | ``外来运动_*`` |
| 盘写不进、队列满:计数,不挡控制 | ``盘坏_*``、``队列满_*`` |
"""
from __future__ import annotations

import json

import pytest
from test_relocalize import _goto
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子

from nexwar_agent import cmd_trace as CT
from nexwar_contract.hal import VelocityCommand


async def _起(tmp_path, monkeypatch, on=True, d=None):
    if on:
        monkeypatch.setenv(CT.ENV, "1")
        monkeypatch.setenv("NEXWAR_CMDTRACE_DIR", str(d or tmp_path / "trace"))
    else:
        monkeypatch.delenv(CT.ENV, raising=False)
    return await 运行台子().起(tmp_path / "agent")


async def _遥控(t, vx=0.5, wz=0.3):
    t.rt.arbiter.teleop_check = lambda lease: ""
    return await t.rt.hal.set_velocity(VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=vx,
                                                       vy=0.0, wz=wz, origin="teleop",
                                                       lease="secret-token"))


def _最后(t, kind="velocity"):
    return [r for r in t.rt._cmdtrace.ring if r["kind"] == kind][-1]


@pytest.fixture(autouse=True)
def _收尾():
    yield
    CT.activate(None)


# ------------------------------------------------------------ 默认关、中性


async def test_默认关_HAL方法原样不动(tmp_path, monkeypatch):
    t = await _起(tmp_path, monkeypatch, on=False)
    try:
        assert t.rt._cmdtrace is None
        assert t.rt.hal.stop.__func__ is type(t.dog).stop       # 停车没被包
        CT.note("controller", vx=1.0)                           # 关着时什么都不做
        assert CT.take_notes() == {}
    finally:
        await t.收()


async def test_开关中性_同一串命令_结果一样(tmp_path, monkeypatch):
    out = []
    for on in (False, True):
        t = await _起(tmp_path / str(on), monkeypatch, on=on)
        try:
            await t.连()
            await t.拍(3)
            rs = [await _遥控(t, 0.5, 0.3), await _遥控(t, 0.0, 0.0)]
            t.dog.inject_fault("7", True, "左前腿过流")
            await t.拍(3)
            rs.append(await _遥控(t, 0.5, 0.3))
            rs.append(await t.rt.hal.set_velocity(VelocityCommand(
                seq=9, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
                session=999)))
            out.append([(r.rejected, round(r.applied_vx, 4), round(r.applied_wz, 4),
                         r.reason.split(":")[0]) for r in rs])
        finally:
            await t.收()
            CT.activate(None)
    assert out[0] == out[1]


# ------------------------------------------------------------ 因果链


async def test_链_遥控放行_上下文_仲裁_SDK回执_不记租约(tmp_path, monkeypatch):
    t = await _起(tmp_path, monkeypatch)
    try:
        await t.连()
        await t.拍(3)
        r = await _遥控(t)
        assert not r.rejected
        c = _最后(t)
        assert c["origin"] == "teleop" and c["raw"] == [0.5, 0.0, 0.3]
        assert [s["stage"] for s in c["stages"]] == ["arbiter"]
        assert c["stages"][0]["action"] == "pass"
        assert c["sent"] == [0.5, 0.0, 0.3] and c["sdk"]["rejected"] is False
        assert c["go"] is True and c["physical"] is None       # SDK 回执 ≠ 物理执行
        assert set(c["ctx"]) >= {"task_id", "nav_goal", "loc_session", "permit", "stop_gen"}
        assert c["lease"] is True and "secret-token" not in json.dumps(c)
        assert c["latency_ms"] >= 0
    finally:
        await t.收()


async def test_链_迟到的旧会话_仲裁拒_原因在链上_没有发送(tmp_path, monkeypatch):
    t = await _起(tmp_path, monkeypatch)
    try:
        await t.连()
        await t.拍(3)
        r = await t.rt.hal.set_velocity(VelocityCommand(
            seq=5, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav", session=999))
        assert r.rejected
        c = _最后(t)
        assert c["session"] == 999 and c["stages"][-1]["stage"] == "arbiter"
        assert c["stages"][-1]["action"] == "reject" and c["stages"][-1]["why"]
        assert "sent" not in c and c["go"] is False
        assert _最后(t, "stop")["sdk"]["ok"] is True            # 拒了非零速度 → 叫停,也有一条
    finally:
        await t.收()


async def test_链_致命故障下遥控_拒_故障不明_压速(tmp_path, monkeypatch):
    t = await _起(tmp_path, monkeypatch)
    try:
        await t.连()
        t.dog.inject_fault("7", True, "左前腿过流")
        await t.拍(3)
        assert (await _遥控(t)).rejected
        c = _最后(t)
        assert c["stages"][-1] == {"stage": "teleop_fault", "action": "reject",
                                   "why": c["stages"][-1]["why"]}
        assert "左前腿过流" in c["stages"][-1]["why"]
        t.dog.clear_faults()
        await t.拍(3)                                        # 先让故障消了被看到

        async def 坏():
            raise RuntimeError("旁路断了")
        t.dog.faults = 坏
        from nexwar_agent.bridges import hal_device
        await t.拍(int(hal_device.FAULT_STALE_MS / 100) + 5)
        r = await _遥控(t, vx=0.8, wz=1.2)
        assert not r.rejected
        c = _最后(t)
        assert [s["action"] for s in c["stages"] if s["stage"] in ("teleop_fault", "speed_cap")] \
            == ["cap", "clamp"]
        assert c["raw"][0] == 0.8 and c["sent"][0] <= 0.3 + 1e-9
    finally:
        await t.收()


async def test_链_上游环节由生产方记_进出口时一并带上_取走后清空(tmp_path, monkeypatch):
    t = await _起(tmp_path, monkeypatch)
    try:
        await t.连()
        await t.拍(3)
        CT.note("controller", state="ok", goal="g1", src="ctl", vx=0.9, wz=0.1)
        CT.note("caps", cap=0.5, parts={"看得清": 0.5})
        CT.note("guard", stops=False, cause=None)
        await _遥控(t)
        c = _最后(t)
        assert c["upstream"]["controller"]["goal"] == "g1"
        assert c["upstream"]["caps"]["cap"] == 0.5 and "guard" in c["upstream"]
        await _遥控(t)
        assert _最后(t)["upstream"] == {}
    finally:
        await t.收()


async def test_链_goto_任务号和导航生产方都在链上(tmp_path, monkeypatch):
    t = await _起(tmp_path, monkeypatch)
    try:
        await t.连()
        await t.拍(3)
        await t.rt._on_cmd(_goto(2.0, 0.0, "g-cmd", t.c))
        await t.拍(10)
        vs = [r for r in t.rt._cmdtrace.ring if r["kind"] == "velocity"
              and r["ctx"].get("task_id")]
        assert vs, "goto 期间应有带任务号的速度命令"
        c = vs[-1]
        assert c["ctx"]["task_kind"] == "goto" and c["origin"] == "nav"
        assert c["upstream"]["producer"]["backend"]
        assert c["stages"] and c["stages"][0]["stage"] == "arbiter"
    finally:
        await t.收()


# ------------------------------------------------------------ 停车、反馈、外来运动


def test_停车_单独一条_失败也记():
    tr = CT.CmdTrace(None)
    tr.stop("hal.stop", {"stop_gen": 3}, ok=False, err="超时")
    r = tr.ring[-1]
    assert r["kind"] == "stop" and r["ctx"]["stop_gen"] == 3 and r["sdk"] == {"ok": False,
                                                                                  "err": "超时"}


def _命令(tr, vx, mono):
    cmd = VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=vx, vy=0.0, wz=0.0)
    r = tr.begin(cmd, {})
    from nexwar_contract.hal import VelocityResult
    tr.end(r, cmd, VelocityResult(applied_vx=vx, applied_wz=0.0, clamped=False, rejected=False))
    return r


def test_反馈_按时间关联到最近放行的命令_标明不是执行证明():
    m = [0.0]
    tr = CT.CmdTrace(None, mono=lambda: m[0])
    r = _命令(tr, 0.4, m)
    m[0] = 0.2
    tr.feedback(0.35, 0.0, 1)
    assert r["physical"]["n"] == 1 and r["physical"]["max_vx"] == 0.35
    assert "不是执行证明" in r["physical"]["basis"]
    m[0] = 2.0
    tr.feedback(0.0, 0.0, 2)
    assert r["physical"]["n"] == 1                               # 窗口外不再算它的


def test_外来运动_我方没发_里程在动_记开始和结束():
    m = [10.0]
    tr = CT.CmdTrace(None, mono=lambda: m[0])
    tr.feedback(0.5, 0.0, 1)
    tr.feedback(0.6, 0.0, 2)                                     # 同一段只记一次开始
    m[0] = 11.0
    tr.feedback(0.0, 0.0, 3)
    kinds = [(r["kind"], r.get("phase")) for r in tr.ring]
    assert kinds == [("foreign_motion", "start"), ("foreign_motion", "end")]
    assert "unknown" in tr.ring[0]["source"] and tr.stats["foreign"] == 1


def test_外来运动_我方刚发过非零速度_不算外来():
    m = [0.0]
    tr = CT.CmdTrace(None, mono=lambda: m[0])
    _命令(tr, 0.4, m)
    m[0] = 0.5
    tr.feedback(0.4, 0.0, 1)
    assert tr.stats["foreign"] == 0


# ------------------------------------------------------------ 盘坏、队列满


async def test_盘坏_目录写不进_计数_控制照常(tmp_path, monkeypatch):
    bad = tmp_path / "file-not-dir"
    bad.write_text("x")
    t = await _起(tmp_path, monkeypatch, d=bad / "trace")
    try:
        await t.连()
        await t.拍(3)
        for _ in range(3):
            r = await _遥控(t)
            assert not r.rejected
        t.rt._cmdtrace.close()
        assert t.rt._cmdtrace.stats["write_errors"] >= 1
        assert t.rt._cmdtrace.stats["written"] == 0
    finally:
        await t.收()


def test_队列满_丢_计数_不阻塞(tmp_path):
    tr = CT.CmdTrace(tmp_path, queue_max=1, start=False)
    for _ in range(5):
        tr.stop("x", {}, ok=True)
    assert tr.stats["dropped_full"] == 4 and len(tr.ring) == 5


def test_落盘_有界_滚动(tmp_path):
    tr = CT.CmdTrace(tmp_path, max_file_bytes=400, max_files=2, start=False)
    for _ in range(40):
        tr._write({"kind": "stop", "pad": "x" * 100})
    assert len(list(tmp_path.glob("trace-*.jsonl"))) <= 2
    assert tr.stats["written"] == 40
