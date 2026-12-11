"""D1 Ultra-W 的 RobotHAL(MP-ULTRA-02):接厂家 SDK(ZSL-1W),读数照实报,**运动默认关**。

- 没给机身(``D1UltraHal()``)= 骨架:连接就拒(:class:`HalUnsupported`),能力全报 0 / False。
- 给了机身、``allow_motion=False``(默认):能连、能读里程 / IMU / 电量 / 关节 / 相机地址;
  **不发任何运动命令**(速度拒 ``motion_disabled``,姿态切换抛 :class:`HalUnsupported`,能力报 0)。
  急停照样能下(``passive``,厂家「紧急停止」= 阻尼趴下)。
- ``allow_motion=True``:只给以后**单独批准**的真机核实用;速度上限是构造参数(缺省暂定值,远低于厂家
  上限),上真机前由 Owner 定。档案里遥控 / 停车能力仍是 UNKNOWN,代理照样不给默认遥控。

设备安全互锁(总设计 §2.1)在这里做,不靠上层:

- **心跳泵**(``pump_hz``,缺省 20 Hz,厂家说 20–50 Hz 就稳):每拍读一次状态;我们发过运动命令之后,
  站着时**每拍都发**(有有效命令发命令,没有发 0),运控 3 秒收不到就会自己阻尼趴下(FAQ 6.9)。
- 速度命令 ``ttl`` 到期 → 下一拍发 0。
- 链路断(``checkConnect`` 假 / 读数抛错 / 读数超过 ``stale_s`` 没更新)→ 丢命令、**丢控制权**,
  恢复后不自己接着走。
- 急停锁存:``passive`` 之后什么速度都拒,复位不自己站起来。
- 换姿态互锁:走着不许趴下(厂家状态机也不许)。

代理里**不加**按机型的分支:差异全部走能力档案(``robot_model = "d1ultra"``)和这里的能力。
"""
from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from nexwar_adapter_d1ultra.body import (
    LYING_MODES,
    MOVE_RANGE,
    RC_FATAL,
    ROBOT_IP_WIFI,
    STANDING_MODES,
    UltraBody,
    rc_text,
)
from nexwar_contract.hal import (
    ACTUATOR_KEYS,
    SENSING_KEYS,
    Battery,
    ControlStatus,
    Fault,
    HalCapabilities,
    HalUnsupported,
    Health,
    ImuSample,
    MotionStatus,
    Odometry,
    VelocityCommand,
    VelocityResult,
)

ADAPTER_ID = "d1ultra/0.1.0"
WHY = "D1 Ultra 适配器没给机身:等厂家资料 / 真机(见 nexwar_adapter_d1ultra.info)"
G = 9.80665
#: 暂定速度上限(``allow_motion=True`` 时才用;远低于厂家 3.7 / 1.0 / 3.0,上真机前 Owner 定)
PROVISIONAL_MAX = {"vx": 0.5, "vy": 0.3, "wz": 0.8}
#: 停稳判定:机身速度、角速度都小于它(没核实,跟着真机记录再定)
STILL_MPS = 0.05
STILL_RADPS = 0.05


def _no(what: str) -> NoReturn:
    raise HalUnsupported(f"{what}:{WHY}")


@dataclass(frozen=True)
class _Snap:
    mono: float
    wall_ms: int
    mode: int
    pos: tuple[float, float, float]
    rpy: tuple[float, float, float]
    vel: tuple[float, float, float]
    gyro: tuple[float, float, float]
    acc: tuple[float, float, float]
    battery: int


class D1UltraHal:
    adapter_id = ADAPTER_ID
    robot_model = "d1ultra"

    def __init__(self, body: UltraBody | None = None, *, allow_motion: bool = False,
                 max_vx: float = PROVISIONAL_MAX["vx"], max_vy: float = PROVISIONAL_MAX["vy"],
                 max_wz: float = PROVISIONAL_MAX["wz"], pump_hz: float = 20.0,
                 stale_s: float = 0.5, robot_ip: str = ROBOT_IP_WIFI, run_pump: bool = True,
                 monotonic: Callable[[], float] = time.monotonic,
                 now_ms: Callable[[], int] = lambda: int(time.time() * 1000)) -> None:
        for name, v in (("max_vx", max_vx), ("max_vy", max_vy), ("max_wz", max_wz)):
            lo, hi = MOVE_RANGE[name[4:]]
            if not (math.isfinite(v) and lo <= v <= hi):
                raise ValueError(f"{name}={v!r} 要在厂家范围 {lo}–{hi} 里")
        if not 1.0 <= pump_hz <= 50.0:
            raise ValueError("pump_hz 要在 1–50 Hz(厂家:20–50 Hz 稳;不能低到 3 秒心跳边上)")
        self._body = body
        self.allow_motion = allow_motion
        self.max_vx, self.max_vy, self.max_wz = max_vx, max_vy, max_wz
        self._period = 1.0 / pump_hz
        self._stale_s = stale_s
        self._robot_ip = robot_ip
        self._run_pump = run_pump
        self._mono, self._now_ms = monotonic, now_ms
        self._connected = False
        self._task: asyncio.Task[None] | None = None
        self._snap: _Snap | None = None
        self._link_err = ""
        self._control = False
        self._engaged = False          # 我们发过运动类命令:从此站着就要每拍发(心跳)
        self._estop = False
        self._cmd: tuple[float, float, float] | None = None
        self._deadline = 0.0
        self._shock = 0.0
        self._faults: dict[str, Fault] = {}
        #: 发出去的每条 ``move``(诊断用;只留最近 200 条)
        self.sent: list[tuple[float, float, float, float]] = []

    # ---------------------------------------------------------------- 能力
    def hal_capabilities(self) -> HalCapabilities:
        moving = self._body is not None and self.allow_motion
        sense = self._body is not None
        return HalCapabilities(
            max_vx=self.max_vx if moving else 0.0, max_wz=self.max_wz if moving else 0.0,
            deadband_vx=MOVE_RANGE["vx"][0] if moving else 0.0, lateral=moving,
            max_vy=self.max_vy if moving else 0.0,
            # 厂家 SDK 优先级高于手柄、不能交回(FAQ 6.11):不报可释放
            control_releasable=False, recharge_mode="none",
            sensing={k: (sense and k in ("imu", "joint_effort")) for k in SENSING_KEYS},
            actuators=dict.fromkeys(ACTUATOR_KEYS, False),
            postures=("stand", "lie") if moving else (),
            # 故障接口(U10)还没资料:不声明 → 代理按「故障状态不明」处理,不签运动许可
            faults="")

    # ---------------------------------------------------------------- 生命周期
    async def connect(self) -> None:
        if self._body is None:
            _no("connect")
        if self._connected:
            return                                         # 幂等
        self._body.connect()
        self._connected = True
        self.pump_once()
        if self._run_pump:
            self._task = asyncio.get_running_loop().create_task(self._pump_loop())

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._connected and self._fresh() and self._standing() and self._engaged:
            self._send(0.0, 0.0, 0.0)                      # 收尾先把速度归零
        self._connected = False
        self._control = False
        self._cmd = None

    async def _pump_loop(self) -> None:
        while True:
            await asyncio.sleep(self._period)
            self.pump_once()

    # ---------------------------------------------------------------- 心跳泵
    def _fresh(self) -> bool:
        s = self._snap
        return (self._connected and s is not None and not self._link_err
                and self._mono() - s.mono <= self._stale_s)

    def _standing(self) -> bool:
        return self._snap is not None and self._snap.mode in STANDING_MODES

    def _lose_link(self, why: str) -> None:
        self._link_err = why
        self._cmd = None
        self._control = False                              # 恢复后不自己接着走

    def pump_once(self) -> None:
        """读一拍状态;该发就发一条 ``move``。测试直接调它(``run_pump=False``)。"""
        if not self._connected or self._body is None:
            return
        b = self._body
        try:
            if not b.connected():
                self._lose_link("checkConnect 假")
                return
            s = _Snap(self._mono(), self._now_ms(), b.mode(), b.position(), b.rpy(),
                      b.body_velocity(), b.gyro(), b.acc(), b.battery())
        except Exception as e:  # noqa: BLE001 —— 厂家读数抛什么都算链路坏
            self._lose_link(f"读数出错:{e}")
            return
        self._snap, self._link_err = s, ""
        n = math.sqrt(sum(a * a for a in s.acc))
        if math.isfinite(n):
            self._shock = max(self._shock, abs(n / G - 1.0))
        if not (self._engaged and self._standing()) or self._estop:
            if not self._standing():
                self._cmd = None
            return
        cmd = (0.0, 0.0, 0.0)
        if self._cmd is not None and self._control and self._mono() < self._deadline:
            cmd = self._cmd
        else:
            self._cmd = None                               # ttl 到期 / 没控制权:发 0
        self._send(*cmd)

    def _send(self, vx: float, vy: float, wz: float) -> int:
        assert self._body is not None
        try:
            rc = self._body.move(vx, vy, wz)
        except Exception as e:  # noqa: BLE001
            self._lose_link(f"move 出错:{e}")
            return -1
        self.sent.append((self._mono(), vx, vy, wz))
        del self.sent[:-200]
        self._note_rc("move", rc)
        return rc

    def _note_rc(self, what: str, rc: int) -> None:
        if rc and rc in RC_FATAL:
            code = f"sdk_0x{rc:04x}"
            self._faults[code] = Fault(code=code, fatal=True, text=f"{what}:{rc_text(rc)}")

    # ---------------------------------------------------------------- 健康 / 控制权
    async def health(self) -> Health:
        if self._body is None:
            _no("health")
        return Health(link_ok=self._fresh(), control=self._control,
                      estop=await self.estop_status(), faults=tuple(self._faults),
                      loc_quality=0.0,                     # HAL 里没有定位
                      head="unknown")                      # 没有前雷达,不许按「头为前」自己走

    async def acquire_control(self) -> None:
        if self._body is None:
            _no("acquire_control")
        if not self._fresh():
            raise RuntimeError(f"D1 Ultra 链路不通,拿不了控制权:{self._link_err or '没读数'}")
        self._control = True

    async def release_control(self) -> None:
        if self._body is None:
            _no("release_control")
        # 厂家没有「交回手柄」:只是不再执行我们的速度;站着时心跳照发 0(停了会 3 秒后趴下)
        self._control = False
        self._cmd = None

    async def control_status(self) -> ControlStatus:
        if self._body is None:
            _no("control_status")
        return ControlStatus(held=self._control, releasable=False,
                             detail="厂家 SDK 优先级高于手柄、不能交回(指南 FAQ 6.11)")

    # ---------------------------------------------------------------- 运动
    async def motion_status(self) -> MotionStatus:
        if self._body is None:
            _no("motion_status")
        if not self._fresh() or self._snap is None:
            return MotionStatus.UNKNOWN
        if self._snap.mode in LYING_MODES:
            return MotionStatus.LYING
        if self._snap.mode in STANDING_MODES:
            ok = self._control and not self._estop and self.allow_motion
            return MotionStatus.READY if ok else MotionStatus.STANDING
        return MotionStatus.UNKNOWN

    def _moving(self) -> bool:
        s = self._snap
        if s is None:
            return True
        return (self._cmd is not None or math.hypot(s.vel[0], s.vel[1]) > STILL_MPS
                or abs(s.gyro[2]) > STILL_RADPS)

    async def set_motion_mode(self, mode: str) -> None:
        if self._body is None:
            _no("set_motion_mode")
        if not self.allow_motion:
            raise HalUnsupported("D1 Ultra 运动没开(allow_motion=False):不换姿态")
        if mode not in ("stand", "lie"):
            raise HalUnsupported(f"D1 Ultra 只做 stand / lie,不认 {mode!r}")
        if not self._control:
            raise RuntimeError("没有控制权,换不了姿态")
        if self._estop:
            raise RuntimeError("急停锁着,先复位")
        if not self._fresh():
            raise RuntimeError("链路不通,换不了姿态")
        if mode == "lie" and self._moving():
            raise RuntimeError("还在走,不能直接趴下(先停稳)")
        rc = self._body.stand_up() if mode == "stand" else self._body.lie_down()
        self._note_rc(mode, rc)
        if rc:
            raise RuntimeError(f"{mode}:{rc_text(rc)}")
        self._engaged = True

    @staticmethod
    def _rej(reason: str) -> VelocityResult:
        return VelocityResult(0.0, 0.0, clamped=False, rejected=True, reason=reason)

    async def set_velocity(self, cmd: VelocityCommand) -> VelocityResult:
        if self._body is None:
            _no("set_velocity")
        if not self.allow_motion:
            return self._rej("motion_disabled")
        if not self._fresh():
            return self._rej("link_down")
        if not self._control:
            return self._rej("no_control")
        if self._estop:
            return self._rej("estop")
        if not self._standing():
            return self._rej("not_standing")
        if not all(math.isfinite(v) for v in (cmd.vx, cmd.vy, cmd.wz)):
            return self._rej("non_finite")
        if 0.0 < abs(cmd.vx) < MOVE_RANGE["vx"][0]:
            return self._rej("deadband")

        def lim(v: float, lo: float, hi: float) -> float:
            if abs(v) < lo:
                return 0.0                                 # 厂家下沿以下发 0(报 clamped)
            return max(-hi, min(hi, v))
        vx = lim(cmd.vx, 0.0, self.max_vx)
        vy = lim(cmd.vy, MOVE_RANGE["vy"][0], self.max_vy)
        wz = lim(cmd.wz, MOVE_RANGE["wz"][0], self.max_wz)
        clamped = (vx, vy, wz) != (cmd.vx, cmd.vy, cmd.wz)
        self._cmd = (vx, vy, wz)
        self._deadline = self._mono() + cmd.ttl_ms / 1000.0
        self._engaged = True
        rc = self._send(vx, vy, wz)
        if rc:
            self._cmd = None
            return self._rej(f"sdk:{rc_text(rc)}" if rc > 0 else "link_down")
        return VelocityResult(vx, wz, clamped=clamped, rejected=False)

    # ---------------------------------------------------------------- 停止 / 急停
    async def stop(self) -> None:
        if self._body is None:
            _no("stop")
        self._cmd = None
        if self._fresh() and self._standing() and self._engaged:
            self._send(0.0, 0.0, 0.0)

    async def stopped(self) -> bool:
        if self._body is None:
            _no("stopped")
        return self._fresh() and self._cmd is None and not self._moving()

    async def emergency_stop(self, on: bool) -> None:
        if self._body is None:
            _no("emergency_stop")
        if not on:
            await self.estop_reset()
            return
        self._estop = True
        self._cmd = None
        if self._connected:
            try:
                rc = self._body.passive()                 # 厂家「紧急停止」:阻尼趴下
                self._note_rc("passive", rc)
            except Exception as e:  # noqa: BLE001 —— 锁存照样生效,链路坏了运控 3 秒后自己趴
                self._lose_link(f"passive 出错:{e}")

    async def estop_status(self) -> bool:
        if self._body is None:
            _no("estop_status")
        return self._estop or not self._fresh()            # 不知道按急停算

    async def estop_reset(self) -> None:
        if self._body is None:
            _no("estop_reset")
        self._estop = False                                # 不自己站起来,速度仍为零

    async def soft_estop_confirmed(self) -> bool:
        if self._body is None:
            _no("soft_estop_confirmed")
        return (self._estop and self._fresh() and self._snap is not None
                and self._snap.mode in LYING_MODES)

    # ---------------------------------------------------------------- 传感
    async def odometry(self) -> Odometry:
        if self._body is None:
            _no("odometry")
        s = self._snap
        if s is None:
            return Odometry(stamp_ms=0, frame_id="odom", x=0.0, y=0.0, yaw=0.0, vx=0.0, wz=0.0,
                            valid=False)
        # 上电原点系;厂家读数没有时间戳 → 只能报「读的时刻」(stamp_kind=read)
        return Odometry(stamp_ms=s.wall_ms, frame_id="odom", x=s.pos[0], y=s.pos[1],
                        yaw=s.rpy[2], vx=s.vel[0], wz=s.gyro[2], valid=self._fresh(),
                        stamp_kind="read")

    async def imu(self) -> ImuSample:
        if self._body is None:
            _no("imu")
        s = self._snap
        shock, self._shock = self._shock, 0.0
        if s is None:
            return ImuSample(stamp_ms=0, roll=0.0, pitch=0.0, shock_g=0.0, load=None, valid=False)
        return ImuSample(stamp_ms=s.wall_ms, roll=s.rpy[0], pitch=s.rpy[1], shock_g=shock,
                         load=self._load(), valid=self._fresh())

    def _load(self) -> float | None:
        """腿上承重指数:Abad / Hip / Knee 力矩绝对值之和(轮子 Foot 不算)。"""
        try:
            j = self._body.joints()  # type: ignore[union-attr]
            return sum(abs(t) for g in ("abad", "hip", "knee") for t in j[g]["torque"])
        except Exception:  # noqa: BLE001 —— 读不到就是没有
            return None

    async def joints(self) -> dict[str, Any]:
        if self._body is None:
            _no("joints")
        if not self._fresh():
            raise RuntimeError("链路不通,读不了关节")
        return {"order": "vendor_raw(顺序没核实,见 body.py)", "stamp_ms": self._now_ms(),
                "stamp_kind": "read", **self._body.joints()}

    async def lidar(self) -> Any:
        raise HalUnsupported("D1 Ultra-W 本体没有激光雷达(U08:看上装)")

    async def ultrasonic(self) -> Any:
        raise HalUnsupported("D1 Ultra-W 没有超声")

    async def contacts(self) -> Any:
        raise HalUnsupported("D1 Ultra-W SDK 不给触地")

    async def battery(self) -> Battery:
        if self._body is None:
            _no("battery")
        if self._snap is None or not self._fresh():
            raise RuntimeError("链路不通,读不了电量")
        # 厂家只给 0–100,不给是否在充(U11 没资料)
        return Battery(percent=float(self._snap.battery), charging=False)

    async def faults(self) -> tuple[Fault, ...]:
        if self._body is None:
            _no("faults")
        return tuple(self._faults.values())

    # ---------------------------------------------------------------- 外设 / 媒体
    async def light(self, channel: str, on: bool) -> None:
        raise HalUnsupported("D1 Ultra-W 灯语是运控自己管的(指南 5.2),SDK 不给开关")

    async def strobe(self, channel: str, pattern: str, max_s: float) -> None:
        raise HalUnsupported("D1 Ultra-W 没有上装警灯")

    async def siren(self, on: bool, max_s: float) -> None:
        raise HalUnsupported("D1 Ultra-W 没有警笛")

    async def sound(self, clip_or_tts: str, max_s: float) -> None:
        raise HalUnsupported("D1 Ultra-W SDK 不给喇叭")

    async def spotlight(self, on: bool, max_s: float) -> None:
        raise HalUnsupported("D1 Ultra-W 没有聚光灯")

    async def head(self, pan: float, tilt: float) -> None:
        raise HalUnsupported("D1 Ultra-W 没有云台")

    async def camera_sources(self) -> tuple[str, ...]:
        if self._body is None:
            _no("camera_sources")
        return ("front",)

    async def snapshot(self, source: str) -> bytes:
        raise HalUnsupported("D1 Ultra-W 只给 RTSP 流,不给单张(用 stream_url)")

    async def stream_url(self, source: str) -> str:
        if self._body is None:
            _no("stream_url")
        if source != "front":
            raise HalUnsupported(f"D1 Ultra-W 只有 front 相机,没有 {source!r}")
        return f"rtsp://{self._robot_ip}:8554/test"       # 指南 5.1(厂家缺省,不带口令)

    async def depth(self) -> Any:
        raise HalUnsupported("D1 Ultra-W 没有深度相机")

    async def thermal(self) -> Any:
        raise HalUnsupported("D1 Ultra-W 没有热成像")

    async def audio_session(self) -> Any:
        raise HalUnsupported("D1 Ultra-W SDK 不给音频")

    # ---------------------------------------------------------------- 回充
    async def recharge_start(self) -> None:
        raise HalUnsupported("D1 Ultra-W 回充资料没到(U11)")

    async def recharge_stop(self) -> None:
        raise HalUnsupported("D1 Ultra-W 回充资料没到(U11)")

    async def undock(self) -> None:
        raise HalUnsupported("D1 Ultra-W 回充资料没到(U11)")

    async def recharge_status(self) -> str:
        raise HalUnsupported("D1 Ultra-W 回充资料没到(U11)")
