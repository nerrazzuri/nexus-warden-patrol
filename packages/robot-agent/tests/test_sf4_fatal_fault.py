"""SF4(导航研究 12-05):厂家 SDK 报致命故障,引擎要中止、狗要停。

规则表早就写了 ``FaultEvent(fatal)`` → ABORT(``engine/safety.py``),但生产代理的设备桥
``HalDeviceBackend`` 从来不发 ``FaultEvent``:HAL 的故障只走 ``robot_fault`` 事件报给站点
(W00c5a「狗只报事实」),引擎收不到。研究端到端复现:巡逻途中注入「左前腿过流」或「机身跌倒」
(致命),狗又走了 5 秒多、走完了路线,任务记 done。

修:设备桥每拍读一次 HAL 故障,**新出现**致命故障时发一条 ``FaultEvent(fatal=True)``,交给引擎
已有的规则。哪条算致命仍由 HAL 决定(d1max:level ≥ 2,假设,待厂家确认),这里不改。
``robot_fault`` 报站点那一路不动。
"""
from __future__ import annotations

import pytest
from test_hal_bridges import _步, 钟
from test_relocalize import _goto, _事件
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子

from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent.bridges.hal_device import HalDeviceBackend
from nexwar_agent.bridges.hal_nav import HalNavBackend
from nexwar_contract.hal import HalUnsupported
from nexwar_patrol.backends.base import FaultEvent


def _收(q):
    got = []
    while not q.empty():
        got.append(q.get_nowait())
    return [e for e in got if isinstance(e, FaultEvent)]


# ------------------------------------------------------------ 设备桥


@pytest.fixture
async def 桥():
    """同 ``test_hal_bridges.台子``。"""
    c = 钟()
    r = SimRobot(now_ms=c, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2)
    nav = HalNavBackend(r, now_ms=c, map_id="m", init_delay_s=0.3, terminal_hold_s=0.5)
    dev = HalDeviceBackend(r, now_ms=c)
    await dev.connect()
    await dev.acquire_control()
    await nav.connect()
    return c, r, nav, dev


async def test_SF4_设备桥_HAL报致命故障_发FaultEvent_带故障描述(桥):
    c, r, nav, dev = 桥
    q = dev.subscribe()
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 1, dev=dev)
    got = _收(q)
    assert len(got) == 1 and got[0].fatal is True
    assert any("左前腿过流" in s for s in got[0].items) and any("7" in s for s in got[0].items)


async def test_SF4_设备桥_同一组致命故障一直在_只发一次(桥):
    """故障帧是状态,厂商一直重推;每拍一条会把引擎暂停期间的归档刷成流水账。"""
    c, r, nav, dev = 桥
    q = dev.subscribe()
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 10, dev=dev)
    assert len(_收(q)) == 1


async def test_SF4_设备桥_消了再来_再发(桥):
    c, r, nav, dev = 桥
    q = dev.subscribe()
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 2, dev=dev)
    r.clear_faults()
    await _步(c, r, nav, 2, dev=dev)
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 2, dev=dev)
    assert len(_收(q)) == 2


async def test_SF4_设备桥_非致命故障不发FaultEvent(桥):
    """非致命(含上装的 payload_*)照旧只报站点,不进引擎:不能因为一路灯不明就中止巡逻。"""
    c, r, nav, dev = 桥
    q = dev.subscribe()
    r.inject_fault("payload_strobe", False, "爆闪状态不明")
    await _步(c, r, nav, 3, dev=dev)
    assert _收(q) == []


async def test_SF4_设备桥_已有非致命_再来一条致命_发(桥):
    c, r, nav, dev = 桥
    q = dev.subscribe()
    r.inject_fault("payload_strobe", False, "爆闪状态不明")
    await _步(c, r, nav, 2, dev=dev)
    r.inject_fault("3", True, "机身跌倒")
    await _步(c, r, nav, 2, dev=dev)
    got = _收(q)
    assert len(got) == 1 and got[0].fatal and any("机身跌倒" in s for s in got[0].items)


async def test_SF4_设备桥_HAL没有故障接口_不发也不炸(桥, monkeypatch):
    c, r, nav, dev = 桥
    q = dev.subscribe()

    async def 不支持():
        raise HalUnsupported("没有")
    monkeypatch.setattr(r, "faults", 不支持)
    await _步(c, r, nav, 3, dev=dev)
    assert _收(q) == []


async def test_SF4_设备桥_读故障出错_这一拍不判_不炸(桥, monkeypatch):
    c, r, nav, dev = 桥

    async def 坏():
        raise RuntimeError("旁路断了")
    monkeypatch.setattr(r, "faults", 坏)
    await _步(c, r, nav, 3, dev=dev)                  # 不抛
    monkeypatch.undo()
    q = dev.subscribe()
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 1, dev=dev)
    assert len(_收(q)) == 1, "好了以后照常发"


# ------------------------------------------------------------ 端到端(真运行时 + 仿真狗)


@pytest.fixture
async def 台(tmp_path):
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


@pytest.mark.parametrize("text", ["左前腿过流", "机身跌倒"])
async def test_SF4_端到端_走着报致命故障_这一趟中止_狗停_消了也不自己接着走(台, text):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.moving and t.dog.x > 0.2
    t.dog.inject_fault("7", True, text)
    await t.拍(10)                                    # 1 s
    ended = _事件(t.ears, "task_failed") + _事件(t.ears, "task_aborted")
    assert ended and "致命" in ended[-1]["reason"], t.ears.by.get("event")
    x_stop = t.dog.x
    assert t.dog._vx == 0.0 and t.dog._wz == 0.0
    t.dog.clear_faults()
    await t.拍(30)
    assert abs(t.dog.x - x_stop) < 0.05, "这一趟已经中止,故障消了也不自己接着走"
    assert not _事件(t.ears, "task_done"), "不能记成走完"


@pytest.mark.xfail(strict=True, reason="SF4 余项(不在这个最小修复里):致命故障一直挂着时再派新任务,"
                   "故障集合没变不再发事件,起飞前检查也不查故障(preflight.py:90)→ 照样出发。"
                   "要不要起飞前拒绝、算不算致命,待用户与厂家确认")
async def test_SF4余项_致命故障一直挂着_再派新任务_应该不出发(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(5)
    await t.rt._on_cmd(_goto(5.0, 0.0, "g2", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05, "故障还在,不该出发"
