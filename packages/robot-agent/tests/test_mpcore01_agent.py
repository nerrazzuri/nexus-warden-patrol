"""MP-CORE-01 P1:代理按适配器声明的机型取档案;缺档案只告警;没核实运动 / 停车的机型不给默认遥控。
另:D1 Max 档案跟感知 / 停稳常数逐位相等(黄金表的跨包部分)。"""
from __future__ import annotations

import logging

import pytest

from nexwar_adapter_d1max.hal import D1MaxHal
from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent.runtime import AgentRuntime
from nexwar_contract.memory_broker import MemoryBroker, MemoryTransport
from nexwar_contract.messages import Command
from nexwar_contract.registration import Registration
from nexwar_contract.robot_profile import D1MAX
from nexwar_contract.teleop import teleop_grant_payload
from nexwar_patrol.protocol.nav_types import Pose

REG = Registration(site_id="s", robot_id="r", credential_fingerprint="f", issued_at=0,
                   expires_at=10**12)


def _rt(tmp_path, hal):
    return AgentRuntime(transport=MemoryTransport(MemoryBroker(), "dog"), registration=REG,
                        hal=hal, store_dir=tmp_path / "agent", now_ms=lambda: 1_000_000,
                        loaded_map=("m", "1"), boot_id="b", home=Pose.from_xy_yaw(0.0, 0.0),
                        monotonic=lambda: 50.0)


def _teleop():
    return Command(command_id="g1", task_id="teleop-1", kind="teleop", issued_at=1_000_000,
                   expires_at=1_060_000, control_epoch=1, priority=100,
                   payload=teleop_grant_payload(lease_epoch=1, operator="op", lease_ttl_ms=5000))


def test_D1Max和仿真都声明机型_有档案_遥控照旧():
    assert D1MaxHal.robot_model == "d1max" and SimRobot.robot_model == "d1max"


async def test_D1Max机型_档案在_遥控准入跟原来一样(tmp_path):
    rt = _rt(tmp_path, SimRobot(now_ms=lambda: 1_000_000))
    try:
        assert rt.robot_model == "d1max" and rt.profile_status.present
        assert rt.profile_status.teleop_ok
        assert not rt._admit(_teleop()).startswith("profile")
    finally:
        await rt.close()


@pytest.mark.parametrize("model", ["d1ultra_unregistered", "d1edu"])
async def test_声明了机型但没档案_拒默认遥控_告警(tmp_path, caplog, model):
    hal = SimRobot(now_ms=lambda: 1_000_000)
    hal.robot_model = model
    with caplog.at_level(logging.WARNING):
        rt = _rt(tmp_path, hal)
    try:
        assert not rt.profile_status.present
        assert rt._admit(_teleop()).startswith("profile: 没有能力档案")
        assert f"profile_missing:{model}" in caplog.text
        # P1 只告警:自主任务准入不因缺档案多拦(P4 才拦,单独评审)
        assert rt.profile_status.warnings[0] == f"profile_missing:{model}"
    finally:
        await rt.close()


async def test_没声明机型的老适配器_只告警不拦(tmp_path, caplog):
    hal = SimRobot(now_ms=lambda: 1_000_000)
    hal.robot_model = None
    with caplog.at_level(logging.WARNING):
        rt = _rt(tmp_path, hal)
    try:
        assert rt.robot_model is None and "profile_missing:undeclared" in caplog.text
        assert not rt._admit(_teleop()).startswith("profile")
    finally:
        await rt.close()


def test_黄金表_感知和停稳常数():
    from nexwar_localizer.obstacles import Config

    from nexwar_agent import motion_permit as MPm
    from nexwar_agent import obstacles as AO
    c = Config()
    assert D1MAX.get("sensing", "obstacle_h_lo").value == c.h_lo
    assert D1MAX.get("sensing", "obstacle_h_hi").value == c.h_hi
    assert D1MAX.get("sensing", "obstacle_drop").value == c.drop
    assert D1MAX.get("sensing", "nose_half_w").value == c.nose_half_w
    assert D1MAX.get("sensing", "perception_latency_s").value == AO.PERCEPTION_LATENCY_S
    assert D1MAX.get("braking", "stop_confirm_s").value == MPm.STOP_CONFIRM_S
    assert D1MAX.get("braking", "stop_settle_s").value == MPm.STOP_SETTLE_S
    assert c.body_len == D1MAX.get("envelope", "body_len").value
    assert c.margin == D1MAX.get("margin_policy", "base_margin").value
