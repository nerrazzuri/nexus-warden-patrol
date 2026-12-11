"""MP-ULTRA-02:D1 Ultra-W 接厂家 SDK(ZSL-1W)的 HAL。全部用假机身 + 注入的钟,不连机器人。

真 SDK 只在 ``NEXWAR_D1ULTRA_SDK`` 指到厂家 ``lib/zsl-1w/<arch>`` 时核对方法名
(只导入,不 initRobot)。
"""
from __future__ import annotations

import math
import os

import pytest
from nexwar_adapter_d1ultra import body as B
from nexwar_adapter_d1ultra import info as INFO
from nexwar_adapter_d1ultra.hal import PROVISIONAL_MAX, D1UltraHal

from nexwar_contract import robot_profile as RP
from nexwar_contract.hal import HalUnsupported, MotionStatus, VelocityCommand


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def make(allow_motion: bool = True, **kw):  # type: ignore[no-untyped-def]
    c = Clock()
    body = B.FakeBody(c, transition_s=0.5)
    hal = D1UltraHal(body, allow_motion=allow_motion, run_pump=False, monotonic=c,
                     now_ms=lambda: int(c.t * 1000), **kw)
    return c, body, hal


def run(c: Clock, hal: D1UltraHal, seconds: float, hz: float = 20.0) -> None:
    for _ in range(int(round(seconds * hz))):
        c.t += 1.0 / hz
        hal.pump_once()


def vel(vx: float = 0.0, vy: float = 0.0, wz: float = 0.0, ttl_ms: int = 500) -> VelocityCommand:
    return VelocityCommand(seq=1, ttl_ms=ttl_ms, frame="base", vx=vx, vy=vy, wz=wz)


async def stand(c: Clock, hal: D1UltraHal) -> None:
    await hal.connect()
    await hal.acquire_control()
    await hal.set_motion_mode("stand")
    run(c, hal, 0.6)


# ------------------------------------------------------------------ 默认:运动关

async def test_默认运动关_能连能读_一条move都不发():
    c, body, hal = make(allow_motion=False)
    caps = hal.hal_capabilities()
    assert caps.max_vx == 0 and caps.max_wz == 0 and not caps.lateral and caps.postures == ()
    assert caps.sensing["imu"] and caps.sensing["joint_effort"] and not caps.sensing["lidar"]
    assert caps.faults == "" and not caps.control_releasable
    await hal.connect()
    await hal.connect()                                    # 幂等:不重复 initRobot
    assert body.inited == 1
    await hal.acquire_control()
    run(c, hal, 2.0)
    odo = await hal.odometry()
    assert odo.valid and odo.stamp_kind == "read" and odo.frame_id == "odom"
    assert (await hal.imu()).valid
    assert (await hal.battery()).percent == 80.0
    assert (await hal.set_velocity(vel(0.3))).reason == "motion_disabled"
    with pytest.raises(HalUnsupported, match="allow_motion"):
        await hal.set_motion_mode("stand")
    assert body.moves == [] and "stand_up" not in body.calls
    assert await hal.motion_status() is MotionStatus.LYING
    await hal.close()


async def test_默认运动关_急停照样能下():
    c, body, hal = make(allow_motion=False)
    await hal.connect()
    await hal.emergency_stop(True)
    assert "passive" in body.calls and await hal.estop_status()
    run(c, hal, 1.0)
    assert await hal.soft_estop_confirmed()


# ------------------------------------------------------------------ 运动开(只给以后单独批准的核实)

async def test_站起来_心跳每拍都发_ttl到期发0():
    c, body, hal = make()
    await stand(c, hal)
    assert await hal.motion_status() is MotionStatus.READY
    r = await hal.set_velocity(vel(0.3, ttl_ms=300))
    assert not r.rejected and r.applied_vx == 0.3
    n0 = len(body.moves)
    run(c, hal, 1.0)
    sent = body.moves[n0:]
    assert len(sent) == 20                                 # 20 Hz,一拍不落
    assert all(m[1] == 0.3 for m in sent[:5]) and all(m[1:] == (0.0, 0.0, 0.0) for m in sent[6:])
    run(c, hal, 5.0)                                       # 没命令也一直发 0:运控不会 3 秒后趴下
    assert body.mode_now in B.STANDING_MODES


async def test_速度上限_下沿_死区_非有限数():
    c, body, hal = make()
    await stand(c, hal)
    r = await hal.set_velocity(vel(9.0, 0.05, 0.05))
    assert r.clamped and r.applied_vx == PROVISIONAL_MAX["vx"] and r.applied_wz == 0.0
    assert body.moves[-1][1:] == (PROVISIONAL_MAX["vx"], 0.0, 0.0)   # vy / wz 低于厂家下沿发 0
    r = await hal.set_velocity(vel(-9.0, -9.0, -9.0))
    assert body.moves[-1][1:] == (-0.5, -0.3, -0.8) and r.applied_wz == -0.8
    assert (await hal.set_velocity(vel(0.02))).reason == "deadband"
    assert (await hal.set_velocity(vel(math.nan))).reason == "non_finite"
    for _, vx, vy, wz in body.moves:                       # 发出去的每条都在厂家范围里
        B.check_move(vx, vy, wz)


def test_构造参数不许超厂家范围():
    with pytest.raises(ValueError, match="max_vx"):
        make(max_vx=4.0)
    with pytest.raises(ValueError, match="pump_hz"):
        make(pump_hz=0.2)
    with pytest.raises(ValueError):
        B.check_move(0.02, 0.0, 0.0)


async def test_没控制权_急停_趴着_都拒速度():
    c, body, hal = make()
    await hal.connect()
    run(c, hal, 0.2)
    assert (await hal.set_velocity(vel(0.3))).reason == "no_control"
    await hal.acquire_control()
    assert (await hal.set_velocity(vel(0.3))).reason == "not_standing"
    await hal.set_motion_mode("stand")
    run(c, hal, 0.6)
    await hal.emergency_stop(True)
    assert (await hal.set_velocity(vel(0.3))).reason == "estop"
    run(c, hal, 1.0)
    assert body.mode_now == B.MODE_DAMPING and await hal.soft_estop_confirmed()
    await hal.estop_reset()                                # 复位不自己站起来
    run(c, hal, 1.0)
    assert body.mode_now == B.MODE_DAMPING
    assert (await hal.set_velocity(vel(0.3))).reason == "not_standing"


async def test_断链_丢命令丢控制权_恢复后不自己走():
    c, body, hal = make()
    await stand(c, hal)
    await hal.set_velocity(vel(0.3, ttl_ms=5000))
    run(c, hal, 0.2)
    body.link = False
    run(c, hal, 0.2)
    h = await hal.health()
    assert not h.link_ok and not h.control and h.estop        # 不知道按急停算
    assert (await hal.set_velocity(vel(0.3))).reason == "link_down"
    assert not (await hal.odometry()).valid
    body.link = True
    run(c, hal, 0.2)
    assert (await hal.health()).link_ok and not (await hal.control_status()).held
    assert all(m[1:] == (0.0, 0.0, 0.0) for m in body.moves[-3:])    # 回来了也只发 0


async def test_读数卡住超过stale_算链路坏():
    c, body, hal = make()
    await stand(c, hal)
    c.t += 1.0                                             # 一秒没读到新数
    assert not (await hal.health()).link_ok
    assert (await hal.set_velocity(vel(0.3))).reason == "link_down"
    assert not await hal.stopped()


async def test_走着不许趴下_停稳了才行():
    c, body, hal = make()
    await stand(c, hal)
    await hal.set_velocity(vel(0.3, ttl_ms=2000))
    run(c, hal, 0.2)
    with pytest.raises(RuntimeError, match="还在走"):
        await hal.set_motion_mode("lie")
    await hal.stop()
    run(c, hal, 0.2)
    assert await hal.stopped()
    await hal.set_motion_mode("lie")
    run(c, hal, 0.6)
    assert await hal.motion_status() is MotionStatus.LYING
    with pytest.raises(HalUnsupported):
        await hal.set_motion_mode("crawl")


async def test_厂家返回码_电机故障记致命():
    c, body, hal = make()
    await stand(c, hal)
    body.rc_next["move"] = 0x3011
    r = await hal.set_velocity(vel(0.3))
    assert r.rejected and "电机故障" in r.reason
    f = await hal.faults()
    assert [x.code for x in f] == ["sdk_0x3011"] and f[0].fatal
    body.rc_next["stand_up"] = 0x3007
    await hal.stop()
    run(c, hal, 0.2)
    with pytest.raises(RuntimeError, match="状态机切换失败"):
        await hal.set_motion_mode("stand")


async def test_撞击峰值读走就清_承重不含轮子():
    c, body, hal = make(allow_motion=False)
    await hal.connect()
    body.acc_now = (0.0, 0.0, 3 * 9.80665)
    run(c, hal, 0.1)
    body.acc_now = (0.0, 0.0, 9.80665)
    run(c, hal, 0.1)
    s = await hal.imu()
    assert abs(s.shock_g - 2.0) < 1e-6 and s.load == 12.0       # 3 组 × 4 关节 × 1.0
    assert (await hal.imu()).shock_g < 1e-6
    j = await hal.joints()
    assert set(j) >= {"abad", "hip", "knee", "foot", "order"} and "没核实" in j["order"]


async def test_收尾先归零_再关():
    c, body, hal = make()
    await stand(c, hal)
    await hal.set_velocity(vel(0.3, ttl_ms=5000))
    await hal.close()
    assert body.moves[-1][1:] == (0.0, 0.0, 0.0)
    await hal.close()


async def test_相机流地址_其他外设如实拒():
    c, body, hal = make(allow_motion=False, robot_ip="192.168.168.168")
    assert await hal.stream_url("front") == "rtsp://192.168.168.168:8554/test"
    for coro in (hal.lidar(), hal.siren(True, 1), hal.recharge_start(), hal.snapshot("front")):
        with pytest.raises(HalUnsupported):
            await coro


async def test_真跑心跳任务():
    c, body, hal = make()
    hal._run_pump = True
    import asyncio
    await hal.connect()
    n = len(body.moves)
    c.t += 0.0
    await asyncio.sleep(0.12)                              # 任务在跑(钟是假的,只看没崩)
    assert hal._task is not None and not hal._task.done()
    await hal.close()
    assert hal._task is None and len(body.moves) == n      # 没站过,心跳不发 move


# ------------------------------------------------------------------ 档案 / 资料

def test_档案_厂家规格填了_遥控还是不给():
    st = RP.status_for("d1ultra")
    assert not st.teleop_ok and "teleop_stop_on_link_loss" in st.teleop_why
    p = RP.profile_for("d1ultra")
    assert p is not None and p.get("envelope", "body_len").value == 0.630
    assert p.get("motion", "max_vx").source == "vendor_spec"


def test_资料登记_收到的都合规_阻断只剩没资料的():
    assert all(INFO.check_record(r) == "" for r in INFO.RECEIVED)
    st = INFO.blocking(list(INFO.RECEIVED))
    assert st["received"] == ["U01", "U02", "U04", "U05", "U06", "U07", "U09"]
    assert st["blocked"]["teleop"] == ["U03", "U12"]
    assert set(st["blocked"]["autonomy"]) == {"U03", "U08", "U12"}
    assert "peripherals" not in st["blocked"]


@pytest.mark.skipif(not os.environ.get("NEXWAR_D1ULTRA_SDK"), reason="没指厂家 SDK 目录")
def test_真厂家库_方法名都在_只导入不连():
    mod = B.load_sdk()
    app = mod.HighLevel()
    assert [m for m in B.SDK_METHODS if not hasattr(app, m)] == []
