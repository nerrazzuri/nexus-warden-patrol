"""D52 安全联锁确认入口(机器人这一头):能力里分清锁存类别、此刻能不能确认、挡着的原因;
确认时机器人再核一遍(故障状态、存储、**停稳**)。确认只解锁存,不恢复旧任务(SF4 测试已有)。

| 要求 | 测试 |
|---|---|
| 类别:首次安装 / 故障 / 异常重启 / 升级 / 持久化失败 / 故障来源断过 | ``类别_*`` |
| 能力里有 ``category`` / ``ack_ready`` / ``blockers``,随状态变 | ``能力_*`` |
| 没停稳 → 机器人拒(不靠界面) | ``确认_没停稳_拒`` |
| 没有故障接口(没有故障证据)→ 不显示可确认、机器人也拒 | ``确认_没有故障接口_*`` |
| 没锁存时重复确认仍是空操作(不因在动被拒) | 见 ``test_sf4_persistent_fault`` |
"""
from __future__ import annotations

import pytest
from test_relocalize import _ack, _goto
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子
from test_runtime_maps import _cmd

from nexwar_agent import fault_latch as F
from nexwar_agent import runtime as RT


@pytest.fixture
async def 台(tmp_path):
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


def _fa(t):
    return t.ears.by["capabilities"][-1]["tasks"]["fault_ack"]


@pytest.mark.parametrize("why,cat", [
    (F.MISSING_WHY, "first_install"), (F.ABNORMAL_WHY, "abnormal_restart"),
    (F.OLD_FORMAT_WHY, "upgrade"), (F.STORE_WHY, "store_failure"),
    (RT.FAULT_START_WHY, "fault_source_gap"), (RT.FAULT_GAP_WHY, "fault_source_gap"),
    ("7: 左前腿过流", "fault"),
])
async def test_类别_按锁存原因分(台, why, cat):
    t = 台
    await t.连()
    t.rt.fault_latch.latch(why, new_occurrence=True)
    assert t.rt._latch_category() == cat


async def test_类别_没锁_空(台):
    t = 台
    await t.连()
    assert t.rt.fault_latch.latched is None and t.rt._latch_category() == ""


async def test_能力_故障在_不能确认_消了停稳_能确认(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    fa = _fa(t)
    assert fa["latched"] and fa["category"] == "fault" and fa["ack_ready"] is False
    assert "fault_present" in fa["blockers"]
    t.dog.clear_faults()
    await t.拍(3)
    fa = _fa(t)
    assert fa["ack_ready"] is True and fa["blockers"] == [], fa


async def test_能力_没锁_不显示可确认(台):
    t = 台
    await t.连()
    await t.拍(2)
    fa = _fa(t)
    assert fa["latched"] is False and fa["ack_ready"] is False and fa["category"] == ""


async def test_确认_没停稳_拒(台, monkeypatch):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(3)

    async def 还在动():
        return False
    monkeypatch.setattr(t.rt.hal, "stopped", 还在动)
    await t.拍(2)
    assert "not_stopped" in _fa(t)["blockers"] and _fa(t)["ack_ready"] is False
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                         "instance": t.rt.fault_latch.instance}, "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith("not_stopped"), a
    assert t.rt.fault_latch.latched is not None


async def test_确认_问不到停没停_拒(台, monkeypatch):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(3)

    async def 坏():
        raise RuntimeError("运控不回")
    monkeypatch.setattr(t.rt.hal, "stopped", 坏)
    await t.拍(2)
    assert "motion_unknown" in _fa(t)["blockers"]
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                         "instance": t.rt.fault_latch.instance}, "a1", t.c))
    await t.拍(1)
    assert _ack(t.ears)["reason"].startswith("motion_unknown")


async def test_确认_没有故障接口_不显示可确认_机器人也拒(台, monkeypatch):
    t = 台
    await t.连()
    monkeypatch.setattr(t.rt, "_device_fault_contract", lambda: "none")
    t.rt.fault_latch.latch(F.MISSING_WHY, new_occurrence=True)
    await t.拍(2)
    fa = _fa(t)
    assert fa["ack_ready"] is False and "no_fault_source" in fa["blockers"]
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                         "instance": t.rt.fault_latch.instance}, "a1", t.c))
    await t.拍(1)
    assert _ack(t.ears)["reason"].startswith("no_fault_source")


async def test_确认_不恢复旧任务_新任务要重新派(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(10)
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(10)
    t.dog.clear_faults()
    await t.拍(10)
    x = t.dog.x
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                         "instance": t.rt.fault_latch.instance}, "a1", t.c))
    await t.拍(20)
    assert _ack(t.ears)["result"] == "accepted" and abs(t.dog.x - x) < 0.05



async def test_没锁时_没有挡着的原因_运控状态变了也不重发能力(台):
    """回归(12-06 固定 SHA 回归抓到):没锁时 blockers 曾带 motion_unknown,状态一变就重发能力,
    把站点那边的能力盖了(站点排程测试 11 条红)。没锁 = 没有要确认的 = 空、不重发。"""
    t = 台
    await t.连()
    await t.拍(3)
    assert t.rt.fault_latch.latched is None
    assert t.rt._ack_blockers() == [] and _fa(t)["blockers"] == []
    n = len(t.ears.by["capabilities"])
    t.rt._stopped_now = False                        # 没锁时这些不该影响能力
    await t.拍(3)
    t.rt._stopped_now = None
    await t.拍(3)
    assert len(t.ears.by["capabilities"]) == n
