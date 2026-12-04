"""Phase 6 控制权管理(用户 12-04 P0):识别、丢了撤运动许可、每次变化报事件;不抢。

12-03 POC 15:13:38–15:17:40 厂家 App 端拿着控制权,两段手动运动我方只在旁路日志里留了「接管被拒」;
代理没记、站点没事件、许可也不看控制权。这里钉住三件事。
"""

from __future__ import annotations

import pytest
from test_motion_permit import M, _台, _走
from test_relocalize import _goto, _事件
from test_runtime_localizer import _候选不等时间, 台子  # noqa: F401 - 夹具(autouse)跟着用

from nexwar_agent import control_watch as cw
from nexwar_agent.control_watch import REGAIN_HOLD_S, ControlWatch


class 钟:
    def __init__(self):
        self.t = 50.0

    def __call__(self):
        return self.t


def _watch():
    c, got = 钟(), []
    return c, got, ControlWatch(c, emit=lambda k, d: got.append((k, d)))


# ---------------------------------------------------------------- 识别 + 记录


def test_第一次读到在我方_报一条_不保持():
    c, got, w = _watch()
    assert w.why().startswith("控制权未知"), "没读过 = 未知 = 按没有处理"
    assert w.update(True)
    assert got == [("control_changed", {"held": True, "prev": None, "reason": "",
                                        "held_for_s": 0.0, "lost_count": 0})]
    assert w.why() == "", "开机第一次拿到不算「拿回来」,不用保持"
    assert not w.update(True), "没变不报"
    assert len(got) == 1


def test_丢了_报原因和次数_拿回来先保持再放():
    c, got, w = _watch()
    w.update(True)
    c.t += 12.5
    assert w.update(False, "SDK OnControlLost")
    k, d = got[-1]
    assert k == cw.EVENT_KIND and d["held"] is False and d["prev"] is True
    assert d["reason"] == "SDK OnControlLost" and d["held_for_s"] == 12.5 and d["lost_count"] == 1
    assert "控制权不在我方" in w.why() and "OnControlLost" in w.why()
    c.t += 30
    assert w.update(True)
    assert got[-1][1]["prev"] is False and got[-1][1]["held_for_s"] == 30.0
    assert "刚拿回来" in w.why()
    c.t += REGAIN_HOLD_S - 0.1
    assert "刚拿回来" in w.why()
    c.t += 0.2
    assert w.why() == ""


def test_读不到算未知_按没有处理_也计一次丢失():
    c, got, w = _watch()
    w.update(True)
    assert w.update(None, "读控制权失败:TimeoutError")
    assert got[-1][1]["held"] is None and got[-1][1]["lost_count"] == 1
    assert w.why().startswith("控制权未知") and "TimeoutError" in w.why()


def test_事件报不出去_不许带走这一拍():
    def boom(k, d):
        raise RuntimeError("事件簿坏了")
    w = ControlWatch(钟(), emit=boom)
    assert w.update(False, "x")
    assert "x" in w.why()


# ---------------------------------------------------------------- 联锁:运动许可


def test_没有控制权_许可当拍撤回_自主命令零速_算暂时不签():
    c, a, arb, iss = _台()
    w = ControlWatch(c)
    w.update(True)
    iss.control_why = w.why
    iss.tick(True)
    assert arb.check(_走(), M) == ("", "")
    w.update(False, "厂家 App 拿走了")
    why = iss.tick(True)
    assert "控制权不在我方" in why and arb.permit is None
    assert arb.check(_走(), M)[0] == "no_permit"
    assert "控制权" in iss.hold_why(), "导航原地零速等,不算这一段失败"
    assert "控制权" in iss.new_task_why(True), "不接新任务"


def test_控制权拿回来_保持够了才再签():
    c, a, arb, iss = _台()
    w = ControlWatch(c)
    w.update(True)
    iss.control_why = w.why
    w.update(False)
    iss.tick(True)
    w.update(True)
    assert "刚拿回来" in iss.tick(True) and arb.permit is None
    c.t += REGAIN_HOLD_S + 0.01
    assert iss.tick(True) == "" and arb.permit is not None


# ---------------------------------------------------------------- 端到端:真代理 + 仿真狗


@pytest.fixture
async def 台(tmp_path):
    t = await 台子().起(tmp_path)
    yield t
    await t.收()


async def test_端到端_走着被拿走控制权_报事件_撤许可_狗停_这一趟中止_拿回来不自己接着走(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.moving and t.dog.x > 0.2
    first = _事件(t.ears, "control_changed")
    assert first and first[0]["held"] is True
    t.dog.inject_control_lost()                       # 厂家 App / 遥控器接管
    await t.拍(5)
    lost = _事件(t.ears, "control_changed")[-1]
    assert lost["held"] is False and lost["prev"] is True and lost["lost_count"] == 1
    assert t.rt.arbiter.permit is None and "控制权" in t.rt.permits.why
    await t.拍(10)
    ended = _事件(t.ears, "task_failed") + _事件(t.ears, "task_aborted")
    assert ended and "控制权" in ended[-1]["reason"] and "重新派" in ended[-1]["reason"], \
        t.ears.by.get("event")
    x_stop = t.dog.x
    await t.rt.hal.acquire_control()                 # 对方放手、旁路原有机制拿回(这里不抢)
    await t.拍(int(REGAIN_HOLD_S * 10) + 30)
    back = _事件(t.ears, "control_changed")[-1]
    assert back["held"] is True and back["prev"] is False
    assert abs(t.dog.x - x_stop) < 0.05, "这一趟已经中止,拿回控制权不会自己接着走"


@pytest.mark.parametrize("boom", [RuntimeError("旁路断了"), TimeoutError()])
async def test_端到端_读控制权出错_按未知_不签许可(台, boom):
    t = 台
    await t.连()
    await t.拍(2)

    async def bad():
        raise boom
    t.rt.hal.control_status = bad
    await t.rt._watch_control()                       # 只换这一路读;设备桥那一路另有处理
    t.rt.permits.tick(True)
    w = t.rt.control_watch.snapshot()
    assert w["held"] is None and "读控制权失败" in w["reason"]
    assert t.rt.arbiter.permit is None and "控制权未知" in t.rt.permits.why
