"""MP-ULTRA-01:D1 Ultra 骨架的契约测试 —— 全 UNKNOWN、不给遥控、不动、不依赖 D1 Max 适配器。"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from nexwar_adapter_d1ultra import D1ULTRA
from nexwar_adapter_d1ultra import info as INFO
from nexwar_adapter_d1ultra.hal import ADAPTER_ID, D1UltraHal

from nexwar_contract import robot_profile as RP
from nexwar_contract.hal import HalUnsupported, RobotHAL

PKG = Path(__file__).resolve().parents[1] / "src" / "nexwar_adapter_d1ultra"


def test_档案只填厂家明写的规格_遥控停车余量感知全UNKNOWN():
    # MP-ULTRA-02 起:厂家指南 V2.0.7 明写的几项是 vendor_spec(带章节证据),其余一律 UNKNOWN
    w = D1ULTRA.to_wire()
    for s in RP.SECTIONS:
        for k, v in w[s].items():
            if v["source"] != "unknown":
                assert v["source"] == "vendor_spec" and "V2.0.7" in v["evidence"], (s, k)
    for s in ("braking", "margin_policy", "sensing"):
        assert all(v["source"] == "unknown" for v in w[s].values()), s
    assert w["motion"]["teleop_max_vx"]["source"] == "unknown"
    assert w["motion"]["teleop_max_wz"]["source"] == "unknown"
    assert w["calibration"] == []


def test_档案登记了_但不给默认遥控_自主项缺停车和感知():
    assert RP.profile_for("d1ultra") is D1ULTRA
    st = RP.status_for("d1ultra")
    assert st.present and not st.teleop_ok
    assert set(st.autonomy_missing) == {"braking.stop_confirm_s", "braking.stop_settle_s",
                                        "sensing.obstacle_h_lo", "sensing.obstacle_h_hi"}
    with pytest.raises(Exception, match="base_margin"):
        RP.derived(D1ULTRA)                                # 余量是站点策略,不拿 D1 Max 补


def test_没抄D1Max的数():
    d1 = RP.D1MAX.to_wire()
    u = D1ULTRA.to_wire()
    for s in RP.SECTIONS:
        for k, v in u[s].items():
            if k in d1[s]:
                assert v["value"] != d1[s][k]["value"] or d1[s][k]["value"] is None, (s, k)


def test_没给机身_HAL实现全部原语_全部拒_能力报0():
    names = [n for n, _ in inspect.getmembers(RobotHAL, predicate=inspect.isfunction)
             if not n.startswith("_")]
    hal = D1UltraHal()
    for n in names:
        assert callable(getattr(hal, n, None)), n
    caps = hal.hal_capabilities()
    assert caps.max_vx == 0 and caps.max_wz == 0 and caps.max_vx_teleop == 0
    assert not caps.lateral and not any(caps.sensing.values())
    assert not any(caps.actuators.values()) and caps.postures == ()
    assert hal.robot_model == "d1ultra" and ADAPTER_ID.startswith("d1ultra/")


async def test_HAL_连接和运动都拒_收尾幂等():
    hal = D1UltraHal()
    for coro in (hal.connect(), hal.acquire_control(), hal.set_velocity(None), hal.stop(),
                 hal.emergency_stop(True), hal.odometry()):
        with pytest.raises(HalUnsupported, match="等厂家资料"):
            await coro
    await hal.close()
    await hal.close()


def test_不依赖D1Max适配器_代码里没有按机型分支():
    for p in PKG.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
                assert not any("adapter_d1max" in m or "nexwar_patrol" in m for m in mods), p
    agent = Path(__file__).resolve().parents[2] / "robot-agent" / "src"
    for p in agent.rglob("*.py"):                           # 代理里不许有 == "d1ultra" 这种分支
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Compare):
                consts = [c.value for c in ast.walk(n) if isinstance(c, ast.Constant)]
                assert "d1ultra" not in consts, (p, n.lineno)


def test_资料清单_登记规则_阻断():
    st = INFO.blocking([])
    assert set(st["blocked"]["autonomy"]) >= {"U02", "U03", "U04", "U06", "U07", "U12"}
    assert "U03" in st["blocked"]["teleop"]
    good = {"item": "U03", "source_doc": "D1Ultra-停车规格-v1.pdf", "received": "2026-12-20",
            "sha256": "ab" * 32}
    st = INFO.blocking([good, dict(good, item="U99"), dict(good, item="U02", sha256="0" * 64),
                        dict(good, item="U01", source_doc="TODO")])
    assert st["received"] == ["U03"] and len(st["bad_records"]) == 3
    assert "U03" not in st["blocked"]["teleop"] and "U02" in st["blocked"]["teleop"]
    assert "登记 ≠ 核实" in st["note"]
    # 登记了资料,档案也不会自己变:遥控照旧不给
    assert not RP.status_for("d1ultra").teleop_ok


def test_清单命令行(capsys):
    assert INFO.main([]) == 0
    out = capsys.readouterr().out
    assert '"U12"' in out and '"blocked"' in out


async def test_代理按档案拒D1Ultra遥控_不靠机型分支(tmp_path):
    from nexwar_adapter_sim.robot import SimRobot
    from nexwar_agent.runtime import AgentRuntime
    from nexwar_contract.memory_broker import MemoryBroker, MemoryTransport
    from nexwar_contract.messages import Command
    from nexwar_contract.registration import Registration
    from nexwar_contract.teleop import teleop_grant_payload
    from nexwar_patrol.protocol.nav_types import Pose
    hal = SimRobot(now_ms=lambda: 1_000_000)
    hal.robot_model = "d1ultra"                     # 用仿真当替身,只看档案这一关
    reg = Registration(site_id="s", robot_id="r", credential_fingerprint="f", issued_at=0,
                       expires_at=10**12)
    rt = AgentRuntime(transport=MemoryTransport(MemoryBroker(), "dog"), registration=reg,
                      hal=hal, store_dir=tmp_path / "a", now_ms=lambda: 1_000_000,
                      loaded_map=("m", "1"), boot_id="b", home=Pose.from_xy_yaw(0.0, 0.0),
                      monotonic=lambda: 50.0)
    try:
        cmd = Command(command_id="g", task_id="teleop-1", kind="teleop", issued_at=1_000_000,
                      expires_at=1_060_000, control_epoch=1, priority=100,
                      payload=teleop_grant_payload(lease_epoch=1, operator="o",
                                                   lease_ttl_ms=5000))
        why = rt._admit(cmd)
        assert why.startswith("profile: 运动 / 停车能力没核实"), why
    finally:
        await rt.close()
