"""D64(开发第 6 阶段):SF4 剩余安全与遥控边界 —— 离线反例。

| 反例 | 期望 | 测试 |
|---|---|---|
| R8b:整个进程写不进盘,下次读到更早的 ``clean_stop`` | 锁成「连续性待证」,站点证明才解 | ``R8b_*`` |
| 证明给错实例 / 错上一个 / 旧世代 / 写不进盘 | 不解 | ``证明_*`` |
| ``fresh`` 机型(D1 Max) | 不用连续性(每次启动本来就锁着要人确认) | ``fresh_*`` |
| 致命故障在时我方普通遥控 | 不发,当拍停车 | ``遥控_*`` |
| 故障状态不明时遥控 | 只许慢速(暂定上限) | ``遥控_*`` |
| 只是锁着没确认 / ``none`` 机型 | 遥控照常(救援手段) | ``遥控_*`` |
| 锁着时站点远程派普通自主任务 | 不动 | ``R8b_离线`` |

**不是硬件验证**;厂家故障等级 / 停机语义(B3 / B5)没有书面说明,
遥控限制按「致命 = 都不能走」保守处理。
"""
from __future__ import annotations

import json

import pytest
from test_relocalize import _ack, _goto
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子
from test_runtime_maps import _cmd

from nexwar_agent import fault_latch
from nexwar_agent import runtime as rt_mod
from nexwar_agent.bridges import hal_device
from nexwar_agent.fault_latch import CONTINUITY_WHY, FILE_NAME, FaultLatch
from nexwar_contract.hal import VelocityCommand


def _钟():
    return lambda: 1_000


def _写(tmp_path, **kw):
    d = {"version": 2, "latched": None, "gen": 7, "instance": "A", "state": "clean_stop"}
    d.update(kw)
    (tmp_path / FILE_NAME).write_text(json.dumps(d), encoding="utf-8")


def _待证(tmp_path):
    _写(tmp_path)
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched is None and fl.prev_instance == "A" and fl.prev_state == "clean_stop"
    fl.latch(CONTINUITY_WHY)
    return fl


# ------------------------------------------------------------ FaultLatch.prove_continuity


def test_证明_对的上一个_对的世代_解开且落盘(tmp_path):
    fl = _待证(tmp_path)
    assert fl.prove_continuity("A", fl.gen) == ""
    assert fl.latched is None
    d = json.loads((tmp_path / FILE_NAME).read_text())
    assert d["latched"] is None and d["last_ack"]["by"] == "site_continuity"


@pytest.mark.parametrize("prev,dgen,frag", [("B", 0, "prev_mismatch"), ("", 0, "prev_mismatch"),
                                            ("A", -1, "stale_gen")])
def test_证明_错上一个_旧世代_不解(tmp_path, prev, dgen, frag):
    fl = _待证(tmp_path)
    assert fl.prove_continuity(prev, fl.gen + dgen).startswith(frag)
    assert fl.latched == CONTINUITY_WHY


def test_证明_锁着的已经不是待证_不解(tmp_path):
    fl = _待证(tmp_path)
    fl.latch("7: 左前腿过流")                         # 期间又锁了真故障
    assert fl.prove_continuity("A", fl.gen).startswith("not_pending")
    assert fl.latched == "7: 左前腿过流"


def test_证明_解锁写不进盘_不解(tmp_path, monkeypatch):
    fl = _待证(tmp_path)

    def 坏(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(fault_latch.os, "replace", 坏)
    assert fl.prove_continuity("A", fl.gen).startswith("store_failed")
    assert fl.latched == CONTINUITY_WHY


def test_待证没证明就退了_下次起来要人确认_站点证明不了(tmp_path):
    fl = _待证(tmp_path)
    fl.close()
    fl2 = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl2.latched == fault_latch.PREV_UNPROVEN_WHY
    assert fl2.prove_continuity(fl.instance, fl2.gen).startswith("not_pending")


def test_待证时崩了_下次起来按异常重启(tmp_path):
    _待证(tmp_path)                                    # 不 close = 崩溃
    fl2 = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl2.latched == fault_latch.ABNORMAL_WHY


def test_证明_退出中_不解(tmp_path):
    fl = _待证(tmp_path)
    fl.close()
    assert fl.prove_continuity("A", fl.gen).startswith("closed")


# ------------------------------------------------------------ 运行时


@pytest.fixture
async def 台(tmp_path):
    _写(tmp_path)                                     # 上一个进程 A 正常退出、没锁
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


def _证明(t, *, inst=None, prev="A", gen=None, ok=True, why=""):
    fl = t.rt.fault_latch
    return _cmd("fault_continuity", {"instance": inst or fl.instance, "prev": prev,
                                     "gen": fl.gen if gen is None else gen, "ok": ok, "why": why},
                "c1", t.c)


async def test_R8b_snapshot机型_正常退出记录起来_锁成待证_不签许可(台):
    t = 台
    await t.连()
    await t.拍(3)
    fl = t.rt.fault_latch
    assert fl.latched == CONTINUITY_WHY
    fa = t.rt._extra_tasks()["fault_ack"]
    assert fa["continuity"] and fa["prev"] == "A" and fa["prev_state"] == "clean_stop"
    assert fa["category"] == "continuity_pending"
    assert "fault_continuity" in t.rt._extra_tasks()
    await t.rt._on_cmd(_goto(3.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05, "站点离线 / 没证明:一直锁着(fail closed)"


async def test_R8b_站点证明连续_解开_能走(台):
    t = 台
    await t.连()
    await t.拍(3)
    await t.rt._on_cmd(_证明(t))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "accepted", a
    assert t.rt.fault_latch.latched is None
    await t.rt._on_cmd(_goto(3.0, 0.0, "g2", t.c))
    await t.拍(30)
    assert t.dog.x > 0.3


@pytest.mark.parametrize("kw,frag", [({"inst": "别的实例"}, "stale_instance"),
                                     ({"prev": "B"}, "prev_mismatch"),
                                     ({"gen": 999}, "stale_gen")])
async def test_R8b_证明不是给这一次的_不解(台, kw, frag):
    t = 台
    await t.连()
    await t.拍(3)
    await t.rt._on_cmd(_证明(t, **kw))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith(frag), a
    assert t.rt.fault_latch.latched == CONTINUITY_WHY


async def test_R8b_站点说不连续_改锁成异常重启_要人确认(台):
    t = 台
    await t.连()
    await t.拍(3)
    await t.rt._on_cmd(_证明(t, ok=False, why="A 之后站点还见过 1 个进程(其中 B 锁着)"))
    await t.拍(1)
    fl = t.rt.fault_latch
    assert fl.latched.startswith(fault_latch.DISCONTINUITY_WHY) and "B 锁着" in fl.latched
    assert t.rt._latch_category() == "abnormal_restart"
    # 站点再发一次「连续」也解不了(不是待证了),只能人确认
    await t.rt._on_cmd(_cmd("fault_continuity", {"instance": fl.instance, "prev": "A",
                                                 "gen": fl.gen, "ok": True}, "c2", t.c))
    await t.拍(1)
    assert fl.latched.startswith(fault_latch.DISCONTINUITY_WHY)
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": fl.gen, "by": "admin",
                                        "instance": fl.instance}, "a1", t.c))
    await t.拍(2)
    assert fl.latched is None


async def test_R8b_人照常可以确认待证(台):
    t = 台
    await t.连()
    await t.拍(3)
    fl = t.rt.fault_latch
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": fl.gen, "by": "admin",
                                        "instance": fl.instance}, "a1", t.c))
    await t.拍(2)
    assert fl.latched is None


async def test_fresh机型_不用连续性_每次启动本来就锁(tmp_path):
    _写(tmp_path)
    t = await 运行台子().起(tmp_path)
    try:
        caps = t.dog.hal_capabilities()
        import dataclasses
        new = dataclasses.replace(caps, faults="fresh")
        t.dog.hal_capabilities = lambda: new
        await t.连()
        await t.拍(3)
        assert t.rt.fault_latch.latched == rt_mod.FAULT_START_WHY
        assert t.rt._extra_tasks()["fault_ack"]["continuity"] is False
    finally:
        await t.收()


# ------------------------------------------------------------ 遥控边界


async def _遥控(t, vx=0.8, wz=1.2):
    t.rt.arbiter.teleop_check = lambda lease: ""             # 只测故障这一道(租约另有测试)
    return await t.rt.hal.set_velocity(VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=vx,
                                                       vy=0.0, wz=wz, origin="teleop"))


@pytest.fixture
async def 遥台(tmp_path):
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


async def test_遥控_致命故障在_我方遥控不发_当拍停车(遥台):
    t = 遥台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    r = await _遥控(t)
    assert r.rejected and r.reason.startswith("teleop_fatal") and "左前腿过流" in r.reason


async def test_遥控_故障消了只是锁着_照常可遥控(遥台):
    t = 遥台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(3)
    assert t.rt.fault_latch.latched is not None
    r = await _遥控(t, vx=0.5, wz=0.3)
    assert not r.rejected and r.applied_vx == pytest.approx(0.5)


async def test_遥控_故障状态不明_只许慢速(遥台):
    t = 遥台
    await t.连()

    async def 坏():
        raise RuntimeError("旁路断了")
    t.dog.faults = 坏
    await t.拍(int(hal_device.FAULT_STALE_MS / 100) + 5)
    assert t.rt._device_fault_state()[0] == "unknown"
    r = await _遥控(t, vx=0.8, wz=1.2)
    assert not r.rejected
    assert r.applied_vx <= rt_mod.TELEOP_UNKNOWN_MPS + 1e-9
    assert abs(r.applied_wz) <= rt_mod.TELEOP_UNKNOWN_RADPS + 1e-9


async def test_遥控_none机型_照常(遥台):
    t = 遥台
    caps = t.dog.hal_capabilities()
    import dataclasses
    new = dataclasses.replace(caps, faults="none")
    t.dog.hal_capabilities = lambda: new
    await t.连()
    r = await _遥控(t, vx=0.5, wz=0.3)
    assert not r.rejected and r.applied_vx == pytest.approx(0.5)


async def test_遥控_零速照常放行_致命故障时也能发停(遥台):
    t = 遥台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    r = await _遥控(t, vx=0.0, wz=0.0)
    assert not r.rejected
