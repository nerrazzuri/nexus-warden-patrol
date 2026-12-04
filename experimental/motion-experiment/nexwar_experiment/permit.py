"""受控运动实验许可(定位架构 V0.2.1 §6.1;实施 Phase 5)。

**独立构建,不进生产包**(见 README.md)。在生产的许可层上加限制,不放松生产层的任何一条检查,
只有一处不同:误差界可以是 ``provisional``(还没标定,标定本身就要靠这些实验)。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from nexwar_agent.motion_permit import ErrorBound, MotionArbiter, PermitIssuer
from nexwar_agent.safety_margin import Caps


def _pos(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


@dataclass(frozen=True)
class ExperimentLimits:
    """一次实验的上限:平移速度、转向角速度、累计走的距离、持续时间。都要是有限正数、不过硬上限。"""

    max_speed_mps: float
    max_yaw_rate_rps: float
    max_distance_m: float
    max_duration_s: float

    def __post_init__(self) -> None:
        for k in ("max_speed_mps", "max_yaw_rate_rps", "max_distance_m", "max_duration_s"):
            v = getattr(self, k)
            if not _pos(v):
                raise ValueError(f"实验上限 {k} 要是有限正数:{v!r}")
            ceil = getattr(HARD_CEILING, k, None) if "HARD_CEILING" in globals() else None
            if ceil is not None and v > ceil:
                raise ValueError(f"实验上限 {k} = {v} 超过硬上限 {ceil}")


#: 硬上限(写死在代码里,改要过评审)。**暂定**:慢走、慢转、小范围、短时间。
HARD_CEILING = ExperimentLimits(max_speed_mps=0.5, max_yaw_rate_rps=0.6, max_distance_m=30.0,
                                max_duration_s=900.0)


@dataclass(frozen=True)
class Supervision:
    """现场负责人(只记角色或工号,不记姓名)与有效期(本机单调钟上的截止时刻)。"""

    supervisor: str
    expires_at: float
    note: str = ""

    def __post_init__(self) -> None:
        if not self.supervisor.strip():
            raise ValueError("要写现场负责人")
        if not (isinstance(self.expires_at, (int, float)) and math.isfinite(self.expires_at)):
            raise ValueError("监督有效期要是有限数")


class ExperimentArbiter(MotionArbiter):
    """生产仲裁的每一条照查,再加:监督没过期、时长、累计距离、急停、独立停车保护、实验速度上限。
    遥控、零速不归实验管(照生产)。"""

    def __init__(self, monotonic: Callable[[], float], limits: ExperimentLimits,
                 supervision: Supervision, *, estop_ok: Callable[[], str],
                 stop_guard_ok: Callable[[], str], distance_m: Callable[[], float]) -> None:
        super().__init__(monotonic)
        self.limits = limits
        self.supervision = supervision
        self._estop_ok = estop_ok
        self._stop_guard_ok = stop_guard_ok
        self._distance = distance_m
        self._t0 = monotonic()
        self._d0 = distance_m()

    def experiment_why(self) -> str:
        now = self._mono()
        if now >= self.supervision.expires_at:
            return "实验许可:现场监督过期了"
        if now - self._t0 >= self.limits.max_duration_s:
            return f"实验许可:到时长上限 {self.limits.max_duration_s:g} s"
        d = self._distance() - self._d0
        if not math.isfinite(d) or d >= self.limits.max_distance_m:
            return f"实验许可:累计走了 {d:.1f} m,到上限 {self.limits.max_distance_m:g} m"
        why = self._estop_ok()
        if why:
            return f"实验许可:急停不正常({why})"
        why = self._stop_guard_ok()
        if why:
            return f"实验许可:独立停车保护不在({why})"
        return ""

    def check(self, cmd: Any, map_ref: tuple[str, str] | None) -> tuple[str, str]:
        code, why = super().check(cmd, map_ref)
        if code:
            return code, why
        if getattr(cmd, "origin", "nav") == "teleop" or not (cmd.vx or cmd.vy or cmd.wz):
            return "", ""
        why = self.experiment_why()
        if why:
            self.moving = False
            return "no_permit", why
        if math.hypot(cmd.vx, cmd.vy) > self.limits.max_speed_mps + 1e-9:
            self.moving = False
            return "permit_speed", f"实验许可:速度超过 {self.limits.max_speed_mps:g} m/s"
        if abs(cmd.wz) > self.limits.max_yaw_rate_rps + 1e-9:
            self.moving = False
            return "permit_turn", f"实验许可:转向超过 {self.limits.max_yaw_rate_rps:g} rad/s"
        return "", ""


class ExperimentIssuer(PermitIssuer):
    """生产签发条件照查;误差界 provisional 也签(unknown 不签),上限按实验上限。"""

    def __init__(self, anchor: Any, arbiter: ExperimentArbiter,
                 monotonic: Callable[[], float], **kw: Any) -> None:
        super().__init__(anchor, arbiter, monotonic, **kw)
        self.limits = arbiter.limits

    def _bound_why(self, b: ErrorBound) -> str:
        if b.source == "unknown":
            return "定位误差界不知道(没有有限的 σ):实验许可也不签"
        return ""

    def _caps_for(self, b: ErrorBound, space: Any = None) -> Caps:
        why = self.arbiter.experiment_why()  # type: ignore[attr-defined]
        if why:
            return Caps(why=why)
        # 评审 P5-I1:实验也要有新鲜的近场空间证据(参数没标定,停车距离算不准;至少看得见四周)
        if space is None:
            return Caps(why="没有近场空间证据(两侧、前后空距):实验许可也不签")
        if self._mono() - space.at > 0.5:
            return Caps(why="近场空间证据过期:实验许可也不签")
        return Caps(speed_mps=self.limits.max_speed_mps,
                    yaw_rate_rps=self.limits.max_yaw_rate_rps)


def install(rt: Any, limits: ExperimentLimits, supervision: Supervision, *,
            estop_ok: Callable[[], str], stop_guard_ok: Callable[[], str],
            distance_m: Callable[[], float], monotonic: Callable[[], float]) -> None:
    """把一个**还没开始跑**的代理运行时换成实验许可(只给实验启动器用)。已经切进来的会话号照接
    (仿真的里程定位源构造时就切了;启动器冒烟测出来的),许可、在动、撤销没确认的一律不装。"""
    old_arb = rt.arbiter
    if old_arb.permit is not None or old_arb.moving or old_arb.stop_pending:
        raise RuntimeError("运行时已经有许可了(或在动、撤销后没确认停):实验许可要在起来之前装")
    arb = ExperimentArbiter(monotonic, limits, supervision, estop_ok=estop_ok,
                            stop_guard_ok=stop_guard_ok, distance_m=distance_m)
    arb._floor = old_arb._floor
    if old_arb.session is not None:
        arb.switch(old_arb.session)
    arb.teleop_check = old_arb.teleop_check
    old = rt.permits
    rt.arbiter = arb
    # 评审 P5-I1、P5-I5:空间证据、导航回执照生产那一份接过来(漏了 = 实验许可永远没有空间证据)
    rt.permits = ExperimentIssuer(rt._anchor_now, arb, monotonic,
                                  degraded_mps=old.degraded_mps, space=old.space)
    rt.permits.nav_ack = old.nav_ack
