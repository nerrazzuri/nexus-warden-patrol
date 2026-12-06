"""SF4 持续故障联锁(导航研究 12-05 第 3 阶段评审:「故障发生事件」之外还要管「故障持续状态」)。

``test_sf4_fatal_fault.py`` 管的是**新出现**的致命故障:发 ``FaultEvent``、这一趟中止。这里钉住评审
要求的其余几条:

| 条件 | 要求 |
|---|---|
| 致命故障一直在 | 不签运动许可、不接新运动任务 |
| 开机时故障就在 | 不许动 |
| 故障状态读不到 / 过期 | 不签运动许可(暂时不签:原地等)、不接新任务 |
| 故障消了 | 要人确认(``fault_ack``)、重新核对条件后才签;旧任务不自己接着走 |
| 重新连上 | 故障状态重新核(读到之前算不明) |

哪条算致命仍由 HAL 决定(d1max:``level ≥ 2``,假设,待厂家确认)。HAL 抛 ``HalUnsupported``:
开发阶段 4 起只有能力里**声明** ``faults="none"`` 的机型按「没有故障接口」处理,没声明的算不明
(新增的契约、落盘锁存、世代号见 ``test_sf4_latch_persist.py``)。
"""
from __future__ import annotations

import pytest
from test_hal_bridges import _步, 钟
from test_motion_permit import M, _台, _走
from test_relocalize import _ack, _goto, _事件
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子
from test_runtime_maps import _cmd

from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent.bridges import hal_device
from nexwar_agent.bridges.hal_device import HalDeviceBackend
from nexwar_agent.bridges.hal_nav import HalNavBackend
from nexwar_agent.engine import preflight
from nexwar_contract.hal import HalUnsupported

# ------------------------------------------------------------ 设备桥:故障状态


@pytest.fixture
async def 桥():
    c = 钟()
    r = SimRobot(now_ms=c, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2)
    nav = HalNavBackend(r, now_ms=c, map_id="m", init_delay_s=0.3, terminal_hold_s=0.5)
    dev = HalDeviceBackend(r, now_ms=c)
    await dev.connect()
    await dev.acquire_control()
    await nav.connect()
    return c, r, nav, dev


async def test_设备桥_一次故障都还没读到_状态不明(桥):
    c, r, nav, dev = 桥
    kind, why = dev.fault_state()
    assert kind == "unknown" and "还没读到" in why


async def test_设备桥_读到没有故障_状态无(桥):
    c, r, nav, dev = 桥
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")


async def test_设备桥_致命故障一直在_状态一直是致命_消了才回无(桥):
    c, r, nav, dev = 桥
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 1, dev=dev)
    for _ in range(3):
        kind, why = dev.fault_state()
        assert kind == "fatal" and "左前腿过流" in why and "7" in why
        await _步(c, r, nav, 1, dev=dev)
    r.clear_faults()
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")


async def test_设备桥_非致命故障_状态无(桥):
    c, r, nav, dev = 桥
    r.inject_fault("payload_cam", False, "相机掉线")
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")


async def test_设备桥_读故障出错_短时保持上次结果_过期算不明(桥, monkeypatch):
    c, r, nav, dev = 桥
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")

    async def 坏():
        raise RuntimeError("旁路断了")
    monkeypatch.setattr(r, "faults", 坏)
    await _步(c, r, nav, 1, dev=dev)                  # 0.1 s:还在有效期里
    assert dev.fault_state() == ("", "")
    steps = int(hal_device.FAULT_STALE_MS / 100) + 1
    await _步(c, r, nav, steps, dev=dev)
    kind, why = dev.fault_state()
    assert kind == "unknown" and "旁路断了" in why


async def test_设备桥_上次是致命_读出错时仍按致命(桥, monkeypatch):
    c, r, nav, dev = 桥
    r.inject_fault("7", True, "机身跌倒")
    await _步(c, r, nav, 1, dev=dev)

    async def 坏():
        raise RuntimeError("旁路断了")
    monkeypatch.setattr(r, "faults", 坏)
    await _步(c, r, nav, int(hal_device.FAULT_STALE_MS / 100) + 2, dev=dev)
    kind, why = dev.fault_state()
    assert kind == "fatal" and "机身跌倒" in why, "最后知道的是致命,读不到不能当成好了"


async def test_设备桥_重新连上_故障状态重新核_读到前算不明_致命不清(桥):
    c, r, nav, dev = 桥
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")
    await dev.connect()
    assert dev.fault_state()[0] == "unknown", "重连后没读到之前不能沿用上一条链路的「没故障」"
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 1, dev=dev)
    await dev.connect()
    assert dev.fault_state()[0] == "fatal", "上一条链路上看到的致命故障,重连不清掉"


async def test_设备桥_HAL说不支持故障接口_能力没声明none_算不明(桥, monkeypatch):
    """阶段 4:D1 Max 这类有故障接口的机型(声明 fresh)返回 unsupported → 拒绝自主运动。"""
    c, r, nav, dev = 桥

    async def 不支持():
        raise HalUnsupported("没有")
    monkeypatch.setattr(r, "faults", 不支持)
    await _步(c, r, nav, 3 + hal_device.FAULT_STALE_MS // 100, dev=dev)
    kind, why = dev.fault_state()
    assert kind == "unknown" and "不支持故障接口" in why, why


async def test_设备桥_能力声明none的机型_不支持故障接口按没有故障(桥, monkeypatch):
    """阶段 4:没有故障接口要由机型**单独声明**(能力契约),不全局默认放行。"""
    import dataclasses
    c, r, nav, dev = 桥
    caps = dataclasses.replace(r.hal_capabilities(), faults="none")
    monkeypatch.setattr(r, "hal_capabilities", lambda: caps)

    async def 不支持():
        raise HalUnsupported("没有")
    monkeypatch.setattr(r, "faults", 不支持)
    await _步(c, r, nav, 3, dev=dev)
    assert dev.fault_state() == ("", "")
    assert dev.fault_contract() == "none"


# ------------------------------------------------------------ 运动许可联锁


def test_许可_致命故障在_不签_撤回_不接新任务_不算暂时():
    c, a, arb, iss = _台()
    state = {"v": ("", "")}
    iss.fault_state = lambda: state["v"]
    iss.tick(True)
    assert arb.check(_走(), M) == ("", "")
    state["v"] = ("fatal", "7: 左前腿过流")
    why = iss.tick(True)
    assert "致命故障" in why and "左前腿过流" in why and arb.permit is None
    assert arb.check(_走(), M)[0] == "no_permit"
    assert iss.hold_why() == "", "致命故障不是「原地等一下」:是硬原因"
    assert "致命故障" in iss.new_task_why(True)


def test_许可_故障状态不明_暂时不签_不接新任务():
    c, a, arb, iss = _台()
    iss.fault_state = lambda: ("unknown", "1.2 s 没读到 HAL 故障状态")
    why = iss.tick(True)
    assert "故障状态不明" in why and arb.permit is None
    assert "故障状态不明" in iss.hold_why()
    assert "故障状态不明" in iss.new_task_why(True)


def test_许可_故障消了_重新核对后再签():
    c, a, arb, iss = _台()
    state = {"v": ("fatal", "7: 左前腿过流")}
    iss.fault_state = lambda: state["v"]
    assert iss.tick(True) and arb.permit is None
    state["v"] = ("", "")
    assert iss.tick(True) == "" and arb.permit is not None


# ------------------------------------------------------------ 起飞前检查


class _设备:
    def __init__(self, state):
        self.state = state

    async def has_control(self):
        return True

    async def emergency(self):
        return False

    def fault_state(self):
        return self.state


@pytest.mark.parametrize("state,ok,word", [
    (("", ""), True, ""),
    (("fatal", "7: 左前腿过流"), False, "致命故障"),
    (("unknown", "还没读到 HAL 故障状态"), False, "故障状态不明"),
])
async def test_起飞前检查_设备就绪项_查当前故障状态(state, ok, word):
    r = await preflight._check_device_ready(_设备(state))
    assert r.ok is ok and word in r.detail


async def test_起飞前检查_状态不明时先主动读一次_健康放行_致命不放行(桥):
    c, r, nav, dev = 桥
    assert dev.fault_state()[0] == "unknown"            # 刚连上,一拍都没走
    ok = await preflight._check_device_ready(dev)
    assert ok.ok, ok.detail
    await dev.connect()                                 # 重连:又不明了
    r.inject_fault("7", True, "左前腿过流")
    bad = await preflight._check_device_ready(dev)
    assert not bad.ok and "致命故障" in bad.detail


async def test_起飞前检查_状态不明且读不到_不放行(桥, monkeypatch):
    c, r, nav, dev = 桥

    async def 坏():
        raise RuntimeError("旁路断了")
    monkeypatch.setattr(r, "faults", 坏)
    bad = await preflight._check_device_ready(dev)
    assert not bad.ok and "故障状态不明" in bad.detail and "旁路断了" in bad.detail


# ------------------------------------------------------------ 端到端(真运行时 + 仿真狗)


@pytest.fixture
async def 台(tmp_path):
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


async def test_端到端_致命故障一直挂着_再派新任务_不出发_原因带致命(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(5)
    await t.rt._on_cmd(_goto(5.0, 0.0, "g2", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05, "故障还在,不该出发"
    assert t.rt.arbiter.permit is None and "致命故障" in t.rt.permits.why
    ended = _事件(t.ears, "task_failed") + _事件(t.ears, "task_aborted")
    assert ended and "致命故障" in ended[-1]["reason"], t.ears.by.get("event")


async def test_端到端_开机时故障就在_不许动(台):
    t = 台
    t.dog.inject_fault("12", True, "机身跌倒")      # 连上之前就在(重启后故障仍存在)
    await t.连()
    await t.拍(3)
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05
    assert "致命故障" in t.rt.permits.why


async def test_端到端_走着读不到故障状态_过期后撤许可_狗停_不接新任务(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.moving and t.dog.x > 0.2

    async def 坏():
        raise RuntimeError("旁路断了")
    t.dog.faults = 坏
    await t.拍(int(hal_device.FAULT_STALE_MS / 100) + 10)
    assert t.rt.arbiter.permit is None and "故障状态不明" in t.rt.permits.why
    x = t.dog.x
    await t.拍(10)
    assert abs(t.dog.x - x) < 0.02, "许可撤了,自主运动停住"
    assert t.dog._vx == 0.0 and t.dog._wz == 0.0


async def test_端到端_故障消了_没人确认不签许可_确认后新任务能走_旧任务不自己接着走(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(10)
    x_stop = t.dog.x
    # 故障还在时确认:不收
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                         "instance": t.rt.fault_latch.instance},
                            "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith("fault_present"), a
    t.dog.clear_faults()
    await t.拍(30)
    assert abs(t.dog.x - x_stop) < 0.05, "旧任务已中止,不自己接着走"
    assert not _事件(t.ears, "task_done")
    assert "等人工确认" in t.rt.permits.why and t.rt.arbiter.permit is None, "消了也要人确认"
    await t.rt._on_cmd(_goto(5.0, 0.0, "g2", t.c))
    await t.拍(15)
    assert abs(t.dog.x - x_stop) < 0.05, "没确认,新任务也不出发"
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": 1}, "a2", t.c))
    await t.拍(1)
    assert "confirm 只能是 true" in _ack(t.ears)["reason"]
    g = t.rt.fault_latch.gen
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": g, "by": "admin",
                                        "instance": t.rt.fault_latch.instance}, "a3", t.c))
    await t.拍(2)
    a = _ack(t.ears)
    assert a["result"] == "accepted" and a["data"] == {"cleared": True, "gen": g}, a
    assert abs(t.dog.x - x_stop) < 0.05, "确认只解锁存,不恢复旧任务"
    await t.rt._on_cmd(_goto(5.0, 0.0, "g3", t.c))
    await t.拍(20)
    assert t.dog.x > x_stop + 0.2, "确认之后,新任务过了重新核对就能走"
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": g,
                                        "instance": t.rt.fault_latch.instance}, "a4", t.c))
    await t.拍(1)
    assert _ack(t.ears)["data"] == {"cleared": False, "gen": g}, "没锁存也收,重复点不报错"


async def test_端到端_故障状态读不到时_不能确认(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(2)                                     # 读到一次干净的:锁存着、但故障已消

    async def 坏():
        raise RuntimeError("旁路断了")
    t.dog.faults = 坏
    await t.拍(int(hal_device.FAULT_STALE_MS / 100) + 5)
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                         "instance": t.rt.fault_latch.instance},
                            "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith("fault_unknown"), a
