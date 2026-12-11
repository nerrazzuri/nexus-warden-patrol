"""D1 Ultra 的 RobotHAL 骨架。**没接 SDK**:连接、控制、运动、传感全部抛 :class:`HalUnsupported`,
能力如实报 0 / False(不照抄 D1 Max)。真 SDK 控制、运动模型、停车等厂家资料(``info.py``)。

代理拿这个 HAL 起不来(``connect`` 就拒),所以不会有任何运动输出。代理里**不加**按机型的分支:
差异全部走能力档案(``robot_model = "d1ultra"``)和 HAL 能力。
"""
from __future__ import annotations

from typing import Any, NoReturn

from nexwar_contract.hal import ACTUATOR_KEYS, SENSING_KEYS, HalCapabilities, HalUnsupported

ADAPTER_ID = "d1ultra/0.0.0"
WHY = "D1 Ultra 适配器还没接 SDK:等厂家资料(见 nexwar_adapter_d1ultra.info)"


def _no(what: str) -> NoReturn:
    raise HalUnsupported(f"{what}:{WHY}")


class D1UltraHal:
    adapter_id = ADAPTER_ID
    robot_model = "d1ultra"

    def hal_capabilities(self) -> HalCapabilities:
        return HalCapabilities(max_vx=0.0, max_wz=0.0, deadband_vx=0.0, lateral=False,
                               control_releasable=False, recharge_mode="none",
                               sensing=dict.fromkeys(SENSING_KEYS, False),
                               actuators=dict.fromkeys(ACTUATOR_KEYS, False))

    # ---- 生命周期
    async def connect(self) -> None:
        _no("connect")

    async def close(self) -> None:
        return None                     # 幂等:没连过,收尾是空操作

    async def health(self) -> Any:
        _no("health")

    # ---- 控制权 / 运动 / 急停
    async def acquire_control(self) -> None:
        _no("acquire_control")

    async def release_control(self) -> None:
        _no("release_control")

    async def control_status(self) -> Any:
        _no("control_status")

    async def motion_status(self) -> Any:
        _no("motion_status")

    async def set_motion_mode(self, mode: str) -> None:
        _no("set_motion_mode")

    async def set_velocity(self, cmd: Any) -> Any:
        _no("set_velocity")

    async def stop(self) -> None:
        _no("stop")

    async def stopped(self) -> bool:
        _no("stopped")

    async def emergency_stop(self, on: bool) -> None:
        _no("emergency_stop")

    async def estop_status(self) -> bool:
        _no("estop_status")

    async def estop_reset(self) -> None:
        _no("estop_reset")

    async def soft_estop_confirmed(self) -> bool:
        _no("soft_estop_confirmed")

    # ---- 传感
    async def odometry(self) -> Any:
        _no("odometry")

    async def imu(self) -> Any:
        _no("imu")

    async def lidar(self) -> Any:
        _no("lidar")

    async def ultrasonic(self) -> Any:
        _no("ultrasonic")

    async def joints(self) -> Any:
        _no("joints")

    async def contacts(self) -> Any:
        _no("contacts")

    async def battery(self) -> Any:
        _no("battery")

    async def faults(self) -> Any:
        _no("faults")

    # ---- 外设
    async def light(self, channel: str, on: bool) -> None:
        _no("light")

    async def strobe(self, channel: str, pattern: str, max_s: float) -> None:
        _no("strobe")

    async def siren(self, on: bool, max_s: float) -> None:
        _no("siren")

    async def sound(self, clip_or_tts: str, max_s: float) -> None:
        _no("sound")

    async def spotlight(self, on: bool, max_s: float) -> None:
        _no("spotlight")

    async def head(self, pan: float, tilt: float) -> None:
        _no("head")

    async def camera_sources(self) -> tuple[str, ...]:
        _no("camera_sources")

    async def snapshot(self, source: str) -> bytes:
        _no("snapshot")

    async def stream_url(self, source: str) -> str:
        _no("stream_url")

    async def depth(self) -> Any:
        _no("depth")

    async def thermal(self) -> Any:
        _no("thermal")

    async def audio_session(self) -> Any:
        _no("audio_session")

    # ---- 回充
    async def recharge_start(self) -> None:
        _no("recharge_start")

    async def recharge_stop(self) -> None:
        _no("recharge_stop")

    async def undock(self) -> None:
        _no("undock")

    async def recharge_status(self) -> str:
        _no("recharge_status")
