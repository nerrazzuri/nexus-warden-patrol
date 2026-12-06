"""运动许可与最终指令仲裁(定位架构 V0.2.1 §1、§4.2a、§4.3、§6;实施 Phase 3)。

三个问题分开答(§0):定位可信 ≠ 允许运动。这里是第三层:

- :class:`PermitIssuer`(运动许可管理):每拍看定位状态、**误差界来源**、会话,签发带有效期的
  :class:`Permit`;条件不满足就不签、并撤回手里的许可。
- :class:`MotionArbiter`(最终指令仲裁):每条**自主**速度命令发出前查许可(会话、地图、序号、有效期、
  模式、速度)和独立撤销;任一不过 → 零速。装在 ``hal.set_velocity`` 那唯一一道闸上
  (``AgentRuntime._guard_velocity``),谁拿着这个 HAL 都绕不过去。

**生产误差界只认 ``calibrated``**(§6.1,T22):本模块只有一个生产实现 :class:`Uncalibrated` ——
还没有标定过的误差界(Phase 6 拿现场数据标定),它对 σ 只能给 ``provisional``,所以
**生产自主运动默认不许动**。
这是预期行为,不是缺陷;**不是配置开关**:没有哪个参数能让 provisional 签出生产许可。测试换误差界来源
用构造参数(依赖注入,tests/conftest.py 里那一份测试替身),生产代码里没有绕过的路。

受控运动实验许可(§6.1「实验许可」,构建级、不进生产包)**本阶段不做**:没有它,任何非生产运动也走不了
生产许可。

命令来源(:data:`ORIGINS`):

- ``nav``(默认):按地图位姿算出来的导航命令。要带算它时用的定位会话号 ``session``,跟许可、仲裁器
  当前会话都对得上才放 —— 新会话不执行旧会话的路径和指令(§4.2a)。**没标来源的命令按 nav 算**,
  不带会话就拒(默认拒绝)。
- ``relative``:跟人、保持距离 —— 这一拍按相对观测算的,不沿用旧路径;照样要有效许可,还要带当前
  会话号和观测有多旧(``obs_age_ms`` ≤ :data:`RELATIVE_OBS_MAX_MS`,P3-I2)。
- ``teleop``:人遥控(有自己的帧有效期、松手就停)。不要定位许可,但要带**正在跑的遥控会话的租约**
  (``lease``,运行时核:当前任务就是那个遥控、还在跑)—— 自主任务标成 teleop 冒充不了(P3-I2)。
  受力锁、急停、限速照旧管。

零速命令永远放行(停车不需要许可)。

时钟(§4.3、I02):许可的截止时间是**签发方的单调时钟上的绝对时刻**(同一进程、同一个单调钟),
仲裁器再跟「收到时刻 + TTL」取更早;延迟到达的、序号合法但已过截止的许可都不收。不用墙上时间。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger(__name__)

#: 许可有效期(秒)。**暂定**(§6.4「短」):每拍(0.1 s)续一次,健康管理卡住 0.5 s 就失效。
PERMIT_TTL_S = 0.5
#: P3-I3:撤销后等运控确认停下最多这么久(秒),过了再叫一次停、记错误(**暂定**,I01 真机实测定)。
STOP_CONFIRM_S = 2.0
#: Phase 6(评审 P5-I5):撤销后的停车确认 —— 这一次的叫停**下发之后**,运控连续这么久都说「停了」才算
#: (秒,暂定;防在途命令还没落地时就被一次「停着」确认掉)。
STOP_SETTLE_S = 0.2
#: V0.2.1 §7.5 ``T_RESUME_HOLD``(Phase 4):**恢复**提交后(任务进行中定位丢了、又核回来),先保持可信
#: 这么久(秒)再签许可 —— 任务不马上续,由许可决定(**暂定**,未标定)。
#: 空闲时(没任务、没在动)的新会话不卡。
T_RESUME_HOLD_S = 3.0
#: Phase 6(设计 §6.2「降级时不进窄道」):空间证据里一侧空距小于这个就算窄道(米,暂定;
#: 窄道标准每侧 ≥ 0.2 m 必须能过,见 docs 窄道标准)。
NARROW_SIDE_M = 0.4
#: 命令来源。
ORIGINS = ("nav", "relative", "teleop")
#: 误差界来源三态(§6.1)。
BOUND_SOURCES = ("unknown", "provisional", "calibrated")
#: 仲裁拒绝的原因码(``VelocityResult.reason``;导航桥据此写任务失败原因)。
REJECT_CODES = ("no_permit", "permit_revoked", "permit_expired", "permit_session",
                "permit_map", "permit_speed", "permit_origin", "permit_turn", "permit_value",
                "permit_lease", "permit_obs")
#: P3-I2:跟人、保持距离(``relative``)按的观测最多这么旧(毫秒;**暂定**,感知帧率实测定)。
RELATIVE_OBS_MAX_MS = 1000


@dataclass(frozen=True)
class ErrorBound:
    """定位误差界(§6.1)。``source`` 三态;``applicable``:当前工况在标定的适用域之内。"""

    source: str
    position_m: float = math.inf
    yaw_rad: float = math.inf
    applicable: bool = False

    def __post_init__(self) -> None:
        if self.source not in BOUND_SOURCES:
            raise ValueError(f"误差界来源只能是 {BOUND_SOURCES},给的是 {self.source!r}")


class BoundSource(Protocol):
    def bound(self, anchor: Any, odom_ok: bool) -> ErrorBound: ...


class Uncalibrated:
    """生产唯一的误差界来源(Phase 6 标定之前):有 σ 就是 ``provisional``,没有就是 ``unknown``。

    **永远不给 calibrated。**"""

    def bound(self, anchor: Any, odom_ok: bool) -> ErrorBound:
        sx = getattr(anchor, "sigma_xy", None)
        sy = getattr(anchor, "sigma_yaw", None)
        if not isinstance(sx, (int, float)) or not math.isfinite(sx):
            return ErrorBound("unknown")
        yaw = sy if isinstance(sy, (int, float)) and math.isfinite(sy) else math.inf
        return ErrorBound("provisional", float(sx), float(yaw), applicable=False)


#: 生产默认。**不要在生产代码里换它**;测试用构造参数注入替身。
PRODUCTION_BOUNDS: BoundSource = Uncalibrated()
#: D53:签生产许可要最近一帧定位有源端采样身份(``BridgeLocalizer.freshness_why`` 为空)。测试夹具
#: 改成 False(测试里的假定位器大都不带身份);守卫测试核对源码里是 True。
REQUIRE_SRC_PROOF = True


def _finite_pos(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            and v > 0)


def _finite_nonneg(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            and v >= 0)


def _caps_bad(p: Any) -> list[str]:
    """许可的上限哪几个不对(P3-I1;Phase 6 P5-I1:某个方向没空可以是 0,但不能全是 0)。"""
    bad = [k for k in ("max_speed_mps", "max_yaw_rate_rps") if not _finite_nonneg(getattr(p, k))]
    rev = p.max_reverse_mps
    if rev is not None and not _finite_nonneg(rev):
        bad.append("max_reverse_mps")
    if not bad and p.max_speed_mps == 0 and p.max_yaw_rate_rps == 0 and not rev:
        bad.append("max_speed_mps、max_yaw_rate_rps、max_reverse_mps(全是 0)")
    return bad


@dataclass(frozen=True)
class Permit:
    """普通导航许可(§6、§6.3a)。``deadline``:签发方单调钟上的绝对截止时刻(秒)。

    P3-I1:平移速度、转向角速度上限都**必须是有限数**(不许 ``inf`` 当「不限」);构造时就查。
    Phase 6(P5-I1):前进(``max_speed_mps``)、后退(``max_reverse_mps``,``None`` = 同前进)、转向各有
    上限;某个方向没空可以是 0(那个方向不许动),全是 0 不签。"""

    kind: str
    session: int
    map_ref: tuple[str, str]
    seq: int
    deadline: float
    max_speed_mps: float
    max_yaw_rate_rps: float
    max_reverse_mps: float | None = None

    def __post_init__(self) -> None:
        bad = _caps_bad(self)
        if not _finite_pos(self.deadline):
            bad.append("deadline")
        if bad:
            raise ValueError(f"许可的 {'、'.join(bad)} 要是有限数(非负)")


class MotionArbiter:
    """最终指令仲裁(§6.3a)。**不读定位器**:它知道的会话、许可、撤销都是别人告诉它的 ——
    健康管理卡住不签,许可自己过期;撤销(FATAL、作废、换图)走 :meth:`revoke`,不等过期。"""

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self._mono = monotonic
        self._permit: Permit | None = None
        self._until = -math.inf                         # 本地截止 = min(源端截止, 收到 + TTL)
        self._seq = 0                                   # 收过的最大许可序号(旧的、乱序的不收)
        #: 当前已提交、而且提交事务已切到这里的会话(:meth:`switch`)。``None``:没有。
        self.session: int | None = None
        #: 被撤销过的会话号上限:不大于它的会话的许可一律不收(撤销直达,不靠续期)。
        self._floor = 0
        self.revoked_why = ""
        #: 最近一条放行的自主命令是不是非零(撤销时据此马上叫停)。
        self.moving = False
        self.rejected = 0
        #: P3-I3:撤销时还在动 → 叫停之后要等运控确认停了(``stopped()``)才清;没清之前不签新许可
        #: (§7.2 第 1 步「先撤销、确认已停,才开候选会话」)。非空 = 在等(撤销的原因)。
        self.stop_pending = ""
        self.stop_since = -math.inf
        #: P5-I5:第几次撤销叫停(``stop_gen``)、哪一次的叫停已经下发(``stop_sent_gen``)、
        #: 下发以后从什么时候起一直是「停了」(``stop_seen``)
        self.stop_gen = 0
        self.stop_sent_gen = 0
        self.stop_seen: float | None = None
        #: P3-I2:遥控租约对不对(``lease → 不对的原因``,空串 = 对)。运行时接上「当前任务是正在跑的
        #: 遥控、租约是它的」;没接 = 一律不认(默认拒绝)。
        self.teleop_check: Callable[[str | None], str] = lambda lease: "没有正在跑的遥控会话"

    # ---------------------------------------------------------------- 许可、会话、撤销

    def switch(self, session: int) -> None:
        """提交事务第 4 步(§4.2a):切到新会话。旧许可作废;会话号只升不降。"""
        if self.session is not None and session <= self.session:
            raise ValueError(f"仲裁器会话只升不降:当前 {self.session},给的 {session}")
        if session <= self._floor:
            raise ValueError(f"会话 {session} 已被撤销(≤ {self._floor}),不能再切回来")
        self.session = session
        self._permit, self._until = None, -math.inf
        self.revoked_why = ""

    def accept(self, p: Permit) -> str:
        """收下一份许可;不收回原因。"""
        now = self._mono()
        if p.kind != "navigate":
            return f"许可种类 {p.kind!r} 不认"
        if p.seq <= self._seq:
            return f"许可序号 {p.seq} 不比收过的 {self._seq} 新(旧的或乱序)"
        if self.session is None or p.session != self.session:
            return f"许可的会话 {p.session} 不是仲裁器当前会话 {self.session}"
        if p.session <= self._floor:
            return f"会话 {p.session} 已被撤销"
        if p.deadline <= now:
            return "许可到的时候已经过期(在途延迟)"
        if _caps_bad(p):
            return "许可的速度、转向上限不是有限数(或全是 0)"
        self._seq = p.seq
        self._permit = p
        self._until = min(p.deadline, now + PERMIT_TTL_S)
        return ""

    def withdraw(self, why: str) -> None:
        """许可管理这拍不签了(定位变差、断流):撤回手里的许可。会话还在,条件回来可以再签。"""
        if self._permit is not None:
            log.info("运动许可撤回:%s", why)
        self._permit, self._until = None, -math.inf

    def revoke(self, why: str) -> bool:
        """**独立撤销**(FATAL、会话作废、重新初始化、换图):当前会话作废,它的许可再也不收。
        回 ``True`` 表示最近还在动(调用方马上叫停)。"""
        if self.session is not None:
            self._floor = max(self._floor, self.session)
        if self.session is not None or self._permit is not None:
            log.warning("运动许可撤销:%s", why)
        self.session = None
        self._permit, self._until = None, -math.inf
        self.revoked_why = why
        moving, self.moving = self.moving, False
        if moving:
            self.stop_pending, self.stop_since = why or "撤销", self._mono()
            self.stop_gen += 1
            self.stop_seen = None
        return moving

    def stop_sent(self, gen: int) -> None:
        """第 ``gen`` 次撤销的叫停已经下发到运控(在途命令之后,同一把锁)。"""
        if gen == self.stop_gen:
            self.stop_sent_gen = gen
            self.stop_seen = None

    def stop_observed(self, stopped: bool) -> bool:
        """运控这一拍说停没停。这一次的叫停下发以后、连续 :data:`STOP_SETTLE_S` 都说停了,才确认
        (回真)。叫停还没下发时说的「停着」不算(在途命令可能还没落地)。"""
        if not self.stop_pending:
            return True
        if self.stop_sent_gen != self.stop_gen or not stopped:
            self.stop_seen = None
            return False
        now = self._mono()
        if self.stop_seen is None:
            self.stop_seen = now
            return False
        if now - self.stop_seen < STOP_SETTLE_S:
            return False
        self.stop_confirmed()
        return True

    def stop_confirmed(self) -> None:
        if self.stop_pending:
            log.info("撤销后运控确认已停(%s)", self.stop_pending)
        self.stop_pending = ""
        self.stop_seen = None

    @property
    def permit(self) -> Permit | None:
        return self._permit if self._mono() < self._until else None

    # ---------------------------------------------------------------- 每条命令

    def check(self, cmd: Any, map_ref: tuple[str, str] | None) -> tuple[str, str]:
        """``(原因码, 说明)``;放行是 ``("", "")``。零速和遥控只记不拦(遥控另有自己的闸)。"""
        origin = getattr(cmd, "origin", "nav")
        vals = (cmd.vx, cmd.vy, cmd.wz)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals):
            return "permit_value", f"速度不是有限数:{vals}"
        zero = not (cmd.vx or cmd.vy or cmd.wz)
        if zero:
            if origin != "teleop":
                self.moving = False
            return "", ""
        if origin not in ORIGINS:
            return "permit_origin", f"命令来源 {origin!r} 不认"
        if origin == "teleop":
            # P3-I2:遥控免许可只认**正在跑的、人开的遥控会话**发的(租约对得上);自主任务标成
            # teleop 冒充不了
            why = self.teleop_check(getattr(cmd, "lease", None))
            return ("permit_lease", why) if why else ("", "")
        p = self._permit
        if p is None or self.session is None:
            why = (f"运动许可已撤销:{self.revoked_why}" if self.revoked_why and self.session is None
                   else "没有运动许可")
            return ("permit_revoked" if self.revoked_why and self.session is None
                    else "no_permit"), why
        if self._mono() >= self._until:
            return "permit_expired", "运动许可过期了(健康管理没续)"
        if p.session != self.session:
            return "permit_session", f"许可的会话 {p.session} 不是当前会话 {self.session}"
        cs = getattr(cmd, "session", None)
        if cs is None or cs != self.session:
            # P3-I2:跟人、保持距离也要在当前控制会话里算的(不只导航)
            return "permit_session", (f"命令按会话 {cs} 算的,当前会话是 {self.session}:"
                                      "不执行旧会话的路径和指令")
        if origin == "relative":
            age = getattr(cmd, "obs_age_ms", None)
            if not isinstance(age, int) or isinstance(age, bool) or not \
                    0 <= age <= RELATIVE_OBS_MAX_MS:
                return "permit_obs", (f"跟人 / 保持距离按的观测 {age} ms 旧(上限 "
                                      f"{RELATIVE_OBS_MAX_MS} ms,暂定)或没报:不按旧观测动")
        if map_ref is None or tuple(map_ref) != tuple(p.map_ref):
            return "permit_map", f"导航用的地图 {map_ref} 不是许可的地图 {p.map_ref}"
        lim = p.max_speed_mps
        if cmd.vx < 0 and p.max_reverse_mps is not None:
            lim = p.max_reverse_mps                      # 后退按后面的空距
        if math.hypot(cmd.vx, cmd.vy) > lim + 1e-9:
            return "permit_speed", (f"速度 {math.hypot(cmd.vx, cmd.vy):.2f} m/s 超过许可的 "
                                    f"{lim:.2f} m/s{'(后退)' if cmd.vx < 0 else ''}")
        if abs(cmd.wz) > p.max_yaw_rate_rps + 1e-9:
            return "permit_turn", (f"转向 {abs(cmd.wz):.2f} rad/s 超过许可的 "
                                   f"{p.max_yaw_rate_rps:.2f} rad/s")
        self.moving = True
        return "", ""


class PermitIssuer:
    """运动许可管理(§6):每拍 :meth:`tick` 一次,条件都满足就签一份短许可给仲裁器,否则撤回。

    签发条件(§6.1、§6.2、T22):
    - 定位可信(``anchor.ok``),而且有已提交的会话、没有锁存;
    - 误差界 ``calibrated`` 且在适用域内(生产 :class:`Uncalibrated` 永远不满足);
    - 安全余量参数都标定过(:mod:`nexwar_agent.safety_margin`,生产全部未标定);
    - 有地图。
    许可的速度、转向上限按余量模型算,都是有限数(P3-I1)。
    速度上限:定位变差(``degraded``)时压到 ``degraded_mps``(降级预算本身在 Phase 5)。"""

    def __init__(self, anchor: Any, arbiter: MotionArbiter, monotonic: Callable[[], float],
                 *, bounds: BoundSource | None = None, degraded_mps: float = math.inf,
                 margin: Any = None, space: Callable[[], Any] | None = None) -> None:
        #: 定位源(``BridgeLocalizer`` / ``OdomAnchor``),或者每次现取它的函数(换图会换导航部件)。
        self._anchor = anchor
        self.arbiter = arbiter
        self._mono = monotonic
        self.bounds = bounds if bounds is not None else PRODUCTION_BOUNDS
        from nexwar_agent import safety_margin
        #: 安全余量模型(Phase 5,P3-I1);生产全部未标定 → 签不出。
        self.margin = margin if margin is not None else safety_margin.PRODUCTION_MARGIN
        self.degraded_mps = degraded_mps
        #: Phase 6(P5-I1):空间证据(``safety_margin.Space``,近场量的两侧、前后空距);没有回 None
        self.space = space
        #: Phase 6(P5-I5):导航回执 ``nav_ack(会话, 图) -> 原因``:导航切到这个会话、这张图,旧路径和
        #: 旧速度都不要了、按新坐标的路线出来了才回空串;没回执之前不签(导航原地等,不算失败)
        self.nav_ack: Callable[[int, tuple[str, str]], str] | None = None
        #: Phase 6 控制权管理:``() -> 原因``,控制权不在我方 / 未知 / 刚拿回来时回非空 → 暂时不签
        #: (撤回许可、导航原地等、不接新任务)。不装就不查(仿真、老测试)。
        self.control_why: Callable[[], str] | None = None
        #: SF4 持续故障联锁:``() -> (种类, 说明)``,种类 ``fatal``(致命故障还在)/ ``latched``(消了、
        #: 等人工确认)→ 硬原因:不签、撤回、不接新任务;``unknown``(故障状态读不到 / 过期)→ 暂时不签
        #: (原地等、不接新任务);``""`` 没事。不装就不查(仿真、老测试)。
        self.fault_state: Callable[[], tuple[str, str]] | None = None
        self._caps: Any = None
        self._seq = 0
        self.why = "还没签过许可"
        #: §7.5:(恢复提交的会话, 保持到什么时候)
        self._hold: tuple[int, float] | None = None

    def hold_after_recovery(self, session: int) -> None:
        """V0.2.1 §7.5:恢复提交的会话 ``session`` 先保持 :data:`T_RESUME_HOLD_S` 秒再签许可。"""
        self._hold = (session, self._mono() + T_RESUME_HOLD_S)
        log.warning("定位恢复(会话 %d):先保持 %.1f 秒再签运动许可", session, T_RESUME_HOLD_S)

    @property
    def anchor(self) -> Any:
        a = self._anchor
        return a() if callable(a) and not hasattr(a, "why_not") else a

    def hold_why(self) -> str:
        """许可**暂时**不签的原因(撤销后等运控确认停下、T_RESUME_HOLD):导航原地等,不算失败。
        不是暂时的(定位不可信、未标定……)回空串,由 :meth:`why_not` 管。"""
        cw = self.control_why() if self.control_why is not None else ""
        if cw:
            return cw
        if self.fault_state is not None:
            kind, txt = self.fault_state()
            if kind == "unknown":
                return f"设备故障状态不明,不签运动许可:{txt}"
        if self.arbiter.stop_pending:
            return f"撤销许可后运控还没确认停下({self.arbiter.stop_pending})"
        a = self.anchor
        s = getattr(a, "session", None)
        if self.nav_ack is not None and s is not None and a is not None \
                and getattr(a, "map_ref", None) is not None:
            why = self.nav_ack(s, tuple(a.map_ref))
            if why:
                return f"等导航回执:{why}"
        h = self._hold
        if h is not None and self._mono() < h[1] and h[0] == getattr(self.anchor, "session", None):
            return (f"定位恢复后先保持 {T_RESUME_HOLD_S:g} 秒(还有 {h[1] - self._mono():.1f} 秒,"
                    "T_RESUME_HOLD 暂定)再决定能不能接着走")
        return ""

    def why_not(self, odom_ok: bool) -> str:
        """现在签不出许可的原因;能签是空串。"""
        why = self.hold_why()
        if why:
            return why
        if self.fault_state is not None:
            kind, txt = self.fault_state()
            if kind == "fatal":
                return f"致命故障仍在,不签运动许可:{txt}"
            if kind == "latched":
                return f"致命故障已消失,等人工确认(fault_ack)后才签运动许可:{txt}"
        a = self.anchor
        if a is None:
            return "没有定位源(没装导航)"
        why = a.why_not(odom_ok)
        if why:
            return f"定位不可信:{why}"
        if getattr(a, "latched", False):
            return "定位严重异常锁存着"
        s = getattr(a, "session", None)
        if s is None:
            return "没有已提交的定位会话"
        if getattr(a, "map_ref", None) is None:
            return "没有加载地图"
        b = self.bounds.bound(a, odom_ok)
        why = self._bound_why(b)
        if why:
            return why
        fw = getattr(a, "freshness_why", None)
        if REQUIRE_SRC_PROOF and callable(fw):
            why = fw()
            if why:
                return f"定位新鲜度没有源端证明,不签生产运动许可(D53):{why}"
        sp = self.space() if self.space is not None else None
        c = self._caps_for(b, sp)
        if c.why:
            return c.why
        deg = getattr(a, "degraded", None)
        if sp is not None and callable(deg) and deg(odom_ok) and sp.side_m < NARROW_SIDE_M:
            return (f"定位变差(降级)时不进窄道:一侧只有 {sp.side_m:.2f} m"
                    f"(窄道线 {NARROW_SIDE_M:g} m,暂定)")
        self._caps = c
        if self.arbiter.session != s:
            return f"定位会话 {s} 的提交事务还没切到仲裁器"
        return ""

    def _bound_why(self, b: ErrorBound) -> str:
        """误差界够不够签(生产:只认 calibrated、在适用域内)。"""
        if b.source != "calibrated":
            return (f"定位误差界是 {b.source}(未标定):不签生产运动许可"
                    "(标定之前生产自主运动不许动,这是预期行为)")
        if not b.applicable:
            return "定位误差界超出标定的适用域:不签生产运动许可"
        return ""

    def _caps_for(self, b: ErrorBound, space: Any = None) -> Any:
        """许可上限(生产:安全余量模型 + 空间证据)。"""
        return self.margin.caps(b, space=space, now=self._mono())

    def new_task_why(self, odom_ok: bool) -> str:
        """接不接新任务(起飞前检查):签不出许可不接;定位变差(降级)时也不接(设计 §6.2)。"""
        why = self.why_not(odom_ok)
        if why:
            return why
        deg = getattr(self.anchor, "degraded", None)
        d = deg(odom_ok) if callable(deg) else ""
        if d:
            return f"定位变差(降级)中,不接新任务:{d}"
        return ""

    def tick(self, odom_ok: bool) -> str:
        why = self.why_not(odom_ok)
        if why:
            if why != self.why:
                log.info("运动许可不签:%s", why)
            self.why = why
            self.arbiter.withdraw(why)
            return why
        a = self.anchor
        self._seq += 1
        deg = getattr(a, "degraded", None)
        c = self._caps
        cap = c.speed_mps
        if callable(deg) and deg(odom_ok):
            cap = min(cap, self.degraded_mps)
        rev = c.reverse_mps
        if rev is not None and callable(deg) and deg(odom_ok):
            rev = min(rev, self.degraded_mps)
        p = Permit(kind="navigate", session=a.session, map_ref=tuple(a.map_ref), seq=self._seq,
                   deadline=self._mono() + PERMIT_TTL_S, max_speed_mps=cap,
                   max_yaw_rate_rps=c.yaw_rate_rps, max_reverse_mps=rev)
        got = self.arbiter.accept(p)
        if got:
            log.warning("仲裁器不收许可:%s", got)
        self.why = got
        return got
