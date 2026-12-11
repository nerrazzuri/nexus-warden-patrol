"""D1 Ultra-W 机身:厂家 SDK(ZSL-1W,``mc_sdk_zsl_1w_py``)外面薄薄包一层,再加一个测试用的假机身。

HAL(:mod:`nexwar_adapter_d1ultra.hal`)只认 :class:`UltraBody` 这几个方法:真机用 :class:`SdkBody`,
测试和台式机用 :class:`FakeBody`。这一层**不做策略**(不截速度、不管控制权),只把厂家接口原样搬出来;
越过厂家范围的数直接抛错(上面 HAL 负责不传这种数)。

厂家资料(``智元四足机器人D1 Ultra-W SDK开发指南V2.0.7_20260717.pdf``,SDK 包 V2.0.7,登记在
``received.jsonl``):

- Ultra-W 是**轮足**:每条腿 4 个关节(Abad / Hip / Knee / Foot),Foot 是轮子(URDF 里连续转动)。
- ``move(vx, vy, yaw_rate)``:vx 0.05–3.7、vy 0.1–1.0、yaw 0.1–3.0(m/s、rad/s),**不动发 0**,
  只在站着时有效(指南 4.1.6)。``crawl`` / ``climb`` 是另外两种步态(本适配器不用)。
- ``getCurrentCtrlmode``:0 阻尼、1 站立、10 趴下后电机自由、18 移动、21 动作、51 趴下(4.1.21)。
- 状态 50 Hz(highlevel);控制命令最多 500 Hz,一般 20–50 Hz 就稳(FAQ 6.6 / 6.7;4.1 开头那句
  「要以 500 Hz 发送」跟 FAQ 不一致,以 FAQ 为准,真机再核)。
- 运控 **3 秒收不到 SDK 数据 → 自己进阻尼趴下**(FAQ 6.9);SDK 优先级高于手柄,不能同时切(6.11)。
- 所有读数**都不带时间戳、没有序号**(跟 D1 Max 同一个老问题;只能记「读的时刻」)。
- 关节顺序:高层指南写「右前、左前、右后、左后」;SDK 里 ``zsl-1/lowlevel.h`` 两个版本一个写
  FL,FR,RL,RR、一个写 FR,FL,RR,RL —— **没核实**,本层原样给出,不重排。
- 机器人地址:无线 192.168.234.1,有线 192.168.168.168;端口跟机器人上 ``sdk_config.yaml`` 的
  ``target_port`` 一致(厂家示例 43988)。
"""
from __future__ import annotations

import math
import os
import platform
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Protocol

SDK_MODULE = "mc_sdk_zsl_1w_py"
SDK_VARIANT = "zsl-1w"
#: 厂家指南版本(资料登记里那份)
SDK_DOC_VERSION = "V2.0.7"
ROBOT_IP_WIFI = "192.168.234.1"
ROBOT_IP_WIRED = "192.168.168.168"
DEFAULT_PORT = 43988

#: ``getCurrentCtrlmode`` 的值(指南 4.1.21)。
MODE_DAMPING = 0
MODE_STAND = 1
MODE_FREE = 10
MODE_MOVE = 18
MODE_ACTION = 21
MODE_LIE = 51
#: 算「站着」的模式(能收 ``move``)。
STANDING_MODES = frozenset({MODE_STAND, MODE_MOVE, MODE_ACTION})
#: 算「趴着」的模式。
LYING_MODES = frozenset({MODE_DAMPING, MODE_FREE, MODE_LIE})

#: ``move`` 各分量厂家范围(指南 4.1.6,Ultra-W):(下沿, 上沿)。0 是「不动」,另算。
MOVE_RANGE = {"vx": (0.05, 3.7), "vy": (0.1, 1.0), "wz": (0.1, 3.0)}

#: SDK 返回码(指南 4.1)。
RC_TEXT = {
    0: "正常",
    0x3007: "状态机切换失败",
    0x3009: "电机角度超限",
    0x3010: "电机失能",
    0x3011: "电机故障",
    0x3012: "电机数据丢失",
    0x3013: "速度命令过大",
}
#: 这些码说明电机有问题(不是简单的「状态不对」):HAL 记成致命故障。
RC_FATAL = frozenset({0x3009, 0x3010, 0x3011, 0x3012})
JOINT_GROUPS = ("abad", "hip", "knee", "foot")


def rc_text(rc: int) -> str:
    return f"0x{rc:04x} {RC_TEXT.get(rc, '未知错误')}"


def check_move(vx: float, vy: float, wz: float) -> None:
    """厂家范围检查:每个分量要么是 0,要么在 [下沿, 上沿] 里;不是有限数也不行。
    不合格抛 ValueError。"""
    for name, v in (("vx", vx), ("vy", vy), ("wz", wz)):
        lo, hi = MOVE_RANGE[name]
        if not math.isfinite(v) or (v != 0.0 and not lo <= abs(v) <= hi):
            raise ValueError(f"move {name}={v!r} 不在厂家范围(0 或 {lo}–{hi})")


class UltraBody(Protocol):
    def connect(self) -> None: ...
    def connected(self) -> bool: ...
    def stand_up(self) -> int: ...
    def lie_down(self) -> int: ...
    def passive(self) -> int: ...
    def move(self, vx: float, vy: float, wz: float) -> int: ...
    def mode(self) -> int: ...
    def position(self) -> tuple[float, float, float]: ...
    def rpy(self) -> tuple[float, float, float]: ...
    def body_velocity(self) -> tuple[float, float, float]: ...
    def gyro(self) -> tuple[float, float, float]: ...
    def acc(self) -> tuple[float, float, float]: ...
    def battery(self) -> int: ...
    def joints(self) -> dict[str, dict[str, tuple[float, ...]]]: ...


def sdk_lib_dir(explicit: str | os.PathLike[str] | None = None) -> Path:
    """厂家 Python 扩展在哪:给了就用给的;不然 ``NEXWAR_D1ULTRA_SDK``(指到 ``lib/zsl-1w/<arch>``);
    再不然装机目录 ``/opt/nexwar_d1ultra/sdk``。**不去找 D1 Edu / D1 Max 的 SDK**
    (同一个库文件也不借)。"""
    if explicit:
        return Path(explicit)
    env = os.environ.get("NEXWAR_D1ULTRA_SDK")
    if env:
        return Path(env)
    arch = platform.machine().replace("amd64", "x86_64").replace("arm64", "aarch64")
    d = Path("/opt/nexwar_d1ultra/sdk") / "lib" / SDK_VARIANT / arch
    if d.is_dir():
        return d
    raise FileNotFoundError(f"找不到厂家 SDK(lib/{SDK_VARIANT}/<arch>);设 NEXWAR_D1ULTRA_SDK")


def load_sdk(lib_dir: str | os.PathLike[str] | None = None) -> ModuleType:
    """只导入厂家扩展,**不连机器人**(测试用它核对方法名)。"""
    d = str(sdk_lib_dir(lib_dir))
    if d not in sys.path:
        sys.path.insert(0, d)
    import importlib
    return importlib.import_module(SDK_MODULE)


#: HAL 要用到的厂家方法(导入后逐个核对,缺一个就不连)。
SDK_METHODS = ("initRobot", "checkConnect", "standUp", "lieDown", "passive", "move",
               "getCurrentCtrlmode", "getPosition", "getRPY", "getBodyVelocity", "getBodyGyro",
               "getBodyAcc", "getBatteryPower",
               *(f"getLeg{g.capitalize()}Joint{s}" for g in JOINT_GROUPS
                 for s in ("", "Vel", "Torque")))


def _vec(v: object, n: int) -> tuple[float, ...]:
    vals = [float(x) for x in list(v)[:n]]  # type: ignore[call-overload]
    if len(vals) != n:
        raise ValueError(f"厂家读数要 {n} 个数,给了 {len(vals)} 个")
    return tuple(vals)


class SdkBody:
    """真机:厂家 ``HighLevel``。``local_ip`` 是我们这台电脑在机器人网段的地址(要跟机器人上
    ``sdk_config.yaml`` 的 ``target_ip`` 一致),``local_port`` 同那里的 ``target_port``。"""

    def __init__(self, local_ip: str, local_port: int = DEFAULT_PORT,
                 robot_ip: str = ROBOT_IP_WIFI, lib_dir: str | None = None) -> None:
        self.local_ip, self.local_port, self.robot_ip = local_ip, local_port, robot_ip
        self.lib_dir = lib_dir
        self._app = None
        self._lock = threading.Lock()   # 厂家说线程安全(FAQ 6.8),这里还是串一下

    def connect(self) -> None:
        if self._app is not None:
            return                      # 幂等:不重复 initRobot
        mod = load_sdk(self.lib_dir)
        app = mod.HighLevel()
        miss = [m for m in SDK_METHODS if not hasattr(app, m)]
        if miss:
            raise RuntimeError(f"厂家 SDK 缺方法 {miss}:版本不对?"
                               f"(要 {SDK_VARIANT} {SDK_DOC_VERSION})")
        app.initRobot(self.local_ip, self.local_port, self.robot_ip)
        self._app = app

    def _call(self, name: str, *args: float):  # type: ignore[no-untyped-def]
        if self._app is None:
            raise RuntimeError("SDK 还没连")
        with self._lock:
            return getattr(self._app, name)(*args)

    def connected(self) -> bool:
        try:
            return bool(self._call("checkConnect"))
        except RuntimeError:
            return False

    def stand_up(self) -> int:
        return int(self._call("standUp"))

    def lie_down(self) -> int:
        return int(self._call("lieDown"))

    def passive(self) -> int:
        return int(self._call("passive"))

    def move(self, vx: float, vy: float, wz: float) -> int:
        check_move(vx, vy, wz)
        return int(self._call("move", vx, vy, wz))

    def mode(self) -> int:
        return int(self._call("getCurrentCtrlmode"))

    def position(self) -> tuple[float, float, float]:
        return _vec(self._call("getPosition"), 3)  # type: ignore[return-value]

    def rpy(self) -> tuple[float, float, float]:
        return _vec(self._call("getRPY"), 3)  # type: ignore[return-value]

    def body_velocity(self) -> tuple[float, float, float]:
        return _vec(self._call("getBodyVelocity"), 3)  # type: ignore[return-value]

    def gyro(self) -> tuple[float, float, float]:
        return _vec(self._call("getBodyGyro"), 3)  # type: ignore[return-value]

    def acc(self) -> tuple[float, float, float]:
        return _vec(self._call("getBodyAcc"), 3)  # type: ignore[return-value]

    def battery(self) -> int:
        return int(self._call("getBatteryPower"))

    def joints(self) -> dict[str, dict[str, tuple[float, ...]]]:
        out: dict[str, dict[str, tuple[float, ...]]] = {}
        for g in JOINT_GROUPS:
            G = g.capitalize()
            out[g] = {"pos": _vec(self._call(f"getLeg{G}Joint"), 4),
                      "vel": _vec(self._call(f"getLeg{G}JointVel"), 4),
                      "torque": _vec(self._call(f"getLeg{G}JointTorque"), 4)}
        return out


class FakeBody:
    """假机身:按厂家状态机走(站起 / 趴下有过程,走着不能直接切),按收到的 ``move`` 积分出里程。
    钟是注入的(``clock`` 秒),测试里自己推。"""

    def __init__(self, clock: Callable[[], float], *, transition_s: float = 0.5,
                 battery: int = 80) -> None:
        self._clock = clock
        self.transition_s = transition_s
        self._battery = battery
        self.link = True
        self.mode_now = MODE_LIE
        self._target: tuple[float, int] | None = None
        self.x = self.y = self.yaw = 0.0
        self.cmd = (0.0, 0.0, 0.0)
        self._t = clock()
        self._last_rx = clock()
        #: 收到的每条 ``move``(测试看发了什么、发了多勤)
        self.moves: list[tuple[float, float, float, float]] = []
        self.calls: list[str] = []
        #: 注入:下一次这个调用回这个码
        self.rc_next: dict[str, int] = {}
        self.acc_now = (0.0, 0.0, 9.80665)
        self.torque = 1.0
        self.inited = 0

    def _tick(self) -> None:
        now = self._clock()
        dt, self._t = now - self._t, now
        if self._target is not None and now >= self._target[0]:
            self.mode_now, self._target = self._target[1], None
        if self.mode_now in STANDING_MODES and now - self._last_rx > 3.0:
            self.mode_now, self.cmd = MODE_DAMPING, (0.0, 0.0, 0.0)   # FAQ 6.9:3 秒没数据就趴
        if self.mode_now in STANDING_MODES:
            vx, vy, wz = self.cmd
            self.yaw = math.atan2(math.sin(self.yaw + wz * dt), math.cos(self.yaw + wz * dt))
            self.x += (vx * math.cos(self.yaw) - vy * math.sin(self.yaw)) * dt
            self.y += (vx * math.sin(self.yaw) + vy * math.cos(self.yaw)) * dt
            if self.cmd != (0.0, 0.0, 0.0):
                self.mode_now = MODE_MOVE
            elif self.mode_now == MODE_MOVE:
                self.mode_now = MODE_STAND
        else:
            self.cmd = (0.0, 0.0, 0.0)

    def _rc(self, name: str) -> int | None:
        if not self.link:
            return 0x3012
        return self.rc_next.pop(name, None)

    def connect(self) -> None:
        self.inited += 1
        self.calls.append("connect")

    def connected(self) -> bool:
        return self.link

    def _go(self, name: str, mode: int, allowed: frozenset[int] | None) -> int:
        self.calls.append(name)
        self._tick()
        rc = self._rc(name)
        if rc is not None:
            return rc
        self._last_rx = self._clock()
        if allowed is not None and self.mode_now not in allowed:
            return 0x3007
        if self.cmd != (0.0, 0.0, 0.0) and mode != MODE_DAMPING:
            return 0x3007                        # 走着不能直接切
        self._target = (self._clock() + self.transition_s, mode)
        return 0

    def stand_up(self) -> int:
        return self._go("stand_up", MODE_STAND, LYING_MODES | {MODE_STAND})

    def lie_down(self) -> int:
        return self._go("lie_down", MODE_LIE, STANDING_MODES)

    def passive(self) -> int:
        self.cmd = (0.0, 0.0, 0.0)
        return self._go("passive", MODE_DAMPING, None)

    def move(self, vx: float, vy: float, wz: float) -> int:
        check_move(vx, vy, wz)
        self._tick()
        self.moves.append((self._clock(), vx, vy, wz))
        rc = self._rc("move")
        if rc is not None:
            return rc
        self._last_rx = self._clock()
        if self.mode_now not in STANDING_MODES:
            return 0x3007
        self.cmd = (vx, vy, wz)
        return 0

    def _read(self) -> None:
        if not self.link:
            raise RuntimeError("假机身:链路断了")
        self._tick()

    def mode(self) -> int:
        self._read()
        return self.mode_now

    def position(self) -> tuple[float, float, float]:
        self._read()
        return (self.x, self.y, 0.0)

    def rpy(self) -> tuple[float, float, float]:
        self._read()
        return (0.0, 0.0, self.yaw)

    def body_velocity(self) -> tuple[float, float, float]:
        self._read()
        return (self.cmd[0], self.cmd[1], 0.0)

    def gyro(self) -> tuple[float, float, float]:
        self._read()
        return (0.0, 0.0, self.cmd[2])

    def acc(self) -> tuple[float, float, float]:
        self._read()
        return self.acc_now

    def battery(self) -> int:
        self._read()
        return self._battery

    def joints(self) -> dict[str, dict[str, tuple[float, ...]]]:
        self._read()
        z = (0.0,) * 4
        return {g: {"pos": z, "vel": z, "torque": (self.torque,) * 4} for g in JOINT_GROUPS}
