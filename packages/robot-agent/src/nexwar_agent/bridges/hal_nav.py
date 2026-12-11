"""``HalNavBackend``:RobotHAL → NavBackend。**步进式**,``await step(dt)`` 由运行时每拍调。

状态机(照 ``nexwar_sim/nav_state.py`` 的时序,引擎压在这上面):
``goto`` → INITIALIZING →(``init_delay_s``)→ ACTIVE(开始发速度)→ 到点 SUCCEED /
HAL 拒速度或定位丢失 FAILED / ``stop()`` CANCELLED →(``terminal_hold_s``,期间 ``goto`` 被拒)
→ STANDBY。终态一进就 ``hal.stop()``;每一次状态变化都发 ``NavStatusEvent``,定位质量变化发
``LocStatusEvent``。

只支持点到点导航与停/暂停/继续;建图、地图管理、路径都不支持(``capabilities``
为空,对应方法抛 ``NavRequestError``);重定位是空操作,见 ``reset_localization``。
——总设计 §5:规划/避障上移到代理,适配器只留速度与里程。

**不认 ``return_home``**(W00c6b):这座桥走的是直线、不规划、不避障;直线回原点会穿墙。拒绝之后引擎走
W04 的沿来路回:按这一趟真到过的点、点位失败时停在哪倒着走,回到出发点为止;出发点就在原点边上才走
最后那一小段(见 ``MissionEngine._retrace_home``)。人接管过的那一段、``goto`` 半路返航(来路只有出发点
到目标那一条线)不在此列 —— 前者是人开的,后者就是去程那条线倒着走。规划器上线(W10)之后,回原点由
新后端规划(W08 决定 6)。``current_pose`` 报运控里程(过渡期地图位姿就是里程,W08 决定 4)。
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Callable, Sequence
from typing import Any

from nexwar_agent import cmd_trace as _CT
from nexwar_agent.localization import OdomAnchor
from nexwar_agent.motion_permit import REJECT_CODES
from nexwar_contract.hal import RobotHAL, VelocityCommand
from nexwar_contract.navcodes import FAIL_CODES
from nexwar_patrol.backends.base import (
    LocStatusEvent,
    NavBackend,
    NavRequestError,
    NavStatusEvent,
)
from nexwar_patrol.protocol.nav_types import LocStatus, NavStatus, Pose, Waypoint

log = logging.getLogger(__name__)

POSITION_TOL_M = 0.1
#: 到了点再原地转到目标朝向,差这么多以内算对上(W33:2026-10-08 C40221 直线回待命点,停下时朝着反方向,
#: 待命点的朝向决定相机对着哪)。跟规划后端一样。
YAW_TOL_RAD = 0.15
#: HAL 拒速度命令的原因 → 任务失败原因里的话(W34;C40221 急停时只写了「导航回了 Failed」)。
_REJECT_TEXT = {"estop": "急停按下了", "no_control": "无控制权(遥控器或厂家 App 拿着)",
                "fault": "机器人报故障"}
#: 里程锚定丢了定位,引擎等人给位置等多久(秒)。过渡期有人监护(W00c6i),监护一断任务本来就中止。
HUMAN_RELOCALIZE_WAIT_S = 600.0
#: 定位器自己能找回来(雷达定位):丢了 / 打滑(跟里程对不上)等多久(秒),等不回来整趟中止、站点报 P1
#: (W29,决策 41:原地停、等恢复,超时叫人,不靠不准的定位自己摸回去)。
AUTO_RELOCALIZE_WAIT_S = 30.0
#: 定位可信、但变差了(对账 S6:定位器在推算、σ 偏大,``BridgeLocalizer.degraded``)时自动走的上限
#: (米/秒)。跟下雨限速一样(决策 41):每秒最多带 0.3 m 没核过的位移走,推算上限(2 s、1 m)里最多走
#: 0.6 m;禁行区按 σ 加宽(最多 0.5 m)守得住,刹车距离也短。遥控不经这里,不受它管。
LOC_DEGRADED_MPS = 0.3
#: 两种走法(用户 11-09):普通任务(巡逻、手动派、排程、回待命点)最快这么快 ——「正常巡逻速度可以降,
#: 慢一些无所谓,不碰撞,不卡着就好」。紧急任务(报警出动、跟人、查易藏点,
#: 见 :meth:`HalNavBackend.set_urgent`)
#: 不受它限。两种都照样受全狗限速、定位变差、看得清多远、附近有人的降速管。
#: 用户 11-20 现场「巡逻最高1.0」、11-23「20 号测试的设置就是长期的」:
#: 从 0.6 改成 1.0(还在 SDK 低速档里)。
PATROL_MAX_MPS = 1.0
#: 现场改普通巡逻的最快速度(米/秒):``NEXWAR_PATROL_MAX_MPS``,
#: 夹在 [:data:`PATROL_MAX_MIN_MPS`, 机器人能跑的最高] 里;没设、写错照旧 :data:`PATROL_MAX_MPS`。
PATROL_MAX_ENV = "NEXWAR_PATROL_MAX_MPS"
PATROL_MAX_MIN_MPS = 0.2


def patrol_max_mps(env: dict[str, str] | None = None) -> float:
    """普通巡逻最快多快(没夹机器人上限;见 :data:`PATROL_MAX_ENV`)。"""
    raw = (os.environ if env is None else env).get(PATROL_MAX_ENV, "").strip()
    if not raw:
        return PATROL_MAX_MPS
    try:
        v = float(raw)
    except ValueError:
        log.warning("%s=%r 不是数,按 %g", PATROL_MAX_ENV, raw, PATROL_MAX_MPS)
        return PATROL_MAX_MPS
    if not math.isfinite(v) or v <= 0:
        log.warning("%s=%r 不对,按 %g", PATROL_MAX_ENV, raw, PATROL_MAX_MPS)
        return PATROL_MAX_MPS
    return max(PATROL_MAX_MIN_MPS, v)
BEARING_THRESH_RAD = 0.3
K_LIN = 1.0
K_ANG = 2.0
_MOVING = frozenset({NavStatus.INITIALIZING, NavStatus.ACTIVE, NavStatus.PAUSE})


def _wrap(a: float) -> float:
    w = math.remainder(a, 2 * math.pi)
    return math.pi if w == -math.pi else w


class HalNavBackend(NavBackend):
    #: 这一趟是不是紧急任务(两种走法,用户 11-09);任务起跑时由任务设(:meth:`set_urgent`)。
    urgent = False
    def __init__(self, hal: RobotHAL, *, now_ms: Callable[[], int], map_id: str,
                 init_delay_s: float = 0.3, terminal_hold_s: float = 0.5,
                 anchor: OdomAnchor | None = None) -> None:
        super().__init__()
        self._hal = hal
        self._now = now_ms
        self._map_id = map_id
        self._init_delay_ms = int(init_delay_s * 1000)
        self._hold_ms = int(terminal_hold_s * 1000)
        caps = hal.hal_capabilities()
        self._vmax = caps.max_vx
        self._wmax = caps.max_wz
        #: 全狗限速(W29,站点下雨、雷暴时发;运行时按有效期管,没限是无穷大)。不随任务重置。
        self.speed_cap = math.inf
        #: 普通巡逻最快多快(:func:`patrol_max_mps`)。**这里不夹机器人上限**:建桥时旁路的 hello
        #: 还没到,上限只是老的 0.436(真机 11-20 设了 1.0 被夹成 0.436);每拍 :meth:`_vlim` 再跟
        #: 任务开始时按实时能力设的 ``_vmax`` 取小。
        self.patrol_max = patrol_max_mps()
        if self.patrol_max != PATROL_MAX_MPS:
            log.warning("普通巡逻最快 %g m/s(%s;还受机器人上限管)", self.patrol_max, PATROL_MAX_ENV)
        self._connected = False
        self._status = NavStatus.STANDBY
        self._loc = LocStatus.CONTINUOUS_LOC
        #: 这一段为什么 Failed(W34:任务失败原因写清楚 —— 急停、看不见、定位不行……);新的一段清空。
        self.fail_reason = ""
        #: 导航 V1 第 5 节:同一次失败的原因码(:data:`nexwar_contract.navcodes.FAIL_CODES` 里的一个)
        self.fail_code = ""
        #: W70:这次失败再试也一样(目标点被占、规划不出路线而狗没动),引擎不按点位重试再来
        self.fail_final = False
        #: 到了点、正在原地转到目标朝向(W33)。新的一段清空。
        self._yawing = False
        self._target: Pose | None = None
        self._due: tuple[int, NavStatus] | None = None      # (时刻, 到时进入的状态)
        self._seq = 0
        #: D74(默认 None = 关):统一运动授权闸;开着时每个非零出口要写声明(:meth:`_claim`)
        self.motion_gate: Any = None
        #: D85 严格模式:每一拍非零速度算 (验证器名, 过没过, 用的位姿, 观测版本, 执行端代次);
        #: 闸关着 / 没接就是 None
        self.d85_validate: Any = None
        self._claim_next: Any = None
        #: 最近一拍的里程新不新鲜(运控报的 ``loc_quality`` 改义为「里程新鲜」,W08 决定 9)。
        self.odom_ok = False
        self.head = "unknown"
        #: 这一趟的行进方向(``travel()`` 在起跑时的值;0 = 还没起跑)。半路变了就停。
        self._dir = 0
        # 不给锚定:仿真按原样,别的一律要人给位置(W00c6e 内审:默认放开的话,有人给真狗直接装这座桥
        # 就会悄悄拿原始里程当地图位姿)。
        sim = str(getattr(hal, "adapter_id", "")).split("/")[0] == "sim"
        self.use_anchor(anchor if anchor is not None else OdomAnchor(identity=sim))

    def on_loc_session(self, n: int) -> None:
        """定位会话提交事务的导航那一步(§4.2a 第 2、5 步,Phase 3):旧会话的路径、排着的指令、跟踪误差
        都不要了,按新会话重新规划。之后发的速度带新会话号(:meth:`_send`)。抛错 = 这一步没做完。"""
        self.loc_session = n

    def loc_ack_why(self, session: int, map_ref: tuple[str, str]) -> str:
        """Phase 6(评审 P5-I5)导航回执:切到了 ``session``、用的是这张图,才回空串。子类再加「按新坐标
        的路线出来了」。"""
        if getattr(self, "loc_session", None) != session:
            return f"导航还没切到定位会话 {session}"
        if map_ref and map_ref[0] and self._map_id and map_ref[0] != self._map_id:
            return f"导航用的图是 {self._map_id},定位在 {map_ref[0]}"
        return ""

    def use_anchor(self, anchor: OdomAnchor) -> None:
        """地图位姿从哪来(W00c6e):里程锚定。仿真按原样(里程就是地图位姿);真狗没锚过就不可信。"""
        self.anchor = anchor
        if anchor.identity and anchor.map_ref is None:
            anchor.on_map((self._map_id, ""))
        self._loc = LocStatus.CONTINUOUS_LOC if anchor.anchored else LocStatus.LOC_LOST

    # ------------------------------------------------------------ 生命周期

    async def connect(self) -> None:
        if not self._connected:
            await self._hal.connect()
            self._connected = True

    async def close(self) -> None:
        """断开:目标与定时转移清掉,状态回 StandBy(不然再连上时卡在上一次的
        Initializing/Cancelled 里,``goto`` 永远被拒)。"""
        self._connected = False
        self._target = None
        self._due = None
        self._set_status(NavStatus.STANDBY)

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def capabilities(self) -> frozenset[str]:
        return frozenset()

    # ------------------------------------------------------------ 地图 / 路径(只有当前地图)

    async def list_maps(self) -> list[str]:
        return [self._map_id]

    async def remove_maps(self, map_ids: Sequence[str]) -> None:
        raise NavRequestError("remove_maps", "HAL 桥不做地图管理")

    async def rename_map(self, old_id: str, new_id: str) -> None:
        raise NavRequestError("rename_map", "HAL 桥不做地图管理")

    async def get_map_grid(self, map_id: str) -> dict[str, Any]:
        return {}

    async def start_mapping(self) -> None:
        raise NavRequestError("start_mapping", "HAL 桥不建图")

    async def stop_mapping(self) -> None:
        raise NavRequestError("stop_mapping", "HAL 桥不建图")

    async def mapping_status(self):
        return None

    async def list_paths(self, map_id: str) -> dict[str, list[Waypoint]]:
        return {}

    async def save_path(self, map_id: str, path_id: str, waypoints: Sequence[Waypoint]) -> None:
        raise NavRequestError("save_path", "HAL 桥不存路径")

    async def remove_path(self, map_id: str, path_id: str) -> None:
        raise NavRequestError("remove_path", "HAL 桥不存路径")

    async def load_map(self, map_id: str) -> None:
        if map_id != self._map_id:
            raise NavRequestError("load_map", f"只加载了 {self._map_id!r},没有 {map_id!r}")

    async def reset_localization(self) -> None:
        """配了定位器(W09a,W08 决定 4):请它在最后可信的位置附近重定位(不在线、拒了只记日志)。
        里程锚定没有「重定位」原语,空操作。之后引擎停着等 ``CONTINUOUS_LOC``,定位回来就重发当前点;
        这里不抛:拒绝的话,任何一次短暂的 LOC_LOST 都会让整趟中止。"""
        reset = getattr(self.anchor, "reset", None)
        if reset is not None:
            await reset()
            return
        log.info("reset_localization:HAL 桥不做重定位,停着等定位质量回来")

    async def loc_status(self) -> LocStatus | None:
        return self._loc

    # ------------------------------------------------------------ 头尾(W11a、W09i)

    def tail_ok(self) -> bool:
        """狗尾为前能不能自己走。这座桥(直线、不避障)不行;规划后端看后雷达标过没有、配没配避障。"""
        return False

    def travel(self) -> int:
        """行进方向(机身系):+1 狗头为前;-1 狗尾为前(且 :meth:`tail_ok`);0 不许自己走。"""
        if self.head == "head":
            return 1
        if self.head == "tail" and self.tail_ok():
            return -1
        return 0

    def head_block(self) -> str:
        """不许自己走的原因(人话);空 = 能走。"""
        if self.travel():
            return ""
        if self.head == "tail":
            return "机器人尾为前:要后雷达标过、配了避障才能自己走"
        return "头尾方向未知"

    # ------------------------------------------------------------ 导航

    async def goto(self, pose: Pose) -> None:
        if self._status is not NavStatus.STANDBY:
            raise NavRequestError("goto", f"只能在 StandBy 下启动,当前 {self._status.value}")
        self._target = pose
        self._set_status(NavStatus.INITIALIZING)
        self._due = (self._now() + self._init_delay_ms, NavStatus.ACTIVE)

    async def retarget(self, pose: Pose) -> bool:
        """走着换目标(W74):直线桥每拍按 ``_target`` 走,换了就朝新目标走。"""
        if self._status not in (NavStatus.INITIALIZING, NavStatus.ACTIVE):
            return False
        self._target = pose
        return True

    async def stop(self) -> None:
        if self._status in _MOVING:
            await self._enter_terminal(NavStatus.CANCELLED)

    async def pause(self) -> None:
        if self._status is NavStatus.ACTIVE:
            self._set_status(NavStatus.PAUSE)
            await self._hal.stop()

    async def resume(self) -> None:
        if self._status is NavStatus.PAUSE:
            self._set_status(NavStatus.ACTIVE)

    async def nav_status(self) -> NavStatus | None:
        return self._status

    async def current_pose(self) -> Pose | None:
        """狗现在在地图上哪儿(引擎记出发点、来路用,W00c6b 内审):锚定后的地图位姿;没锚过是
        ``None``。"""
        o = await self._hal.odometry()
        est = self.anchor.estimate((o.x, o.y, o.yaw))
        return None if est is None else Pose.from_xy_yaw(est.x, est.y, est.yaw)

    @property
    def RELOCALIZE_WAIT_S(self) -> float | None:
        """丢定位之后引擎等多久(W00c6e 内审):里程锚定自己找不回位置,要等人到场给 —— 10 分钟;
        仿真按原样,
        用引擎的默认。"""
        if self.anchor.identity:
            return None
        return AUTO_RELOCALIZE_WAIT_S if getattr(self.anchor, "AUTO_RECOVERS", False) \
            else HUMAN_RELOCALIZE_WAIT_S

    #: 这座桥怎么走路(W00c6b):能力里报给站点(``tasks.goto.path``),站点据此决定巡检后怎么回待命点。
    PATH_KIND = "straight"

    async def return_home(self) -> None:
        raise NavRequestError("return_home", "直线桥不认返航,引擎沿来路回(W00c6b)")

    async def set_urgent(self, on: bool) -> None:
        """两种走法(用户 11-09):紧急任务(``on``)不限巡逻速度;普通任务最快 :data:`PATROL_MAX_MPS`。
        SF6(开发阶段 4):紧急 ≠ 免检 —— 出发前路线检查、守卫、运动许可跟普通任务同一道。
        每趟任务起跑时设,不带到下一趟。"""
        on = bool(on)
        if on != self.urgent:
            log.info("走法:%s", "紧急(不限巡逻速度,照查路线)" if on
                     else f"普通巡逻(最快 {self._patrol_max()} m/s、出发前查路线)")
        self.urgent = on

    def _patrol_max(self) -> float:
        return getattr(self, "patrol_max", PATROL_MAX_MPS)

    def _vlim(self) -> float:
        """这一拍的前进上限:任务给的 ∧ 全狗限速(W29)∧ 定位变差时的限速(对账 S6)∧ 普通任务的巡逻速度
        (两种走法);不低于死区,不然走不动。两座桥(直线、规划)自己走都经这里。"""
        cap = self.speed_cap
        if not self.urgent:
            cap = min(cap, self._patrol_max())
        if self._loc_degraded():
            cap = min(cap, LOC_DEGRADED_MPS)
        return min(self._vmax, max(cap, self._caps.deadband_vx))

    def _loc_degraded(self) -> str:
        """定位可信、但变差了的原因(定位来源没有这一说就是空串);变了记一行日志。"""
        fn = getattr(getattr(self, "anchor", None), "degraded", None)
        why = fn(getattr(self, "odom_ok", False)) if fn is not None else ""
        if bool(why) != getattr(self, "_loc_capped", False):
            self._loc_capped = bool(why)
            if why:
                log.warning("定位变差了(%s):自动走限速 %.1f m/s", why, LOC_DEGRADED_MPS)
            else:
                log.info("定位回来了:不再因为定位限速")
        return why

    async def get_speed(self) -> dict[str, float]:
        return {"x": self._vmax, "y": 0.0, "z": self._wmax}

    async def set_speed(self, x: float, y: float | None = None,
                        z: float | None = None) -> dict[str, float]:
        if y is not None and abs(float(y)) > 1e-9:
            raise NavRequestError("set_speed", "HAL 桥不做侧移,y 只能是 0")
        if not math.isfinite(x) or x <= 0:
            raise NavRequestError("set_speed", f"前进上限要是正的有限数,给的是 {x!r}")
        if x < self._caps.deadband_vx:
            # 速度环发出去的命令低于死区,HAL 会拒(或机器根本不动):任务会卡在 Active 里
            # 一直走不到,不如在这里说清楚。
            raise NavRequestError("set_speed", f"前进上限 {x!r} 低于此设备的死区 "
                                               f"{self._caps.deadband_vx!r} m/s")
        self._vmax = min(float(x), self._caps.max_vx)
        if z is not None:
            if not math.isfinite(z) or z <= 0:
                raise NavRequestError("set_speed", f"转向上限要是正的有限数,给的是 {z!r}")
            self._wmax = min(float(z), self._caps.max_wz)
        return await self.get_speed()

    @property
    def _caps(self) -> Any:
        """HAL 现在的能力(每次现取):建桥时还没连上旁路,hello 没到只能按老上限 0.5(0.436 m/s);
        连上以后旁路报的 ``--max-fraction`` 才算数(11-04 现场 1.0 那趟一直卡在 0.436)。"""
        return self._hal.hal_capabilities()

    async def reset_speed(self) -> None:
        """回到 HAL 上限。每趟任务开始时由任务调:上一趟的限速不能带到下一趟。"""
        self._vmax = self._caps.max_vx
        self._wmax = self._caps.max_wz

    # ------------------------------------------------------------ 每拍

    def _advance_timers(self) -> None:
        """定时转移:Initializing → Active、终态 → StandBy。"""
        if self._due is not None and self._now() >= self._due[0]:
            _, nxt = self._due
            self._due = None
            self._set_status(nxt)

    async def _idle(self, odom: Any) -> None:
        """空闲(待命、定位可信)时每拍调一次;规划后端在这里查「被别人开进禁行区」(工单 16)。"""

    async def step(self, dt_s: float) -> None:
        """推进一拍:定时转移 + 定位质量 + 速度环。运行时每拍 ``await`` 一次。

        定位(W00c6e):每拍都喂一次里程给锚定(遥控开着走的也算距离);可信 = 锚过、里程新鲜、
        σ 没过线。"""
        self._advance_timers()
        health = await self._hal.health()
        odom = await self._hal.odometry()
        self.odom_ok = health.loc_quality > 0.0 and odom.valid
        #: 头尾方向(W11a、W09i):狗头为前、或者狗尾为前且后雷达标过、配了避障,才自己走。
        self.head = getattr(health, "head", "unknown")
        self._odom_seen(odom)
        # 第 4 轮 A5:里程报文**自己的**时间戳 / 坐标系只喂影子的连续性契约(不改生产推算);HAL 读的
        # 时刻(``stamp_kind == "read"``)不算 —— 判不了冻结,影子按 UNKNOWN
        st = getattr(odom, "stamp_ms", None)
        src = getattr(odom, "stamp_kind", "read") == "source" and isinstance(st, int) and st > 0
        self.anchor.update((odom.x, odom.y, odom.yaw), self.odom_ok,
                           stamp_ns=int(st) * 1_000_000 if src else None,
                           frame_id=getattr(odom, "frame_id", None) or None)
        loc = LocStatus.CONTINUOUS_LOC if self.anchor.ok(self.odom_ok) else LocStatus.LOC_LOST
        if loc is not self._loc:
            prev, self._loc = self._loc, loc
            self.emit(LocStatusEvent(loc, prev))
        if self._status is not NavStatus.ACTIVE:
            if loc is not LocStatus.LOC_LOST and self._status is NavStatus.STANDBY:
                await self._idle(odom)
            return
        d = self.travel()
        if not self._dir:
            self._dir = d
        if not d or d != self._dir:
            # 不许自己走了(头尾不知道、狗尾为前但后面看不清),或者半路调了头(行进方向变了):停
            log.error("头尾方向是 %s(%s):停", self.head, self.head_block() or "半路调了头")
            await self._fail(f"头尾方向是 {self.head}({self.head_block() or '半路调了头'})",
                             code="robot_not_ready")
            return
        if loc is LocStatus.LOC_LOST:
            await self._fail(self._loc_why(), code="localization_unreliable")
            return
        if self._target is None:
            # 停车正在路上(``_enter_terminal`` 先清目标、再等 HAL 回执;真 HAL 最长等 5 s):
            # 这一拍什么都不发,也不再叫一次停 —— 那会把这一拍也卡在回执上。停车抛错的话
            # ``_enter_terminal`` 的 ``finally`` 照样进终态(W00c6a 内审 S1),以前这里是
            # assert,每拍炸。
            return
        here = self.anchor.estimate((odom.x, odom.y, odom.yaw))
        if here is None:
            await self._fail(self._loc_why(), code="localization_unreliable")
            return
        self.last_here = here                            # D85:这一拍核验用的位姿
        hold = getattr(self, "permit_hold", None)
        why = hold() if callable(hold) else ""
        if why:
            # 定位实施 Phase 4(§7.5 T_RESUME_HOLD)、P3-I3(撤销后等运控确认停下):许可**暂时**不签,
            # 原地等(零速),不算这一段失败;过了接着走
            if why != getattr(self, "_held", ""):
                log.info("导航原地等许可:%s", why)
            self._held = why
            await self._send(0.0, 0.0, dt_s)
            return
        self._held = ""
        await self._drive(here, dt_s)

    def _odom_seen(self, odom: Any) -> None:
        """每拍读到的里程(规划后端拿来喂障碍记忆、取实测速度,W11)。"""

    async def _drive(self, here: Any, dt_s: float) -> None:
        """这一拍的速度环(``ACTIVE``、有目标、定位可信时):直线朝目标转、走。规划后端(W10)换成跟路径。"""
        assert self._target is not None
        dx, dy = self._target.position.x - here.x, self._target.position.y - here.y
        dist = math.hypot(dx, dy)
        if self._yawing or dist <= POSITION_TOL_M:
            # 到了:原地转到目标朝向再算到(W33;转的时候位置会漂几厘米,不回头再走)
            self._yawing = True
            err = _wrap(self._target.yaw - here.yaw)
            if abs(err) <= YAW_TOL_RAD:
                await self._enter_terminal(NavStatus.SUCCEED)
                return
            self._claim("ctl", None)                    # 直线桥:没有障碍核验(D74 缺口)
            await self._send(0.0, max(-self._wmax, min(self._wmax, K_ANG * err)), dt_s)
            return
        d = self._dir or 1                               # 狗尾为前:狗尾对着目标、往后退(W09i)
        bearing = _wrap(math.atan2(dy, dx) - (here.yaw if d > 0 else here.yaw + math.pi))
        wz = max(-self._wmax, min(self._wmax, K_ANG * bearing))
        if abs(bearing) > BEARING_THRESH_RAD:
            vx = 0.0
        else:
            vx = d * min(self._vlim(), max(K_LIN * dist, self._caps.deadband_vx))
        self._claim("ctl", None)
        await self._send(vx, wz, dt_s)

    # ------------------------------------------------------------ D74:声明与动作授权

    def _route_key(self) -> str | None:
        t = self._target
        return None if t is None else repr(t)            # 目标位姿的完整表示(换了目标就换)

    def _claim(self, source: str, sweep: tuple[str, bool] | None,
               action_gen: int | None = None) -> None:
        """D74:下一拍 ``_send`` 的来源声明。闸关着什么都不做。"""
        g = self.motion_gate
        if g is not None:
            from nexwar_agent.motion_gate import Claim
            self._claim_next = Claim(source, None, self._route_key(), action_gen, sweep, g.clock())

    def _act_gen(self, kind: str, holder: dict, here: Any) -> int | None:
        """D74:这次动作的动作授权(存在动作状态字典里,换阶段 ``{**e, …}`` 会一起带过去)。
        要不到 → -1(下一拍被闸拒,动作失败,不另找绕法)。"""
        g = self.motion_gate
        if g is None:
            return None
        if "_d74" not in holder:
            a = g.request_action(kind, (here.x, here.y, here.yaw))
            holder["_d74"] = -1 if a is None else a.gen
        return holder["_d74"]

    async def _send(self, vx: float, wz: float, dt_s: float) -> None:
        self._seq += 1
        _CT.note("producer", backend=type(self).__name__, nav_seq=self._seq, vx=vx, wz=wz)
        claim, self._claim_next = self._claim_next, None
        if claim is not None and self.d85_validate is not None and (vx or wz):
            import dataclasses as _dc
            name, ok, pose_at, ver, epoch = self.d85_validate(vx, wz, self._seq)
            claim = _dc.replace(claim, sweep=(name, ok), cmd_id=self._seq, pose_at=pose_at,
                                obs_ver=ver, exec_epoch=epoch)
        tok = None
        if self.motion_gate is not None:
            from nexwar_agent.motion_gate import CLAIM
            tok = CLAIM.set(claim if (vx or wz) else None)
        # Phase 3:带上算这一拍位姿用的定位会话号(``_drive`` 同一拍从锚上取的);仲裁器对不上就零速
        try:
            got = await self._hal.set_velocity(VelocityCommand(
                seq=self._seq, ttl_ms=max(300, int(dt_s * 3000)), frame="base", vx=vx, vy=0.0,
                wz=wz, origin="nav", session=getattr(self.anchor, "session", None)))
        finally:
            if tok is not None:
                from nexwar_agent.motion_gate import CLAIM
                CLAIM.reset(tok)
        if got.rejected:
            log.warning("HAL 拒了速度命令(%s),导航按 Failed 收尾", got.reason)
            code, _, detail = (got.reason or "").partition(":")
            if code in REJECT_CODES:
                # Phase 3 最终仲裁拒的:说清楚是哪一条(未标定、过期、会话不对、被撤销……)
                await self._fail(f"没有运动许可:{detail.strip() or code}",
                                 code="motion_not_authorized")
                return
            await self._fail(_REJECT_TEXT.get(got.reason or "",
                                              f"机器人不收速度命令({got.reason})"),
                             code="robot_not_ready")

    # ------------------------------------------------------------ 内部

    async def _fail(self, why: str, *, code: str) -> None:
        """这一段 Failed,原因记下来给引擎写进任务失败原因(W34)。

        ``code``:原因码(导航 V1 第 5 节)。"""
        assert code in FAIL_CODES, code
        self.fail_reason = why
        self.fail_code = code
        await self._enter_terminal(NavStatus.FAILED)

    def _loc_why(self) -> str:
        """定位不可信时说清楚是哪样(W34:定位不收敛、没设位置、里程不新鲜)。"""
        why = self.anchor.why_not(self.odom_ok)
        return f"定位不可信:{why}" if why else "定位不可信"

    def _set_status(self, status: NavStatus) -> None:
        prev, self._status = self._status, status
        if status is NavStatus.INITIALIZING:
            self._dir = 0                                # 新的一趟:起跑时再定行进方向
            self.fail_reason = ""
            self.fail_code = ""
            self.fail_final = False
            self._yawing = False
        if status is not prev:
            self.emit(NavStatusEvent(status, prev))

    async def _enter_terminal(self, status: NavStatus) -> None:
        self._target = None
        try:
            await self._hal.stop()
        finally:
            # 停车抛错也要进终态(W00c6a 内审 S1):不然桥卡在「ACTIVE 却没有目标」,之后每拍炸,
            # 运行时后面的步骤(任务看门、状态上报)一步都走不到。停车失败由调用方如实往上报。
            self._set_status(status)
            self._due = (self._now() + self._hold_ms, NavStatus.STANDBY)
