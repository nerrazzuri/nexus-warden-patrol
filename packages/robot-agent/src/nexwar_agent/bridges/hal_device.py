"""``HalDeviceBackend``:RobotHAL → DeviceBackend。引擎问它电量、急停、控制权;
灯与云台在 HAL 报没有时变成记日志的空操作(任务动作不该因为这台狗没灯而中止);
拍照不归它(媒体走 ``MediaSource``),``take_photo`` 抛 ``MediaError``;
``stand/lie/walk`` 是 SDK 级动作,桥不做;``halt`` = ``hal.stop()``。

``step(dt)``:控制权由有变无 → ``ControlLostEvent``;电量跨过一个整数百分点或充电状态变了
→ ``BatteryEvent``(引擎的低电返航/中止靠它;跨整数格就发,所以 15%/20% 这类门槛一跨过就到);
HAL 报的致命故障**新出现** → ``FaultEvent(fatal=True)``(SF4:引擎规则表 fatal → ABORT,原来
没人发;哪条算致命由 HAL 定。故障报站点的 ``robot_fault`` 那一路在运行时里,不动)。
不每拍发:引擎暂停期间每条事件都落一笔 ``paused_event``,每拍一条会把归档刷成流水账。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable

from nexwar_contract.hal import HalUnsupported, RobotHAL
from nexwar_patrol.backends.base import (
    BatteryEvent,
    ControlLostEvent,
    DeviceBackend,
    DeviceBackendError,
    FaultEvent,
    Frame,
    MediaError,
    OverheatEvent,
)

log = logging.getLogger(__name__)

#: SF4 持续故障联锁:HAL 故障状态最近一次读成功距今超过这么久(毫秒)就算「不明」—— 不签运动许可、
#: 不接新任务(读不到不能当成健康)。每拍(0.1 s)读一次;**暂定**,未标定。
FAULT_STALE_MS = 1000


class HalDeviceBackend(DeviceBackend):
    def __init__(self, hal: RobotHAL, *, now_ms: Callable[[], int]) -> None:
        super().__init__()
        self._hal = hal
        self._now = now_ms
        self._had_control = False
        self._light_warned = self._gimbal_warned = False
        self._connected = False
        self._last_battery: tuple[int, bool] | None = None
        #: SF4:上一拍看见的致命故障(码, 文字);新出现的才发 ``FaultEvent``
        #: (故障帧是状态,厂商一直重推)。
        self._fatal: frozenset[tuple[str, str]] = frozenset()
        self._faults_error = ""
        #: SF4 持续故障:最近一次读成功的时刻(ms,本桥的钟);None = 连上以后还没读到过
        self._faults_ok_ms: int | None = None
        #: HAL 抛了 ``HalUnsupported``,**而且**能力里声明了 ``faults="none"``(这个机型的单独契约):
        #: 按「没有故障接口」处理。没声明就抛 ``HalUnsupported`` 的,当读不到(不明,不放行)。
        self._faults_unsupported = False
        #: 上装主控板过热级别(W46):运行时接上 ``() -> (级别, 原因)``;变了发 :class:`OverheatEvent`。
        self.overheat: Callable[[], tuple[str, str]] | None = None
        self._last_heat: str | None = None

    @property
    def connected(self) -> bool:
        """老 HTTP 面(``_StateHub._build``)读它画绿灯;SidecarDeviceBackend 也有。"""
        return self._connected

    async def connect(self) -> None:
        await self._hal.connect()
        self._connected = True
        # SF4:重新连上 = 故障状态重新核(读到之前算「不明」);上一条链路上看到的致命故障不清掉
        self._faults_ok_ms = None

    async def close(self) -> None:
        await self._hal.close()
        self._connected = False
        self._had_control = False

    async def acquire_control(self) -> None:
        await self._hal.acquire_control()
        self._had_control = True

    async def release_control(self) -> None:
        await self._hal.release_control()
        self._had_control = False

    async def has_control(self) -> bool:
        return (await self._hal.control_status()).held

    async def stand(self) -> None:
        raise DeviceBackendError("HAL 桥不做站立:那是 SDK 级动作,归 adapter-d1max")

    async def lie(self) -> None:
        raise DeviceBackendError("HAL 桥不做趴下:那是 SDK 级动作,归 adapter-d1max")

    async def walk(self, seconds: float, forward: float, lateral: float = 0.0,
                   yaw: float = 0.0) -> None:
        raise DeviceBackendError("HAL 桥不做定时行走:导航走 NavBackend")

    async def halt(self) -> None:
        await self._hal.stop()

    async def emergency_stop(self, on: bool = True) -> None:
        await self._hal.emergency_stop(on)

    async def set_light(self, on: bool, side: str = "front") -> None:
        """``side``:``front``(缺省)、``back``、``both``(真机 11-20:后灯原来关不了)。"""
        log.info("本体灯 %s %s", side, "开" if on else "关")    # 现场对得上旁路有没有收到
        try:
            await self._hal.light(side, on)
        except HalUnsupported:
            if not self._light_warned:
                log.info("这台机器没有灯,set_light 按空操作处理(只提示这一次)")
                self._light_warned = True

    async def set_gimbal(self, pitch: float, yaw: float) -> None:
        try:
            await self._hal.head(yaw, pitch)
        except HalUnsupported:
            if not self._gimbal_warned:
                log.info("这台机器没有云台,set_gimbal 按空操作处理(只提示这一次)")
                self._gimbal_warned = True

    async def take_photo(self) -> Frame:
        raise MediaError("拍照不走设备桥,走 MediaSource")

    async def battery(self) -> float:
        return (await self._hal.battery()).percent

    async def emergency(self) -> bool:
        return await self._hal.estop_status()

    async def step(self, dt_s: float) -> None:
        """每拍:控制权丢失事件、电量事件、致命故障事件。"""
        held = (await self._hal.control_status()).held
        if self._had_control and not held:
            self.emit(ControlLostEvent(reason="HAL 报控制权不在手里"))
        self._had_control = held
        b = await self._hal.battery()
        key = (math.floor(b.percent), bool(b.charging))
        if key != self._last_battery:
            self._last_battery = key
            self.emit(BatteryEvent(percent=b.percent, charging=b.charging))
        if self.overheat is not None:
            level, why = self.overheat()
            if level != self._last_heat:
                self._last_heat = level
                self.emit(OverheatEvent(level=level, reason=why))
        await self._watch_fatal()

    async def _watch_fatal(self) -> None:
        """SF4:HAL 报的致命故障里有上一拍没有的 → 一条 ``FaultEvent(fatal=True)``。
        读不到这一拍不判(读控制权、电量出错照旧往上抛,这一路不能把它们一起拖垮)。"""
        try:
            now = frozenset((str(f.code), str(f.text)) for f in await self._hal.faults() if f.fatal)
        except HalUnsupported as exc:
            if self.fault_contract() == "none":
                self._faults_unsupported = True
                return
            why = f"HAL 说不支持故障接口({exc}),可能力里没声明 faults=none"
            if why != self._faults_error:
                self._faults_error = why
                log.warning("%s:按故障状态不明处理", why)
            return
        except Exception as exc:  # noqa: BLE001 - 读不到就不判,同运行时 _watch_faults
            why = f"{type(exc).__name__}: {exc}"
            if why != self._faults_error:                 # 同一个毛病只记一次
                self._faults_error = why
                log.warning("读 HAL 故障失败,这一拍不判致命故障: %s", why)
            return
        if self.fault_contract() in ("fresh", "snapshot"):
            # 读成功不等于厂商数据新鲜(阶段 4):来源不新鲜就当这一拍没读到 —— 已有的致命照样挂着
            stale = self._source_stale()
            if stale:
                why = f"故障来源不新鲜:{stale}"
                if why != self._faults_error:
                    self._faults_error = why
                    log.warning("%s,这一拍不算读到故障状态", why)
                if now - self._fatal:                     # 新的致命照样发(宁可多停)
                    new = now - self._fatal
                    self._fatal |= now
                    self.emit(FaultEvent(items=tuple(f"{c}: {t}" if t else c
                                                     for c, t in sorted(new)), fatal=True))
                return
        self._faults_error = ""
        self._faults_ok_ms = self._now()
        new = now - self._fatal
        self._fatal = now
        if new:
            items = tuple(f"{c}: {t}" if t else c for c, t in sorted(new))
            self.emit(FaultEvent(items=items, fatal=True))

    async def refresh_faults(self) -> None:
        """SF4:现在就读一次 HAL 故障(起飞前检查在状态不明时用:重启、重连之后主动重新核,
        不等下一拍)。读到新的致命故障照样发 ``FaultEvent``;读不到就保持不明。"""
        await self._watch_fatal()

    def _source_stale(self) -> str:
        fn = getattr(self._hal, "fault_source_stale", None)
        if not callable(fn):
            return "HAL 声明 faults=fresh/snapshot 却没有 fault_source_stale()"
        try:
            return str(fn() or "")
        except Exception as exc:  # noqa: BLE001 - 判不了新鲜 = 不新鲜
            return f"{type(exc).__name__}: {exc}"

    def fault_contract(self) -> str:
        """HAL 能力里声明的故障接口契约(``fresh`` / ``none`` / ``""`` 没声明)。"""
        caps = getattr(self._hal, "hal_capabilities", None)
        try:
            return str(getattr(caps(), "faults", "") or "") if callable(caps) else ""
        except Exception:  # noqa: BLE001 - 读不到能力 = 没声明
            return ""

    def fault_state(self) -> tuple[str, str]:
        """SF4 持续故障联锁:``(种类, 说明)``。

        - ``("fatal", "码: 文字; …")``:最后一次读到的致命故障还在(之后读不到也按致命,不当成好了);
        - ``("unknown", 原因)``:连上以后还没读到过,或者超过 :data:`FAULT_STALE_MS` 没读到;
        - ``("", "")``:读到了、没有致命故障;能力里声明 ``faults="none"`` 的机型也是这个。

        SF4 阶段 4:HAL 能力里没声明故障接口契约(``faults`` 为空,老适配器)→ 不明。只有声明了
        ``fresh`` 的(来源不新鲜就抛错),「读成功、没故障」才算健康;每拍读成功不等于厂商数据新鲜。
        """
        if self._fatal:
            return "fatal", "; ".join(f"{c}: {t}" if t else c for c, t in sorted(self._fatal))
        contract = self.fault_contract()
        if contract == "none" and self._faults_unsupported:
            return "", ""
        if not contract:
            return "unknown", "HAL 没声明故障接口契约(faults),不当成健康"
        err = f"(最近一次出错:{self._faults_error})" if self._faults_error else ""
        if self._faults_ok_ms is None:
            return "unknown", f"还没读到 HAL 故障状态{err}"
        age = self._now() - self._faults_ok_ms
        if age > FAULT_STALE_MS:
            return "unknown", f"{age / 1000:.1f} s 没读到 HAL 故障状态{err}"
        return "", ""
