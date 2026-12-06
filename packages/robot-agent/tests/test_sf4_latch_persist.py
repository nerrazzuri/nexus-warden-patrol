"""SF4 开发阶段 4:锁存落盘、故障来源新鲜度、机型故障契约、确认世代号。

| 指令条件 | 测试 |
|---|---|
| 重启期间故障消失 → 不能靠重启绕过确认 | ``端到端_故障在重启期间消了_重启后仍锁着_不许动`` |
| 持久状态不存在 / 损坏 → fail closed | ``锁存_文件不存在_按锁着``、``锁存_文件坏了_按锁着`` |
| 磁盘写入失败 | ``锁存_锁的时候写不进_内存照样锁着``、``锁存_解锁写不进_不解`` |
| 确认竞态 | ``锁存_世代号对不上_拒``、``端到端_确认那一刻来了新故障_旧世代确认被拒`` |
| 每拍轮询成功 ≠ 厂商数据新鲜 | ``设备桥_来源不新鲜_读成功也算不明``、``D1Max_来源新鲜度`` |
| D1 Max 返回 unsupported → 拒;其他机型单独契约 | ``test_sf4_persistent_fault`` 两条、
  ``设备桥_能力没声明故障契约_算不明`` |
| 人工确认不能恢复旧任务 | ``test_sf4_persistent_fault.py`` 端到端 |
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest
from test_hal_bridges import _步
from test_relocalize import _ack, _goto
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子
from test_runtime_maps import _cmd
from test_sf4_persistent_fault import 桥  # noqa: F401 - 夹具

from nexwar_agent import fault_latch
from nexwar_agent.bridges import hal_device
from nexwar_agent.fault_latch import FILE_NAME, FaultLatch


def _钟():
    return lambda: 1_000


# ------------------------------------------------------------ 守卫:生产默认值


def test_守卫_源码里文件不存在的策略是锁着():
    """测试夹具把 MISSING_POLICY 改成 clean;生产源码必须是 latch(fail closed)。"""
    src = Path(fault_latch.__file__).read_text(encoding="utf-8")
    vals = [n.value.value for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "MISSING_POLICY"
                                                 for t in n.targets)]
    assert vals == ["latch"]


# ------------------------------------------------------------ 锁存文件


@pytest.fixture
def 生产策略(monkeypatch):
    monkeypatch.setattr(fault_latch, "MISSING_POLICY", "latch")


def test_锁存_文件不存在_按锁着_并落盘(tmp_path, 生产策略):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched and "不存在" in fl.latched and fl.gen >= fault_latch.BAD_LOAD_GEN_BASE
    d = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))
    assert d["latched"] == fl.latched and d["gen"] == fl.gen
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == fl.latched and again.gen == fl.gen, "重启读回同一个锁存"


@pytest.mark.parametrize("内容", [
    "", "{", "[]", '{"version": 3, "latched": null, "gen": 0}',
    '{"version": 2, "latched": null, "gen": 0}',
    '{"version": 2, "latched": null, "gen": 0, "instance": "a", "state": "paused"}',
    '{"version": 2, "latched": null, "gen": 0, "instance": "", "state": "clean_stop"}',
    '{"version": 1, "latched": "", "gen": 0}', '{"version": 1, "latched": null, "gen": -1}',
    '{"version": 1, "latched": null, "gen": true}', '{"version": 1, "latched": 5, "gen": 0}',
    '{"version": 1, "latched": null, "gen": 0, "last_ack": "x"}',
])
def test_锁存_文件坏了_按锁着(tmp_path, 内容):
    (tmp_path / FILE_NAME).write_text(内容, encoding="utf-8")
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched and "损坏" in fl.latched


def _干净退出(gen=3, inst="p0"):
    return json.dumps({"version": 2, "latched": None, "gen": gen, "instance": inst,
                       "state": "clean_stop"})


def test_锁存_上次正常退出且没锁_没锁(tmp_path):
    (tmp_path / FILE_NAME).write_text(_干净退出(), encoding="utf-8")
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched is None and fl.gen == 3 and fl.armed
    d = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))
    assert d["state"] == "running" and d["instance"] == fl.instance != "p0", "起来先落 running"


def test_D51_旧格式文件_没有退出记录_锁着(tmp_path):
    (tmp_path / FILE_NAME).write_text('{"version": 1, "latched": null, "gen": 3}',
                                      encoding="utf-8")
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched == fault_latch.OLD_FORMAT_WHY and fl.gen == 4


def test_锁存_锁上_内容变了才加世代_落盘(tmp_path):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    fl.latch("7: 左前腿过流")
    fl.latch("7: 左前腿过流")
    assert fl.gen == 1
    fl.latch("12: 机身跌倒")
    assert fl.gen == 2
    assert json.loads((tmp_path / FILE_NAME).read_text())["latched"] == "12: 机身跌倒"


def test_锁存_世代号对不上_拒_对上了解锁_记谁确认的(tmp_path):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    fl.latch("7: 左前腿过流")
    assert fl.ack(0, by="a").startswith("stale_gen") and fl.latched
    assert fl.ack(1, by="admin") == "" and fl.latched is None
    d = json.loads((tmp_path / FILE_NAME).read_text())
    assert d["latched"] is None and d["last_ack"]["by"] == "admin" and d["last_ack"]["gen"] == 1
    assert fl.ack(99, by="a") == "", "没锁也收(幂等)"


def _写不进(monkeypatch):
    real = os.replace

    def 坏(a, b):
        if str(b).endswith(FILE_NAME):
            raise OSError(28, "No space left on device")
        return real(a, b)
    monkeypatch.setattr(fault_latch.os, "replace", 坏)


def test_锁存_锁的时候写不进_内存照样锁着(tmp_path, monkeypatch):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    _写不进(monkeypatch)
    fl.latch("7: 左前腿过流")
    assert fl.latched == "7: 左前腿过流" and "No space" in fl.store_error


def test_锁存_解锁写不进_不解(tmp_path, monkeypatch):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    fl.latch("7: 左前腿过流")
    _写不进(monkeypatch)
    why = fl.ack(1, by="admin")
    assert why.startswith("store_failed") and fl.latched == "7: 左前腿过流" and fl.last_ack is None
    assert json.loads((tmp_path / FILE_NAME).read_text())["latched"] == "7: 左前腿过流"


def test_锁存_文件不存在又写不进_内存锁着(tmp_path, 生产策略, monkeypatch):
    _写不进(monkeypatch)
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched and fl.store_error


# ------------------------------------------------------------ 设备桥:新鲜度、契约


async def test_设备桥_来源不新鲜_读成功也算不明_新致命照样发(桥, monkeypatch):  # noqa: F811
    c, r, nav, dev = 桥
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state() == ("", "")
    monkeypatch.setattr(r, "fault_source_stale", lambda: "状态帧 5.0 s 没更新")
    await _步(c, r, nav, hal_device.FAULT_STALE_MS // 100 + 2, dev=dev)
    kind, why = dev.fault_state()
    assert kind == "unknown" and "来源不新鲜" in why and "状态帧" in why, why
    r.inject_fault("7", True, "左前腿过流")
    await _步(c, r, nav, 1, dev=dev)
    assert dev.fault_state()[0] == "fatal", "来源不新鲜时读到的致命照样算(宁可多停)"


async def test_设备桥_声明fresh却没有新鲜度方法_算不明(桥, monkeypatch):  # noqa: F811
    c, r, nav, dev = 桥
    monkeypatch.delattr(type(r), "fault_source_stale")
    await _步(c, r, nav, hal_device.FAULT_STALE_MS // 100 + 2, dev=dev)
    kind, why = dev.fault_state()
    assert kind == "unknown" and "fault_source_stale" in why


async def test_设备桥_能力没声明故障契约_算不明(桥, monkeypatch):  # noqa: F811
    import dataclasses
    c, r, nav, dev = 桥
    caps = dataclasses.replace(r.hal_capabilities(), faults="")
    monkeypatch.setattr(r, "hal_capabilities", lambda: caps)
    await _步(c, r, nav, 3, dev=dev)
    kind, why = dev.fault_state()
    assert kind == "unknown" and "没声明" in why


def test_契约_faults只能取四种_上线下线来回不变():
    from nexwar_adapter_sim.robot import SimRobot
    from nexwar_contract.hal import ContractError, HalCapabilities
    caps = SimRobot(now_ms=_钟()).hal_capabilities()
    assert caps.faults == "snapshot", "D51:仿真的故障列表是本进程里的当前完整列表"
    assert HalCapabilities.from_wire(caps.to_wire()) == caps
    import dataclasses
    with pytest.raises(ContractError):
        dataclasses.replace(caps, faults="maybe")
    old = caps.to_wire()
    old.pop("faults")
    assert HalCapabilities.from_wire(old).faults == "", "老适配器不报 = 没声明"


# ------------------------------------------------------------ D1 Max 适配器的新鲜度


class _旁路:
    def __init__(self):
        from types import SimpleNamespace
        self.connected, self.last_state_at = True, 100.0
        self.last_state = SimpleNamespace(head="", battery=50.0)

    def current_faults(self, fresh_s):
        return []


def test_D1Max_来源新鲜度():
    from nexwar_adapter_d1max.hal import STATE_STALE_S, D1MaxHal
    b = _旁路()
    hal = D1MaxHal(backend=b)                                   # type: ignore[arg-type]
    t = {"now": 100.5}
    hal._monotonic = lambda: t["now"]
    assert hal.fault_source_stale() == ""
    assert hal.hal_capabilities().faults == "fresh"
    t["now"] = 100.0 + STATE_STALE_S + 0.1
    assert "没更新" in hal.fault_source_stale()
    b.last_state = None
    assert "没收到过" in hal.fault_source_stale()
    b.connected = False
    assert "没连着" in hal.fault_source_stale()


# ------------------------------------------------------------ 端到端


@pytest.fixture
async def 台(tmp_path):
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


async def test_端到端_故障在重启期间消了_重启后仍锁着_不许动(台, tmp_path):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    assert t.rt.fault_latch.latched
    await t.rt.close()
    t.dog.clear_faults()                                  # 重启期间故障消了
    t.rt = t.新代理()
    await t.rt.start()
    await t.拍(10)
    assert t.rt.fault_latch.latched and "左前腿过流" in t.rt.fault_latch.latched
    await t.rt._on_cmd(_goto(3.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05, "重启不能绕过人工确认"
    assert "等人工确认" in t.rt.permits.why


async def test_端到端_确认那一刻来了新故障_旧世代确认被拒(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(3)
    seen = t.rt.fault_latch.gen                           # 操作员在界面上看到的世代
    t.dog.inject_fault("12", True, "机身跌倒")             # 他点确认之前又来了一条
    await t.拍(2)
    t.dog.clear_faults()
    await t.拍(3)
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": seen, "by": "admin",
                                        "instance": t.rt.fault_latch.instance}, "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith("stale_gen"), a
    assert t.rt.fault_latch.latched and "机身跌倒" in t.rt.fault_latch.latched


async def test_端到端_确认不带世代号_拒(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True}, "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and "gen" in a["reason"]


async def test_端到端_能力里报锁存世代_存储错误_故障来源(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    fa = t.rt._extra_tasks()["fault_ack"]
    assert fa["latched"] and fa["gen"] == t.rt.fault_latch.gen and fa["source"] == "snapshot"
    assert fa["store_error"] == "" and fa["instance"] == t.rt.fault_latch.instance


# ------------------------------------------------------------ DEV-42 反例审查补的

def test_DEV42_文件丢了重锁_世代不从1数_丢之前发出的小世代确认撞不上(tmp_path, 生产策略):
    f = tmp_path / FILE_NAME
    fl = FaultLatch(f, now_ms=_钟())
    fl.ack(fl.gen, by="装机")
    fl.latch("左前腿过流")
    old = fl.gen                                          # 操作员看到的是这一次(小号)
    f.unlink()                                            # 文件丢了 / 首次装机 / 被删
    fl2 = FaultLatch(f, now_ms=_钟())
    assert fl2.latched and fl2.gen >= fault_latch.BAD_LOAD_GEN_BASE
    assert fl2.ack(old, by="admin").startswith("stale_gen") and fl2.latched
    assert fl2.ack(1, by="admin").startswith("stale_gen")
    f.write_text("{坏了")
    fl3 = FaultLatch(f, now_ms=_钟())
    assert fl3.gen >= fault_latch.BAD_LOAD_GEN_BASE and fl3.latched


def test_DEV42_同一条故障又发生一次_也加世代(tmp_path):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    fl.latch("左前腿过流")
    g = fl.gen
    fl.latch("左前腿过流")                                   # 还是那一次(一直在):不加
    assert fl.gen == g
    fl.latch("左前腿过流", new_occurrence=True)               # 消了又来
    assert fl.gen == g + 1
    assert json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))["gen"] == g + 1


async def test_DEV42_端到端_同一条故障消了又来_操作员按上一次的世代确认_拒(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(3)
    seen = t.rt.fault_latch.gen                           # 操作员看到的
    t.dog.inject_fault("7", True, "左前腿过流")            # 同一条,又发生了一次
    await t.拍(2)
    t.dog.clear_faults()
    await t.拍(3)
    assert t.rt.fault_latch.gen > seen
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": seen, "by": "admin",
                                        "instance": t.rt.fault_latch.instance}, "a9", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith("stale_gen"), a
    assert t.rt.fault_latch.latched
