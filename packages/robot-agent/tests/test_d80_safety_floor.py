"""D80:不可降级底线 + 救援边界(离线)。应用内检查挡不住「根本不读账本的旧软件」—— 那一条是
外层 / 部署层的设计要求,这里用测试钉住「应用内能做到哪儿」。"""
from __future__ import annotations

import copy

import pytest

from nexwar_agent.safety_floor import (
    RESCUE_V,
    FloorLedger,
    autonomy_allowed,
    grant_rescue,
    rescue_cmd,
)


def ledger():
    led = FloorLedger()
    led.append("floor", level=4, by="site-4")
    return led


def test_同级或更高的软件_可自主():
    assert autonomy_allowed(ledger(), 4)[0] and autonomy_allowed(ledger(), 5)[0]


@pytest.mark.parametrize("sw, frag", [(3, "降级"), (None, "版本不明")])
def test_回滚到低底线或版本不明_禁自主(sw, frag):
    ok, why = autonomy_allowed(ledger(), sw)
    assert not ok and frag in why


def test_锁存未清_禁自主_清了才放():
    led = ledger()
    led.append("latch", fault="fatal-1")
    assert not autonomy_allowed(led, 4)[0]
    led.append("latch_clear", by="op-1")
    assert autonomy_allowed(led, 4)[0]


def test_旧备份恢复_不能覆盖新故障历史():
    led = ledger()
    old = copy.deepcopy(led.entries)
    led.append("latch", fault="fatal-2")
    assert "旧备份" in led.restore(old)
    assert led.latched()


def test_备份是当前链的延长_才接受():
    led = ledger()
    newer = FloorLedger(copy.deepcopy(led.entries))
    newer.append("fault", inst="f-9")
    assert led.restore(newer.entries) == "" and len(led.entries) == 2


def test_篡改账本_链校验不过_禁自主():
    led = ledger()
    led.append("latch", fault="x")
    led.entries[1]["kind"] = "latch_clear"
    assert not autonomy_allowed(led, 4)[0]


def test_删掉锁存记录_链断_禁自主():
    led = ledger()
    led.append("latch", fault="x")
    led.append("floor", level=4, by="again")
    del led.entries[1]
    assert not autonomy_allowed(led, 4)[0]


def test_已知限制_旧软件不读账本_应用内挡不住_要外层阻断():
    """把这条写成测试:旧软件根本不调 autonomy_allowed —— 应用内没有任何东西能拦它。"""
    def old_software_decides(_ledger):
        return True                                         # 不读账本
    assert old_software_decides(ledger()) is True


# ---------------------------------------------------------------- 救援

def lease(**kw):
    base = dict(admin="admin-1", witness_los=True, situation="healthy_loc_lost", conditions=set(),
                now=0.0, pose=(0.0, 0.0, 0.0), space_radius_m=0.8)
    base.update(kw)
    return grant_rescue(**base)


@pytest.mark.parametrize("cond", ["unknown_hw", "fatal", "estop", "brake_unknown",
                                  "control_unknown", "fault_stale", "vendor_control"])
def test_不明故障致命急停控制权不明来源过期_禁止救援(cond):
    ls, why = lease(conditions={cond})
    assert ls is None and "禁止" in why


@pytest.mark.parametrize("kw, frag", [
    (dict(admin=None), "管理员"), (dict(witness_los=False), "视线"),
    (dict(situation="motor_fault"), "情形"), (dict(space_radius_m=0.0), "相对自由空间")])
def test_缺条件不给救援(kw, frag):
    ls, why = lease(**kw)
    assert ls is None and frag in why


def test_正例_按住_心跳_限速_审计():
    ls, _ = lease()
    v, w, why = rescue_cmd(ls, now=0.1, held=True, stream_ok=True, pose=(0, 0, 0), vx=0.5, wz=0.0,
                           conditions=set())
    assert why == "" and v == RESCUE_V
    assert ls.audit[0]["ev"] == "grant"


@pytest.mark.parametrize("step, frag", [
    (dict(held=False), "松手"), (dict(stream_ok=False), "断"), (dict(now=0.9), "心跳"),
    (dict(conditions={"estop"}), "estop"), (dict(pose=(1.1, 0.0, 0.0)), "距离")])
def test_松手断流超时急停越界_停_租约结束不再续(step, frag):
    ls, _ = lease()
    base = dict(now=0.1, held=True, stream_ok=True, pose=(0, 0, 0), vx=0.1, wz=0.0,
                conditions=set())
    base.update(step)
    v, w, why = rescue_cmd(ls, **base)
    assert (v, w) == (0.0, 0.0) and frag in why
    v, w, _ = rescue_cmd(ls, now=0.2, held=True, stream_ok=True, pose=(0, 0, 0), vx=0.1, wz=0.0,
                         conditions=set())
    assert (v, w) == (0.0, 0.0), "结束了就不再续"


def test_租约到期_停():
    ls, _ = lease()
    t = 0.0
    while t < 21.0:
        t += 0.2
        v, w, why = rescue_cmd(ls, now=t, held=True, stream_ok=True, pose=(0, 0, 0), vx=0.0,
                               wz=0.0, conditions=set())
        if why:
            break
    assert "租约" in why


def test_出了已证相对空间_停():
    ls, _ = lease(space_radius_m=0.3)
    poses = [(0.1, 0, 0), (0.2, 0, 0), (0.35, 0, 0)]
    for i, p in enumerate(poses):
        v, w, why = rescue_cmd(ls, now=0.1 * (i + 1), held=True, stream_ok=True, pose=p, vx=0.1,
                               wz=0.0, conditions=set())
    assert "相对空间" in why
