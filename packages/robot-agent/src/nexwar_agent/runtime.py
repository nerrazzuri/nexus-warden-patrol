"""把代理核装起来(设计 §5)。**步进式**:``step(dt)`` 由外面驱动 —— 生产上是一个
``asyncio.sleep`` 循环,测试里是注入的钟,一毫秒都不睡。

起来:LWT(status offline,retained)→ 连接 → 订自己的 cmd → 发 capabilities(retained)→
发 status(retained)。
断线:标记离线;下一拍按断线策略表处理当前任务(``continue_if_safe`` 看 health)。
重连:**第一条**是 reconcile(当前任务、代次、未确认事件区间),再补发未确认事件,再 status。
每拍:处理任务 → 把新事件发出去(连着才发,发了就算确认)→ 状态变了发 status →
到点发 telemetry。
"""

from __future__ import annotations

import asyncio
import dataclasses
import errno
import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from nexwar_agent import blackbox
from nexwar_agent import cmd_trace as _CT
from nexwar_agent import fault_latch as _FL
from nexwar_agent.assembly import EngineParts, build_engine
from nexwar_agent.bridge_localizer import BridgeLocalizer
from nexwar_agent.commands import READ_KINDS, CommandProcessor
from nexwar_agent.cycle_log import tick as _cycle_tick
from nexwar_agent.engine.homing import HomePoint
from nexwar_agent.engine.machine import RunState
from nexwar_agent.events import EventBook
from nexwar_agent.homes import HomeBook
from nexwar_agent.idempotency import IdempotencyStore
from nexwar_agent.localization import OdomAnchor
from nexwar_agent.locbridge import LocBridgeServer
from nexwar_agent.mapping_trail import MappingTrail
from nexwar_agent.nav_report import NavPathReporter
from nexwar_agent.release_precheck import MIN_BATTERY_PCT as _PRECHECK_MIN_BATTERY_PCT
from nexwar_agent.resources import ResourceLedger
from nexwar_agent.routebook import RouteBook
from nexwar_agent.status import (
    compose_capabilities,
    compose_ready,
    compose_status,
    compose_telemetry,
    offline_status,
)
from nexwar_agent.tasks.base import Task
from nexwar_agent.tasks.engine_goto import EngineGotoTask
from nexwar_agent.transport import GuardedTransport
from nexwar_agent.zonebook import ZoneBook
from nexwar_contract.devices import DEVICES_EVERY_MS
from nexwar_contract.errors import ContractError
from nexwar_contract.hal import (
    Fault,
    HalUnsupported,
    RobotHAL,
    VelocityCommand,
    VelocityResult,
)
from nexwar_contract.maps import prior_missing
from nexwar_contract.messages import Command, MapPose, Reconcile, fault_event_data
from nexwar_contract.policy import policy_for
from nexwar_contract.registration import Registration
from nexwar_contract.storage import StorageFacts
from nexwar_contract.supervision import parse_supervise
from nexwar_contract.teleop import TeleopFrame
from nexwar_contract.topics import TopicAcl
from nexwar_contract.transport import Message, Transport
from nexwar_contract.zones import ZoneSet, tightens
from nexwar_patrol.protocol.nav_types import Pose

#: D64:故障状态不明时我方遥控的上限(暂定,没有 D1 Max 标定;见 ``_teleop_fault_gate``)
TELEOP_UNKNOWN_MPS = 0.3
TELEOP_UNKNOWN_RADPS = 0.5
#: D51 / S3:故障来源从不明恢复时的锁存原因(见 ``_fault_state_now``)
FAULT_START_WHY = ("代理刚启动:故障接口只保证新鲜、不保证完整快照,代理没在跑的那段里厂家只推一次的"
                   "故障可能漏掉;确认一次当前没有致命故障后才签运动许可")
FAULT_GAP_WHY = ("故障来源断过(读不到或过期):故障接口只保证新鲜、不保证完整快照,断开期间厂家只推"
                 "一次的故障可能漏掉;确认一次当前没有致命故障后才签运动许可")

log = logging.getLogger(__name__)
#: 任务进行中每隔多久在日志里记一行位置(毫秒)。
POSE_LOG_MS = 5_000

#: 站点事件派遣的任务号前缀(站点 ``priorities.INCIDENT_PREFIX``;代理不依赖站点包,这里照抄)。
INCIDENT_TASK_PREFIX = "incident-"

#: 盘况随遥测多久带一次(毫秒)。
STORAGE_EVERY_MS = 10_000
#: 跟运控(旁路进程)断了,这么久(秒)以后自己重连一次,不行每隔这么久再试(11-04 现场:旁路进程重启以后
#: 代理一直断着,只能人重启代理)。
HAL_RETRY_S = 5.0
#: 重连上了、控制权没拿回来(外审 r4 #6:一次临时失败):每 :data:`HAL_RETRY_S` 秒再拿,最多这么多次 ——
#: 有限次,不跟人(遥控器)长时间抢;拿不回来记日志,任务起飞前检查照样不放行。
HAL_RECLAIM_TRIES = 6
#: 控制权**状态不明**时要不要自己反复去拿(用户 12-05「Sidecar 每 6 秒申请」决定):默认**不拿**,等人工
#: 确认接管(Orin 上旁路的 ``hold``;旁路那头厂家明确释放时会自己拿,见 ``motion/retake_policy.hpp``)。
#: 起来时、跟旁路重新连上时各试**一次**(那是开机拿控制权,不是抢);``NEXWAR_CTRL_RETAKE=periodic``
#: 才恢复每 :data:`HAL_RETRY_S` 秒再拿(台架 / 仿真用)。拿回来都不恢复任何任务。
AUTO_RETAKE = os.environ.get("NEXWAR_CTRL_RETAKE", "") == "periodic"
#: 换图:下载好之后最多等多久让狗空下来(秒)。
SWITCH_WAIT_S = 600.0
#: 起来时载入正在用的那张图最多等多久(秒);过了照旧用 ``--map``。
LOAD_MAP_TIMEOUT_S = 120.0
#: 换图:载入之后最多等多久让定位器确认新图的先验(秒,R5)。载几百 MB 的先验要些时候;过了没回当作没成。
PRIOR_ACK_WAIT_S = 120.0
#: 等定位器确认时多久看一眼(秒)。
PRIOR_ACK_POLL_S = 0.2
#: 换图等定位器确认时,定位器一直连不上这么久就不再等(W70:没在运行,白等 120 s)。
LOC_DOWN_WAIT_S = 15.0
#: 起来时首次连站点:连不上每这么久再试,最多等这么久(秒)才退出(W70)。环境变量只给测试用。
FIRST_CONNECT_RETRY_S = 5.0
FIRST_CONNECT_WAIT_S = float(os.environ.get("NEXWAR_FIRST_CONNECT_WAIT_S", "120"))
#: 起来时运控旁路进程还没在听(连接被拒):每这么久再试,最多等这么久(秒)才退出(真机 11-23:
#: 换到 33 那一刻代理比旁路先起,连 127.0.0.1:8090 被拒就退出,升级途中开机守卫数了一次 ——
#: 守卫只给 2 次,碰上两回好好的新版就被退回去)。等够了还连不上照旧退出、让守卫数:旁路是随版本发的,
#: 新版把它弄坏了也是这个样子。
HAL_CONNECT_RETRY_S = 2.0
#: 装版本时同一步里最多多久报一次进度(秒)。
RELEASE_PROGRESS_EVERY_S = 3.0
#: 装版本那几步给人看的名字(``busy`` 的说明里用;网页、App 各有自己的译文)。
RELEASE_STAGE_TEXT = {"download": "下载", "unpack": "解包", "verify": "验签名", "stage": "落槽",
                      "venv": "装 Python 环境", "sidecar": "编运控旁路", "superlio": "编 Super-LIO"}
HAL_CONNECT_WAIT_S = 60.0


def _hal_not_listening(exc: BaseException) -> bool:
    """连运控旁路时对面根本没在听(连接被拒、地址还没起来),或者连上了还没准备好(HAL 抛
    ``HalNotReady``:旁路刚起、第一帧没到 —— 真机 11-25 切版本时旁路跟代理同一秒重启,
    代理第一次没起来),
    不是协议、令牌这种真错。"""
    from nexwar_contract.hal import HalNotReady
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, (ConnectionRefusedError, ConnectionResetError, HalNotReady)):
            return True
        if isinstance(e, OSError) and e.errno in (errno.ECONNREFUSED, errno.EHOSTUNREACH,
                                                   errno.ENETUNREACH, errno.EADDRNOTAVAIL):
            return True
        e = e.__cause__ or e.__context__
    return False


def _parse_home(v: Any) -> tuple[float, float, float] | None:
    """``map_activate`` 里站点给的原点(站点原点表里这台狗在这张图上的原点,W13a):``{x, y, yaw}``。
    没给为 None。"""
    import math
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ContractError("map_activate: home 要是对象")
    out = []
    for k in ("x", "y", "yaw"):
        x = v.get(k)
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            raise ContractError(f"map_activate: home.{k} 要是有限数")
        out.append(float(x))
    return (out[0], out[1], out[2])

#: 切版本、退版本要的电量(%)。切过去起不来,开机守卫还要再退、再起一次。跟升级前检查同一个数。
RELEASE_MIN_BATTERY_PCT = _PRECHECK_MIN_BATTERY_PCT

#: 升级前检查每个外部来源(W09 定位器、W11 感知)最多等多久(W00c6d 内审:握着命令锁)。
PRECHECK_SOURCE_TIMEOUT_S = 2.0

#: 标原点时给的名字(站点拿它登记待命点,规矩同站点的待命点名)。
_HOME_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")

#: 在当前位置标原点(W00c6f):定位偏差要不大于这个(米)。刚设过位置是 0.2 m,约走出 1.3 m 以内。
HOME_MAX_SIGMA_M = 0.5

#: RTK 解跟此刻的位姿比,最多隔这么久(W09e 内审小:旧的解会差出 v·Δt)。
RTK_FIX_MAX_AGE_MS = 300
#: W41:定位器稳下来以后,最多等这么久(秒)拿到一份狗停着的点云去核;点云套图连着自动请几次重定位。
SCAN_CHECK_WAIT_S = 10.0
#: 工单 10:对不上的两处点云核对,最多这么久核一次(秒)。
CONFLICT_EVERY_S = 10.0
SCAN_RELOC_MAX = 2
#: W68 开机自己找位置(用户 2026-11-02):定位不可信连着这么久(秒)、机器人停着、没在跑任务,就自动跑一次
#: 全图找位置(跟人点「自动找位置」同一条路)。不等定位器自己先对:找位置只读点云,跟定位器不抢;找到的
#: 跟定位器此刻给的一致就不打扰它。这几秒只为不让一下的波动(晚到一帧)就去找。
AUTO_FIND_WAIT_S = 3.0
#: 人刚设过位置:给它这么久(秒)对上(Super-LIO 偏 1 m 约 18 s,台式机),过了还不行再自己找。
AUTO_FIND_HUMAN_GRACE_S = 30.0
#: 找过一次之后隔这么久再找;一段不可信里最多找这么多次(找到了、定位器又对不上,也算一次),
#: 之后等人到场设位置。还没有点云(感知没起来)不算一次,隔 :data:`AUTO_FIND_RETRY_S` 再看。
AUTO_FIND_EVERY_S = 60.0
AUTO_FIND_MAX = 3
AUTO_FIND_RETRY_S = 5.0
#: W71(11-03 C40221:趴着 8 分钟用完 3 次,站起来以后不再找):一轮 :data:`AUTO_FIND_MAX` 次用完,
#: 隔这么久(秒)再开一轮(人把它搬回图上、周围的人走开了,就能找到)。趴着不找、不计次。
AUTO_FIND_ROUND_S = 120.0

#: 一条回执编码之后最多这么大(字节)。站点 broker 单包上限 262144(``max_packet_size``,超了狗被断开),
#: 留出主题与包头。带数据的回执各自有上限(日志尾巴、轨迹),这里是出口的兜底(外审 Qwen 第六节 2)。
ACK_MAX_BYTES = 240 * 1024

#: 电量低于这条线,断线时按「不安全」处理(停住等待)。
BATTERY_FLOOR_PCT = 15.0

#: 要人监护(W00c6i)时,只有这几种任务受监护租约约束(遥控、叫停、换图、发布照常)。
#: W55:要空闲才做、做的时候不接新任务的远程运维命令(外审 W55-1 第 8、16 条)。
_OPS_HOLD = frozenset({"ops_reboot", "cert_install", "ops_restart"})
_AUTONOMOUS_KINDS = frozenset({"goto", "patrol", "standoff", "dock", "follow"})
#: 会让狗动的任务:控制权不在手上时不收(11-27 C40221,遥控也算 —— 手持遥控器拿着时 App 遥控也动不了)。
_CONTROL_KINDS = _AUTONOMOUS_KINDS | {"teleop"}
#: 放了、过期的监护会话留多久(秒):挡同一会话里迟到的旧心跳(站点的命令有效期 30 s,再多留一点)。
_SESSION_MEMORY_S = 60.0


def _dumps(d: dict) -> bytes:
    return json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()


def _ack_bytes(ack: Any) -> bytes:
    """回执编码成报文;超过 ``ACK_MAX_BYTES`` 就不带数据(连重投里原结果的数据),原因里写多大。"""
    w = ack.to_wire()
    raw = _dumps(w)
    if len(raw) <= ACK_MAX_BYTES:
        return raw
    log.warning("回执 %s 编码后 %d 字节,超过 %d:不带数据", ack.command_id, len(raw), ACK_MAX_BYTES)
    w.pop("data", None)
    if isinstance(w.get("original"), dict):
        w["original"].pop("data", None)
    w["reason"] = f"data_too_large: {len(raw)} 字节(上限 {ACK_MAX_BYTES})"
    return _dumps(w)



#: 自动重定位稳下来时修正量在这以内(米、弧度)算「定位器本来是对的、只是晚」(11-02 工单 18:转弯自动
#: 重定位约 20 s 一次、修正 1–16 cm,照样凑满 3 次中止)。
SMALL_FIX_M = 0.3
SMALL_FIX_RAD = 0.15


def small_correction(delta: tuple[float, float, float] | None) -> bool:
    """重定位前后的修正量够不够小(给不出修正量的不算小)。"""
    if delta is None:
        return False
    return math.hypot(delta[0], delta[1]) <= SMALL_FIX_M and abs(delta[2]) <= SMALL_FIX_RAD

class AgentRuntime:
    def __init__(self, *, transport: Transport, registration: Registration, hal: RobotHAL,
                 store_dir: Path, now_ms: Callable[[], int], loaded_map: tuple[str, str] | None,
                 boot_id: str | None = None, telemetry_period_ms: int = 1000,
                 status_period_ms: int = 30_000, parts: EngineParts | None = None,
                 home: Pose | None = None, runs_root: Path | None = None,
                 monotonic: Callable[[], float] | None = None, video: Any = None,
                 recorder: Any = None,
                 storage_facts: Callable[[], StorageFacts | None] | None = None,
                 maps: Any = None, mapper: Any = None, releases: Any = None,
                 autonomy: str | None = None, odom_identity: bool | None = None,
                 localizer: str = "anchor", loc_socket: Path | None = None,
                 rtk: Any = None, nav: str = "straight",
                 robot_radius_m: float | None = None, obstacles: str = "none",
                 persons: str = "none", persons_socket: Path | None = None,
                 persons_snapshots: Path | None = None,
                 persons_listen: tuple[str, int] | None = None, persons_key: bytes | None = None,
                 persons_peer: str | None = None,
                 obs_socket: Path | None = None, nav2_socket: Path | None = None,
                 motion_bounds: Any = None, prior_verifier: Any = None) -> None:
        self.registration = registration
        #: RTK 来源(W09e,``nexwar_agent.rtk``:自己的串口驱动或厂家的);没配是 None。
        self.rtk = rtk
        self._rtk_logged: int | None = None
        from nexwar_agent.rtk_check import RtkCheck
        #: RTK 核对定位器(W09e 决定 8):正在用的图有 geo.json、配了定位器的狗才核。
        self._rtk_check = RtkCheck()
        self._rtk_reloc: asyncio.Task | None = None
        self.topics = registration.topics
        self.hal = hal
        # MP-CORE-01 P1:按适配器声明的机型取能力档案。缺档案只告警、不拦自主(P4 再定);
        # 声明了机型但运动 / 停车没核实 → 不给默认遥控。没有任何路径回落 D1 Max 数值。
        from nexwar_contract.robot_profile import status_for
        self.robot_model: str | None = getattr(hal, "robot_model", None)
        self.profile_status = status_for(self.robot_model)
        for w in self.profile_status.warnings:
            log.warning("能力档案:%s", w)
        from nexwar_agent.bridges.hal_nav import LOC_DEGRADED_MPS
        from nexwar_agent.motion_permit import MotionArbiter, PermitIssuer
        #: Phase 3 最终指令仲裁:装在 ``_guard_velocity`` 那一道闸上;运动许可管理每拍续签(``step``)。
        #: ``motion_bounds``:误差界来源,不给就是生产那一份(未标定 → 不签生产许可,T22)。
        self.arbiter = MotionArbiter(monotonic or time.monotonic)
        self.permits = PermitIssuer(self._anchor_now, self.arbiter, monotonic or time.monotonic,
                                    bounds=motion_bounds, degraded_mps=LOC_DEGRADED_MPS,
                                    space=self._space_evidence)
        self.arbiter.teleop_check = self._teleop_lease_why
        from nexwar_agent.control_watch import ControlWatch
        #: Phase 6 控制权管理(用户 12-04 P0):识别、丢了撤许可(原地等、不接新任务)、每次变化报事件。
        #: 不抢:拿回控制权只靠旁路原有的机制,这里只看、只记、只联锁。
        self.control_watch = ControlWatch(monotonic or time.monotonic,
                                    emit=lambda kind, data: self.events.emit(kind, data))
        self.permits.control_why = self.control_watch.why
        #: SF4 持续故障联锁:见过致命故障就锁存,故障消了也要人确认(``fault_ack``)才再签运动许可。
        #: 开发阶段 4:锁存落盘(``fault_latch.py``,不存在 / 坏了 / 写不进都按锁着),下面装。
        self.permits.fault_state = self._fault_state_now
        # Phase 6 Shadow 统计:许可签 / 不签(按原因)、核对次数与耗时;只计数,不参与判断
        from nexwar_agent.loc_stats import LocStats
        self.loc_stats = LocStats(monotonic or time.monotonic,
                                  emit=lambda kind, data: self.events.emit(kind, data))
        #: P3-I3:「仲裁 + 下发」与「撤销后叫停」排在同一把锁上 —— 已过仲裁、在途的那条命令落地之后
        #: 才发停车,停车永远是最后一条;锁住的这段里新命令照样过仲裁(撤销后一律拒)
        self._motion_lock: asyncio.Lock | None = None
        #: §7.5:任务进行中定位会话作废过,下一次提交算「恢复」(先保持 T_RESUME_HOLD 再签许可)
        self._recovering = False
        #: D67 逐条运动指令追踪:默认关(``NEXWAR_CMDTRACE=1`` 才开);不阻塞、不抛,只记本机
        self._cmdtrace: _CT.CmdTrace | None = _CT.from_env()
        #: D74 统一运动授权闸:默认关。``NEXWAR_D74_GATE=audit`` 只记不拦,``enforce`` 拦。
        self._mgate_mode = os.environ.get("NEXWAR_D74_GATE", "")
        self._mgate: Any = None
        if self._mgate_mode in ("audit", "enforce"):
            from nexwar_agent import motion_gate as _MG
            self._mgate = _MG.MotionGate(clock=monotonic or time.monotonic)
        elif self._mgate_mode == "strict":
            # D85 严格模式(隔离):强制 + 上下文不许代理值 + 声明绑命令 / 位姿 / 观测 + 只认
            # 「车体扫掠 + 独立观测覆盖」
            from nexwar_agent import motion_gate as _MG
            self._mgate = _MG.MotionGate(clock=monotonic or time.monotonic, strict=True,
                                         validators=_MG.STRICT_VALIDATORS)
        #: D85:任务的物理区域、观测覆盖、TF 年龄来源(``attach_d85`` 接;没接 = 严格模式一律拒)
        self._d85: dict[str, Any] = {}
        self.d85_reasons: list[tuple[int, str]] = []
        #: D81 自动识别雷达 / 选后端:默认关。``NEXWAR_D81_SELECT=isolated`` 开:没接上激活控制器、
        #: 或者控制器没到 READY,一律拒非零自主速度(停车照发)。只在隔离环境用。
        self._d81_mode = os.environ.get("NEXWAR_D81_SELECT", "")
        self._d81: Any = None
        self._d81_clock = monotonic or time.monotonic
        self.d81_revocations: list[str] = []
        self._guard_velocity(hal)
        self.boot_id = boot_id or f"boot-{uuid.uuid4().hex[:10]}"
        self._now = now_ms
        self.loaded_map = loaded_map
        #: 正在用的图校验不过的原因(W09g);空串 = 没问题。换图成功清掉。
        self.map_problem = ""
        self._telemetry_period = telemetry_period_ms
        #: 空闲时也要周期刷 status 的 last_seen —— 派遣条件要「last_seen 新鲜」(总设计 §3.1)。
        self.status_period_ms = status_period_ms
        self._next_status_ms: int | None = None
        store_dir = Path(store_dir)
        from nexwar_agent.fault_latch import FILE_NAME as _LATCH_FILE
        from nexwar_agent.fault_latch import FaultLatch
        self.fault_latch = FaultLatch(store_dir / _LATCH_FILE, now_ms=now_ms)
        self._latch_told: tuple[Any, ...] | None = None
        # W00b:goto 跑在 MissionEngine 上。parts 不给就按 loaded_map/home 现装一组。
        if parts is None and loaded_map is not None:
            parts = build_engine(hal, runs_root=runs_root or (store_dir / "runs"), now_ms=now_ms,
                                 monotonic=monotonic or time.monotonic, map_id=loaded_map[0],
                                 home=home, nav_kind=nav, robot_radius_m=robot_radius_m)
        self.parts = parts
        if getattr(self, "_mgate", None) is not None and getattr(parts, "nav", None) is not None:
            parts.nav.motion_gate = self._mgate             # D74:第一拍就要写声明
        #: 区域(W10):每个几何版本一份,落盘;``_zones`` 是正在用的那一份,``_zones_pending`` 是等狗空闲
        #: 再换的放宽。
        self.zonebook = ZoneBook(store_dir / "zones.json")
        #: 路网(W48):每个几何版本一份,落盘;规划后端按它分段走。
        self.routebook = RouteBook(store_dir / "routenets.json")
        self._route_net: Any = None
        self._zones: ZoneSet | None = None
        self._zones_pending: ZoneSet | None = None
        #: 最近一次收下的巡检命令带的任务修订(R4 运行配置;进程内,重启清空)。
        self._last_patrol: dict[str, Any] | None = None
        self._grid_job: asyncio.Task | None = None
        #: 换图代次(外审 W39-I1):每换一次图加一,规划栅格只装代次还是自己的那一次读的结果
        self._grid_gen = 0
        if parts is not None and hasattr(parts.nav, "on_event"):
            parts.nav.on_event = self._nav_event
        #: 局部避障(W11):感知节点经本机障碍桥(``obs.sock``)给局部栅格;规划后端的守卫用它。
        if obstacles not in ("none", "bridge"):
            raise ValueError(f"obstacles 要是 none 或 bridge,给的是 {obstacles!r}")
        self._obs_srv: Any = None
        self.obs_view: Any = None
        self._obs_state_told = ""
        self._head_told: tuple[str, bool] | tuple[()] = ()
        if obstacles == "bridge":
            if parts is None or not hasattr(parts.nav, "guard"):
                raise ValueError("--obstacles bridge 要配 --nav planned 或 nav2(守卫在规划后端里)")
            from nexwar_agent.obs_server import ObsBridgeServer
            from nexwar_agent.obstacles import (
                ObstacleGuard,
                ObstacleView,
                band_policy_from_env,
                field_band_policy,
            )
            self.obs_view = ObstacleView(monotonic=monotonic or time.monotonic)
            from nexwar_agent import fovmask
            learned = store_dir / fovmask.LEARNED_NAME
            parts.nav.fov_mask = fovmask.load(learned=learned)
            parts.nav.occ_need_fov = True
            if parts.nav.fov_mask is None:
                # 用户 11-20:没有视野表先关遮挡限速,机器人一动起来就自己学(fovmask.Learner)
                log.warning("没有雷达视野表:遮挡限速先关着,走起来自己学(约 %d 帧)",
                            fovmask.AUTO_FRAMES)
                nav = parts.nav

                def fov_done(mask: Any, res: float, frames: int) -> None:
                    try:
                        fovmask.save(learned, mask, res=res, frames=frames, source="auto")
                    except OSError:
                        log.exception("视野表学好了但存不下(下次开机重学)")
                    nav.fov_mask = (mask, res)
                    log.warning("雷达视野表学好了(%d 帧、%d 格看得见,存 %s):遮挡限速打开",
                                frames, int(mask.sum()), learned)

                self.obs_view.fov_learner = fovmask.Learner()
                self.obs_view.fov_done = fov_done
            # 用户 11-20「先暂时默认盲带没人」:没设按 legacy(obstacles.FIELD_DEFAULT_BAND)
            self.obs_view.band_policy = field_band_policy()
            log.warning("看不见的按 %s(%s)", self.obs_view.band_policy,
                        "NEXWAR_GUARD_BAND" if band_policy_from_env() else "缺省:盲带当没人")
            parts.nav.obstacles = self.obs_view
            parts.nav.guard = ObstacleGuard()
            self._obs_srv = ObsBridgeServer(obs_socket or store_dir / "obs.sock", self.obs_view,
                                            monotonic=monotonic or time.monotonic)
        #: W47:Nav2 后端的转接服务端(``nav2.sock``,Nav2 转接节点来连)。
        self._nav2_srv: Any = None
        if parts is not None and hasattr(parts.nav, "nav2_ready"):
            from nexwar_agent.navbridge import NavBridgeServer
            self._nav2_srv = NavBridgeServer(nav2_socket or store_dir / "nav2.sock",
                                             monotonic=monotonic or time.monotonic)
            parts.nav.link = self._nav2_srv
        #: W71:上次报给站点的 Nav2 就绪没有(变了重发能力)。
        self._nav2_told: dict[str, Any] | None = None
        #: W41 全局重定位:拿感知的墙那一层在整张图上套位置(配了避障、定位器才有)。
        from nexwar_agent.globalloc import GlobalLoc
        self.globalloc: GlobalLoc | None = GlobalLoc(self.obs_view) \
            if self.obs_view is not None else None
        self._scan_job: asyncio.Task | None = None
        #: Phase 4:候选位姿的独立核对(人给的位置只当先验):核对手段、后台活、下一次能核的时刻
        from nexwar_agent import prior_verify
        self.verifier = (prior_verifier if prior_verifier is not None
                         else prior_verify.PRODUCTION(self))
        self._verify_job: asyncio.Task | None = None
        #: D54 三维影子(隔离原型;默认关):只旁听生产核对、写记录,不回写任何东西
        from nexwar_agent import shadow3d as _sh3
        self.shadow3d = _sh3.from_env(Path(store_dir) / "runs")
        if self.shadow3d is not None:
            # 3D-P0 D06:有任务 / 换图 / 切版本时不问三维(不跟运动、控制抢 CPU)
            self.shadow3d.busy = lambda: bool(self._busy_reason())
            # 第 3 轮:身份探针(没走钩子的换图 / 后端代次变化,在算期间也能发现)
            self.shadow3d.probe = self._sh_probe
            # 第 4 轮 C5:收结果那一刻的会话(写进记录,分当前有效 / 历史诊断)
            self.shadow3d.session_probe = lambda: self.arbiter.session
        #: 第 4 轮 F:生产 / 基线记录(v3b 的 prod / base 输入;默认关)
        from nexwar_agent import prod_log as _pl
        self._prod_log = _pl.from_env()
        #: 第 3 轮:最近一次真的核过的位姿(局部重定位的先验只从它预测);地图身份缓存
        #: 第 4 轮 A1:``_sh_trusted`` 是**历史可信锚点**(短暂失锁可以留着,只给恢复搜索用);
        #: ``_sh_anchor`` 记它的状态(当前定位可不可信、为什么留 / 丢),跟会话、许可完全分开。
        #: ``_sh_ident`` 不再缓存(第 4 轮 D2:同名清单内容变了要看得见),只为兼容留着。
        self._sh_trusted: Any = None
        self._sh_anchor: dict[str, Any] = {"current": False, "why": "还没有核过的位姿"}
        self._sh_ident: dict[tuple[str, Any], Any] = {}
        #: 第 4 轮 C1:每次定位尝试**建立时**定下的唯一绝对截止(单调钟 ns),各阶段共用
        self._sh_att_deadline: dict[str, int] = {}
        #: 第 4 轮 B7:跟踪期轻量三维核验的周期(秒;0 = 关,默认关)和上一次
        self._sh_track_s = float(os.environ.get("NEXWAR_SHADOW3D_TRACK_S", "0") or 0)
        self._sh_track_last = -math.inf
        #: D63:候选世代 → 定位尝试号(找位置那一步起的号,重定位收下后接着用);候选等待原因的上一次
        self._sh_attempts: dict[int, str] = {}
        self._sh_find_n = 0
        #: 第 4 轮:会话作废的次数 —— 作废即结束这次尝试,之后(哪怕位姿世代没变)另起尝试号
        self._sh_void_n = 0
        self._sh_wait: tuple[int, str] | None = None
        self._verify_next = -math.inf
        #: 工单 10:人给的位置跟定位器稳住的地方对不上时,点云核对的后台活、下一次能核的时刻。
        self._conflict_job: asyncio.Task | None = None
        self._conflict_next = -math.inf
        #: 点云套图连着自动请了几次重定位(定位器又锁回错处就不再请,等人)。
        self._scan_relocs = 0
        #: 上一次自动找到的位置是「先认、交定位器精配」的(贴合度不到 MIN_FIT,真机 11-24):
        #: 稳下来以后的点云核对要到 globalloc.REFINE_FIT(11-25 起 0.4)才算数。
        self._soft_check = False
        #: W68 开机自己找位置:后台活、这一段不可信从什么时候起、找了几次、下一次能找的时刻、
        #: 上次找时什么图,找不到时原因的种类(off_map / ambiguous / no_scan)。
        self._find_job: asyncio.Task | None = None
        self._find_since: float | None = None
        self._find_tries = 0
        self._find_next = -math.inf
        self._find_map: tuple[str, str] | None = None
        self._find_kind = ""
        self._find_seq = 0
        self._find_human = False
        #: 人员检测(W24,决策 39):检测节点经本机人员桥报帧,这里判有没有人、记事件。
        if persons not in ("none", "bridge"):
            raise ValueError(f"persons 要是 none 或 bridge,给的是 {persons!r}")
        self.person_view: Any = None
        self._pers_srv: Any = None
        self._pers_state_told: tuple = ()
        #: 外审 W77-11 #1:人的方向、距离(粗档)上次报的、什么时候报的(最多一秒一次)。
        self._pers_target_told: tuple = ()
        self._pers_target_at = -1e9
        if persons == "bridge":
            from nexwar_agent.pers_server import PersonBridgeServer
            from nexwar_agent.persons import PersonView
            self.person_view = PersonView(
                emit=self._on_person_event,
                monotonic=monotonic or time.monotonic,
                snapshot_dir=persons_snapshots or store_dir / "person-snapshots",
                save_snapshot=self._save_person_snapshot)
            self.person_view.ignore = self._person_ignored     # W41:人员检测忽略区
            # 评审 P5-I5:每帧人员观测记下收到那一刻的定位会话
            self.person_view.session_now = lambda: getattr(self._anchor_now(), "session", None)
            # W74 五期:证据加密配好了(主程序设 evidence_sealed)才留人脸补拍
            self.person_view.faces_ok = lambda: self.evidence_sealed is True
            self._pers_srv = PersonBridgeServer(persons_socket or store_dir / "persons.sock",
                                                self.person_view,
                                                monotonic=monotonic or time.monotonic,
                                                listen=persons_listen, key=persons_key,
                                                peer=persons_peer, frames=self._active_frames)
        #: 每张图上的原点(W00c6f 内审):标的、站点下发时带的都记在这儿,重启先看它(``--home`` 垫底)。
        self.homes = HomeBook(store_dir / "homes.json")
        if parts is not None and loaded_map is not None:
            kept = self.homes.get(*loaded_map)
            if kept is not None:
                parts.home = HomePoint(map_id=loaded_map[0], pose=Pose.from_xy_yaw(*kept),
                                       marked_at_ms=now_ms(), note="W00c6f:机器人上记着的原点")
        # W00c6e:地图位姿来自里程锚定。仿真的里程就是真实位置(按原样);真狗开机要人给一次位置。
        if odom_identity is None:
            odom_identity = self.adapter_id.split("/")[0] == "sim"
        #: 本机定位桥(W09a):配了定位器(``localizer="bridge"``)才有。
        self._locsrv: LocBridgeServer | None = None
        if localizer not in ("anchor", "bridge"):
            raise ValueError(f"localizer 要是 anchor 或 bridge,给的是 {localizer!r}")
        if parts is not None and localizer == "bridge":
            # 地图位姿来自本机桥上的定位器(W09b 的 ROS 节点;仿真是仿真定位器)。
            mono = monotonic or time.monotonic
            # 锚记在盘上(对账 S1):代理重启以后照样拿它核定位器稳住的地方
            src = BridgeLocalizer(monotonic=mono, keep=store_dir / "loc_anchor.json")
            src.on_map(loaded_map)
            self._locsrv = LocBridgeServer(loc_socket or store_dir / "loc.sock", src,
                                           monotonic=mono)
            src.link = self._locsrv
            src.on_corrected = self._loc_corrected
            parts.nav.use_anchor(src)
            self._hook_anchor(src)
        elif parts is not None:
            anchor = OdomAnchor(identity=odom_identity)
            anchor.on_map(loaded_map)
            parts.nav.use_anchor(anchor)
            self._hook_anchor(anchor)
        self.events = EventBook(store_dir / "events.jsonl", boot_id=self.boot_id, now_ms=now_ms)
        self.idem = IdempotencyStore(store_dir / "idempotency.jsonl")
        self.processor = CommandProcessor(
            registration=registration, now_ms=now_ms, idem=self.idem, events=self.events,
            ledger=ResourceLedger(), supported_tasks=self._supported(),
            loaded_map=loaded_map, state_path=store_dir / "state.json",
            task_factory=self._make_task)
        #: 按需推流(W00c5b)。``video_failed`` 进事件簿:断线时留在狗上、重连补投。
        self.video = video
        #: 连续录像(W18,决策 31)。``recording_failed/ok/dropped`` 进事件簿。
        self.recorder = recorder
        if recorder is not None:
            recorder.emit = self.events.emit
        #: halt(W00c5c)当场停车;W00c6a 起先撤导航桥的目标再停 HAL,不依赖引擎。
        self.processor.halt_hook = self._stop_motion
        #: 自主级别(W00c6i):``supervised`` 下 goto/巡检只在有人现场监护时才收,监护过期当场中止。
        if autonomy is None:
            # 没给就按适配器定(W00c6i 内审:默认偏收紧):只有仿真可自主,别的一律要人监护。
            autonomy = "autonomous" if self.adapter_id.split("/")[0] == "sim" else "supervised"
        if autonomy not in ("supervised", "autonomous"):
            raise ValueError(f"autonomy 要是 supervised 或 autonomous,给的是 {autonomy!r}")
        self.autonomy = autonomy
        #: 监护会话(W00c6i 内审:多人各自续、各自放):会话号 → (谁, 见过的最大序号, 监护到什么时候,
        #: 这条记录留到什么时候)。时刻都是单调钟秒。放了的会话留一阵(挡同一会话迟到的旧心跳)。
        self._sessions: dict[str, tuple[str, int, float, float]] = {}
        #: 这一次「没人监护」已经停过车了(不每拍都停一次)。
        self._lapse_stopped = False
        self.processor.supervise_hook = self._supervise
        #: 上装(W21):警灯、警笛、聚光灯、喇叭。不是任务;喇叭的优先级仲裁在 ``DeterDesk`` 里。
        from nexwar_agent.deter import DeterDesk
        self.deter = DeterDesk(self.hal, emit=self.events.emit,
                               monotonic=monotonic or time.monotonic,
                               on_estop=self._payload_estop_pressed)
        # POC 11-05:被挡、有人太近、人多时自己放录好的话术(有那段才放)
        from nexwar_agent.autovoice import AutoVoice
        self.autovoice = AutoVoice(self.deter, monotonic=monotonic or time.monotonic)
        from nexwar_agent.bootvoice import BootVoice
        self.bootvoice = BootVoice(self.deter, monotonic=monotonic or time.monotonic)
        self._bootvoice_at = -1e9
        self._bootvoice_mono = monotonic or time.monotonic
        self.processor.deter_hook = self.deter.handle
        #: 站立、趴下、蹲下(POC 2026-11):适配器报了能做哪几种才接。
        if self.hal.hal_capabilities().postures:
            self.processor.posture_hook = self._on_posture
        #: 全狗限速(W29,站点下雨、雷暴时发):(限多少 m/s, 到哪一刻(单调钟毫秒));None = 没限。
        self._speed_cap: tuple[float, int] | None = None
        self._speed_cap_told: tuple = (None,)              # 起来时没限速:不用多发一次能力
        if self.parts is not None:
            self.processor.speed_cap_hook = self._on_speed_cap
        #: 外审 POC r1 C1:上装急停按钮(竞品转接)本地锁住,站点「恢复」发 ``estop_release`` 解
        if self._payload_estop_ok():
            self.processor.estop_release_hook = self._on_estop_release
        #: 充电桩(W13 外审):此刻在不在桩上(实测;``None`` = 还没读到)、「桩上危险」(出桩、停对桩
        #: 确认不了时 dock 任务挂上,实测离桩稳 5 秒才摘)。会对桩的狗才有运动闸。
        self._on_dock: bool | None = None
        self._dock_hazard = ""
        #: 证据加密(W30b):主程序设;``None`` = 不报(老的装配)。
        self.evidence_sealed: bool | None = None
        #: 工单 9:本机在用的 mqtts 证书(main 填);能力里报它哪天到期,站点按它判「快到期」。
        self.tls_cert: Path | None = None
        self._tls_cache: tuple[Path, float, int | None] | None = None
        #: 异常受力检测(W26,决策 52):适配器报有 IMU 才判。门槛主程序按 ``--force-config`` 换。
        self.force: Any = None
        if self.hal.hal_capabilities().sensing.get("imu"):
            from nexwar_agent.force import ForceWatch
            # 状态落盘(W26 外审 3):重启了照旧锁着、照旧补做没做成的安全动作
            self.force = ForceWatch(path=store_dir / "force.json")
        self._force_told: tuple = ()
        self.processor.force_gate = self._force_gate
        self._dock_clear_ms: int | None = None
        self._dock_told: tuple = ()
        if self.hal.hal_capabilities().recharge_mode != "none":
            self.processor.motion_gate = self._motion_gate
        log.info("自主级别: %s%s", autonomy,
                 "(goto/巡检只在有人现场监护时才收)" if autonomy == "supervised" else "")
        #: 遥控的收帧时刻、帧有效期、租约走单调钟(W00c5c 内部评审):墙钟会被 NTP 往回拨。
        self._mono = monotonic or time.monotonic
        #: D60 黑匣子:默认关(``NEXWAR_BLACKBOX=1`` 才开);只读白名单字段,队列满就丢,不挡这一拍
        self._blackbox = blackbox.from_env()
        #: 发件箱的盘况(W00c5d):随遥测每 ``STORAGE_EVERY_MS`` 带一次;满了不接巡检。
        self._storage = storage_facts
        self._next_storage_ms = 0
        from nexwar_agent.devices import DeviceHealth
        #: 设备健康(W40):随遥测每 ``DEVICES_EVERY_MS`` 带一份(后台收,收好了下一拍带);
        #: 装机入口再补上发件箱那块盘、网络上的设备。
        self.devices: DeviceHealth | None = DeviceHealth(hal=hal, rtk=rtk, recorder=recorder)
        if self._nav2_srv is not None:
            self.devices.nav2 = parts.nav            # W47:设备健康里报 Nav2 就绪没有
        self._next_devices_ms = 0
        self._devices_task: asyncio.Task | None = None
        self._devices_ready = False
        #: 上装主控板的温度、风扇(W46,决策 74;装机入口 :meth:`attach_board` 接上)。
        self.board: Any = None
        #: 暂停 / 接着上传(装机入口接到 ``OutboxPump.set_hold``)。
        self.upload_hold: Callable[[bool], Any] | None = None
        self._shedding = False
        #: 热像镜头被挡(W46;装机入口 :meth:`attach_lens` 接上)。
        self.lens: Any = None
        self._lens_task: asyncio.Task | None = None
        #: W74 四期:被遮挡检测(:class:`~nexwar_agent.cover.CoverWatch`);被遮挡了欠一次撤任务、停车。
        self.cover: Any = None
        self._cover_task: asyncio.Task | None = None
        self._cover_owed = False
        self._cover_told: bool | None = None
        self._link_job: asyncio.Task | None = None
        self._link_down_at: float | None = None
        self._reclaim_left = 0                           # 重连后还要再拿几次控制权
        self._reclaim_at = 0.0
        #: 运动控制权在不在手上(每拍按 HAL 健康更新;None = 还没起来)。11-27 C40221:
        #: 起来时手持遥控器拿着控制权,原来整个代理起不来、站点看着离线;
        #: 现在照常上线,只是不收会让狗动的任务。
        self._control_held: bool | None = None
        self._await_control = False                      # 起来时没拿到:一直等到拿到为止
        self._bridges_owed = False                       # 起来时没连上运控:连上以后补连两个桥
        self.processor.admit_hook = self._admit
        #: 地图(W00c5d 第二部分):正在用的那一张(``MapKeeper``)、录包与重建(``MappingService``)。
        self.maps = maps
        self.mapper = mapper
        #: 发布(W00c5d 第三部分):``ReleaseOps``。
        self.releases = releases
        #: 远程运维(W55;装机入口 :meth:`attach_ops` 接上):日志、诊断、重启、对时、换证书。
        self.ops: Any = None
        #: 升级前检查的外部来源(W00c6d,W08 追加):W09 定位器、W11 感知与外参自检接上之后各挂一个
        #: ``(名字, async () -> SourceCheck)``;现在是空的,清单里那三项写「还没部署」。每个来源最多等
        #: ``PRECHECK_SOURCE_TIMEOUT_S``,炸了、卡住都按不健康(名字按登记的,不信来源自己报的)。
        self.precheck_sources: list[tuple[str, Callable[[], Awaitable[Any]]]] = []
        if self._locsrv is not None:
            # 名字用清单里的 ``localizer``(以前登记成「定位器」:清单里另列一条「定位器尚未部署」)
            self.precheck_sources.append(("localizer", self._loc_health))
        #: 各用各的后台槽:换图、录包、重建、发布。``_switching``:正在载入、切坐标系。
        self._map_job: asyncio.Task | None = None
        self._rec_job: asyncio.Task | None = None
        self._build_job: asyncio.Task | None = None
        self._release_job: asyncio.Task | None = None
        #: 正在装的那一版走到哪一步(真机 11-25 进度条):``{name, stage, pct}``;没在装是 None。
        self._release_step: dict[str, Any] | None = None
        self._release_step_sent: tuple[str, int, float] = ("", -1, 0.0)
        self._switching = False
        #: 切版本、退版本收下了、马上要重启:什么都不再接(W00c5d 第三部分内部评审:
        #: 这几秒里收下的任务会被重启掐掉)。切不成就放开。
        self._restarting = False
        #: W55:结果未知的特权请求的那条查结果任务。
        self._ops_watch: asyncio.Task | None = None
        self._paused_task: asyncio.Task | None = None
        #: 录包时的轨迹(W00c6h);``_trail_on``:上一拍在不在录(录包开始那一拍清空)。
        self.trail = MappingTrail()
        self._trail_on = False
        #: 录包那个后台槽正在做的是开还是停(W00c6h 内审:开录要十几秒,这段时间报 ``starting``)。
        self._rec_action = ""
        #: 发件箱隔离的文件重新排上(站点改了规矩之后,管理员让它再传一次);主程序接上。
        self._outbox_retry: Callable[[], int] | None = None
        #: W42:本机配网服务(``bindlink.BindLink``;WiFi 状态、解绑、确认换 WiFi)。主程序接上。
        self.bind: Any = None
        #: W30b 外审 1:发件箱里封不上、扣着不传的明文证据(件数, 原因);主程序接上(配了证据加密才接)。
        self._unsealed: Callable[[], tuple[int, str]] | None = None
        self._unsealed_told = 0
        self.processor.map_hook = self._map_command
        #: 丢掉的遥控帧计数(不合契约的)。
        self.teleop_malformed = 0
        if video is not None:
            video.emit = self.events.emit
            self.processor.video = video
        self.transport = GuardedTransport(transport, TopicAcl(self.topics),
                                          after_connect=self._flush_reconnect)
        self.online = False
        self._reconnect_pending = False
        self._went_offline = False
        self._last_status_wire: dict | None = None
        self._next_telemetry_ms: int | None = None
        self._next_pose_log_ms = 0
        #: 规划路径上报(运营可视化):限频、抽稀、有界。
        self._nav_report = NavPathReporter()
        self._started = False
        #: HAL 碰过没有(connect 调过就算,哪怕它抛了)。close() 据此决定要不要收 HAL。
        self._hal_touched = False
        #: 上一次报出去的 HAL 故障集合(W00c5a):变了才发一条 ``robot_fault``。**起来第一拍总发一次
        #: 全集**(``None``):站点记着的可能是重启前的故障(比如「跌倒」),不发的话它永远清不掉,
        #: 下一次跌倒就认不出来(W00c5a 内部评审阻断)。
        self._last_faults: tuple[Fault, ...] | None = None
        self._faults_error = ""
        self._closed = False
        #: 命令按到达顺序串行处理:QoS 1 的重复可能几乎同时到,处理里一旦有 await,两条都会
        #: 先通过幂等查询。
        self._cmd_lock = asyncio.Lock()

    # ------------------------------------------------------------ 合成

    def _supported(self) -> set[str]:
        caps = self.hal.hal_capabilities()
        kinds = ({"goto", "patrol"} if (self.loaded_map is not None and caps.max_vx > 0)
                 else set())
        if self._planned and not self.parts.nav.plan_ok:
            kinds -= {"goto", "patrol"}            # W10:规划后端没有规划栅格,不宣告能自主
        if caps.max_vx > 0:
            kinds.add("teleop")                    # W00c5c:遥控不要地图
        if self._standoff_ok():
            kinds.add("standoff")                  # W25:要规划后端(避障守卫、禁行区)+ 人员检测
            if "goto" in kinds:
                kinds.add("follow")                # W74:跟人 = 一段段 goto + 人员检测
        if caps.recharge_mode != "none":
            kinds.add("dock")                      # W13:HAL 会对桩(厂家回充;以后自己认二维码)
        return kinds

    def _standoff_ok(self) -> bool:
        return (self._planned and self.obs_view is not None and self.person_view is not None
                and self.hal.hal_capabilities().max_vx > 0)

    def _follow_task(self) -> Any:
        cur = self.processor.current
        return cur if cur is not None and cur.kind == "follow" and not cur.done else None

    def _follow_caps(self) -> dict[str, Any]:
        t = self._follow_task()
        if t is None:
            return {"state": "idle"}
        return {**t.caps(), "task_id": t.task_id}

    def _standoff_task(self) -> Any:
        cur = self.processor.current
        return cur if cur is not None and cur.kind == "standoff" and not cur.done else None

    def _standoff_here(self) -> tuple[float, float, float] | None:
        """保持距离:此刻的地图位姿;定位不可信回 ``None``(拴绳、禁行区都查不了,不退)。"""
        nav = self.parts.nav
        est = nav.anchor.estimate(nav._odom_pose)
        ok = getattr(nav.anchor, "ok", None)
        if est is None or (callable(ok) and not ok(getattr(nav, "odom_ok", True))):
            return None
        return (est.x, est.y, est.yaw)

    def _active_frames(self) -> tuple[str, dict] | None:
        """跨板人员桥推给检测节点的外参(``地图号:版本``, ``frames.json`` 的内容);
        没图、没外参回 None。"""
        if self.maps is None:
            return None
        ref = self.maps.active()
        if ref is None:
            return None
        path = self.maps.dir_of(ref) / "frames.json"
        if not path.is_file():
            return None
        return f"{ref.map_id}:{ref.version}", json.loads(path.read_text("utf-8"))

    def _on_person_event(self, kind: str, data: dict[str, Any]) -> None:
        """人员检测的事件照发;POC 11-06:确认看见人(``person_seen``)有竞品云台就转过去。"""
        self.events.emit(kind, data)
        if kind != "person_seen":
            return
        pv, deter = self.person_view, getattr(self, "deter", None)
        b = pv.bearing() if pv is not None else None
        if b is None or deter is None:
            return
        try:
            asyncio.get_running_loop().create_task(deter.aim_at(b))
        except RuntimeError:
            pass                                       # 没在事件循环里(测试):不转

    def _person_ignored(self, bearing_deg: float, range_m: float) -> bool:
        """检测到的人(狗身系:方向°、距离 m)落在正用着的那张图的人员忽略区里(W41)。定位不可信、没有
        忽略区:不忽略。"""
        zs = self._zones
        if zs is None or self.parts is None or self.loaded_map != (zs.map_id, zs.map_version):
            return False
        zones = zs.ignore()
        if not zones or not hasattr(self.parts.nav, "_odom_pose"):
            return False
        here = self._standoff_here()
        if here is None:
            return False
        from nexwar_contract.zones import point_in_polygon
        a = here[2] + math.radians(bearing_deg)
        x, y = here[0] + range_m * math.cos(a), here[1] + range_m * math.sin(a)
        return any(point_in_polygon(x, y, z.polygon) for z in zones)

    def _hard_zones(self) -> list[Any]:
        """遥控要守的硬禁区(决策 65):正在用的那一份**加上**等着换的那一份(放宽的等空闲才换,遥控
        算忙;又加了硬禁区又删了别的那种「又紧又松」也在等 —— 两份都守,往严里取)。跟导航守不守
        (``--nav straight`` 也守)无关。"""
        out: list[Any] = []
        for zs in (self._zones, self._zones_pending):
            if zs is not None and self.loaded_map == (zs.map_id, zs.map_version):
                out.extend(zs.hard())
        return out

    def _teleop_locate(self, odom: tuple[float, float, float]) -> tuple[Any, bool, str]:
        """遥控守硬禁区要的位置:``(估计, 可不可信, 为什么不可信)``。可信 = 定位来源说可信、
        里程新鲜、位置就在正用着的这张图上。"""
        if self.parts is None or self.loaded_map is None:
            return None, False, "没有加载地图"
        nav = self.parts.nav
        odom_ok = bool(getattr(nav, "odom_ok", True))
        est = nav.anchor.estimate(odom)
        if est is None:
            return None, False, nav.anchor.why_not(odom_ok) or "尚未设位置"
        if (est.map_id, est.map_version) != self.loaded_map:
            return est, False, "位置不在正用着的此地图上"
        if not nav.anchor.ok(odom_ok):
            return est, False, nav.anchor.why_not(odom_ok) or "定位不可信"
        return est, True, ""

    def _backoff_check(self, vx: float, wz: float) -> Any:
        """往后退的那一拍过不过守卫(保持距离、跟人共用)。外审 11-14:里程实测的运动
        (还没停下来的那段)也查。"""
        nav = self.parts.nav
        return nav.guard.check(vx, wz, nav._v_meas, nav.obstacles, nav._odom_pose,
                               w_now=(nav._w_meas,), moving=((nav._v_meas, nav._w_meas),))

    def _standoff_nogo(self, x: float, y: float, d: float) -> str:
        """地图上 (x, y) 离禁行区不到 ``d`` 米、或者出了地图(外审 W77-1 #1):回原因。"""
        nav = self.parts.nav
        z = nav.nogo_near(x, y, d)
        if z is not None:
            return f"再退就碰禁行区「{z.label or z.id}」"
        off = getattr(nav, "off_map", None)
        if callable(off) and off(x, y):
            return "再退就出地图"
        return ""

    def _make_task(self, cmd: Command) -> Task:
        if cmd.kind == "teleop":
            from nexwar_agent.tasks.teleop import TeleopTask
            from nexwar_agent.zone_guard import TeleopZoneGuard
            from nexwar_contract.teleop import parse_teleop_grant, parse_teleop_speed
            epoch, operator, ttl = parse_teleop_grant(cmd.payload)
            vmax = parse_teleop_speed(cmd.payload)
            guard = TeleopZoneGuard(zones=self._hard_zones, locate=self._teleop_locate,
                                    deadband_vx=self.hal.hal_capabilities().deadband_vx)
            return TeleopTask(task_id=cmd.task_id, lease_epoch=epoch, operator=operator,
                              lease_ttl_ms=ttl, hal=self.hal, now_ms=self._mono_ms,
                              video_live=self._video_live, events=self.events,
                              priority=cmd.priority, zone_guard=guard, max_vx_mps=vmax)
        if cmd.kind == "dock":
            from nexwar_agent.tasks.dock import DockTask
            from nexwar_contract.charging import parse_dock
            return DockTask(task_id=cmd.task_id, req=parse_dock(cmd.payload), hal=self.hal,
                            now_ms=self._mono_ms, priority=cmd.priority,
                            on_hazard=self._set_dock_hazard)
        if cmd.kind == "standoff":
            from nexwar_agent.tasks.standoff import StandoffTask
            from nexwar_contract.standoff import parse_standoff
            return StandoffTask(
                task_id=cmd.task_id, req=parse_standoff(cmd.payload), hal=self.hal,
                now_ms=self._mono_ms, target=self.person_view.target,
                check=self._backoff_check, here=self._standoff_here, nogo=self._standoff_nogo,
                priority=cmd.priority, stamp=self._relative_stamp)
        assert self.parts is not None, "有 loaded_map 就一定装了引擎"
        if cmd.kind == "follow":
            from nexwar_agent.tasks.follow import FollowTask
            from nexwar_agent.tasks.standoff import Backoff
            from nexwar_contract.follow import parse_follow
            assert self.loaded_map is not None
            # 用户 11-15:人走近就退(退法同保持距离,过守卫、不进禁行区)
            backoff = Backoff(check=self._backoff_check, here=self._standoff_here,
                              nogo=self._standoff_nogo)
            return FollowTask(task_id=cmd.task_id, req=parse_follow(cmd.payload), parts=self.parts,
                              events=self.events, now_ms=self._mono_ms, wall_ms=self._now,
                              targets=self.person_view.targets, here=self._standoff_here,
                              map_ref=self.loaded_map, priority=cmd.priority,
                              hal=self.hal, backoff=backoff, stamp=self._relative_stamp)
        if cmd.kind == "patrol":
            from nexwar_agent.tasks.patrol import PatrolTask
            from nexwar_contract.mission import parse_mission
            mission = parse_mission(cmd.payload["mission"])
            self._note_patrol(cmd, mission)
            return PatrolTask(task_id=cmd.task_id, mission=mission,
                              parts=self.parts, events=self.events, now_ms=self._now,
                              priority=cmd.priority)
        target = MapPose.from_wire(cmd.payload["target"])
        return EngineGotoTask(task_id=cmd.task_id, target=target,
                              max_speed_mps=cmd.payload.get("max_speed_mps"), parts=self.parts,
                              events=self.events, now_ms=self._now, priority=cmd.priority,
                              photo=cmd.payload.get("photo"),
                              charge=cmd.payload.get("charge") is True,
                              homing=cmd.payload.get("homing") is True)

    def _note_patrol(self, cmd: Command, mission: Any) -> None:
        """记下这趟巡检命令带的任务修订(R4):站点给了 ``mission_rev`` 就原样记;老站点没给就按收到的
        任务定义自己算(同一个函数,站点要是也算,两边一样)。"""
        from nexwar_contract.digest import canonical_digest
        rev = cmd.payload.get("mission_rev")
        if not isinstance(rev, str) or not 0 < len(rev) <= 64:
            rev = canonical_digest(cmd.payload.get("mission"))
        self._last_patrol = {"task_id": cmd.task_id, "mission": mission.mission,
                             "map_version": mission.map_version, "rev": rev}
        # 不马上重发能力(巡检起跑的路径上不加事):站点在下一次能力发布时看到(换图、区域改、重连)

    def _admit(self, cmd: Command) -> str:
        """发件箱满了(盘到停止水位或发件箱到上限)不接巡检 —— 绝不删没传完的来腾地方。
        事件派遣的 ``goto``、遥控不拍照、不产生文件,照接。正在换图时不接自动任务(遥控照接)。"""
        if self._restarting:
            return "restarting"
        if cmd.kind == "teleop" and self.robot_model is not None \
                and not self.profile_status.teleop_ok:
            # MP-CORE-01:机型声明了、但运动 / 停车能力没核实(或没档案)→ 不给默认遥控
            return f"profile: {self.profile_status.teleop_why}"[:200]
        if cmd.kind in _CONTROL_KINDS and self._control_held is False:
            # 11-27:在线但控制权在手持遥控器(或别的程序)那儿:站点也会拦,
            # 这里兜底(站点拿到的状态可能是旧的)
            return "no_control: 未就绪:控制权不在站点(手柄或别的程序在控制):交还之后再派"
        if cmd.kind in _AUTONOMOUS_KINDS and self.autonomy == "supervised" \
                and not self._supervised_now():
            return "unsupervised"                 # W00c6i:没人现场监护,真狗不自己动
        if cmd.kind in ("goto", "patrol", "follow") and self._map_busy():
            return "map_switching"
        if cmd.kind in _AUTONOMOUS_KINDS and self._loc_unconfirmed():
            # 用户 11-27:自动找到的位置可疑(图上另一处也很像),人确认之前不自己走
            return f"loc_unconfirmed: {self._loc_unconfirmed()}"[:200]
        if cmd.kind in _AUTONOMOUS_KINDS and self.parts is not None and self._head_key()[1]:
            return "head_not_forward"             # W11a、W09i:头尾不知道,或狗尾为前但后面看不清
        if cmd.kind in ("goto", "patrol", "standoff", "follow"):
            hot = self._overheat_refusal(cmd.kind)
            if hot:
                return hot
        if cmd.kind != "patrol" or self._storage is None:
            return ""
        f = self._storage()
        return "storage_full" if f is not None and f.full() else ""

    # ------------------------------------------------------------ 上装过热(W46,决策 74)

    def attach_board(self, board: Any) -> None:
        """接上板子温度监视:事件进事件簿,设备健康带上,引擎从设备桥拿过热级别(危急 → 回原点)。"""
        self.board = board
        board.emit = self.events.emit
        if self.devices is not None:
            self.devices.board = board
        if self.parts is not None and hasattr(self.parts.device, "overheat"):
            self.parts.device.overheat = lambda: (board.level, board.reason)

    def attach_lens(self, lens: Any) -> None:
        """接上热像镜头检测:事件进事件簿,设备健康带上。"""
        self.lens = lens
        lens.emit = self.events.emit
        if self.devices is not None:
            self.devices.lens = lens

    def attach_cover(self, cover: Any) -> None:
        """接上被遮挡检测(W74 四期):事件进事件簿;被遮挡了撤会动的任务、停车、不收新的。"""
        self.cover = cover
        cover.emit = self.events.emit
        cover.on_change = self._on_cover

    def _on_cover(self, covered: bool) -> None:
        if covered:
            self._cover_owed = True

    async def _cover_check(self) -> None:
        try:
            await self.cover.step()
        except asyncio.CancelledError:
            raise
        except Exception:                         # 遮挡检测出毛病不许带走代理
            log.exception("被遮挡检测这一次炸了")

    async def _watch_fault_latch(self) -> None:
        """SF4 阶段 4:故障锁存(锁没锁、世代、落盘错、故障来源)变了就重发能力 —— 站点按世代号
        核确认请求,看的得是新的。"""
        fl = self.fault_latch
        self._fault_state_now()                       # 致命故障在就锁上(不等运动许可那一拍)
        if fl.latched is not None:                    # D52:停稳没有(确认入口要看)
            try:
                self._stopped_now = bool(await self.hal.stopped())
            except Exception:
                log.exception("问运控停了没有出错(故障确认入口按不知道算)")
                self._stopped_now = None
        now = (fl.latched, fl.gen, fl.store_error, self._device_fault_contract(),
               tuple(self._ack_blockers()))
        if now != self._latch_told and self.transport.connected:
            self._latch_told = now
            await self._publish_caps()

    async def _watch_cover(self) -> None:
        if self.cover is None:
            return
        if self._cover_told != self.cover.covered and self.transport.connected:
            self._cover_told = self.cover.covered          # 能力变了:这一拍发给站点
            await self._publish_caps()
        if self._cover_owed:
            from nexwar_agent.commands import _MOTION_KINDS
            why = "机器人被遮挡"
            try:
                await self.processor.abort_kinds(_MOTION_KINDS, why)
                await self._stop_motion()
                cur = self.processor.current
                if cur is None or cur.done or cur.kind not in _MOTION_KINDS or cur.aborting:
                    self._cover_owed = False
            except Exception:
                log.exception("被遮挡:撤任务、停车没成(下一拍再来)")
        if self.cover.due() and (self._cover_task is None or self._cover_task.done()):
            # 取图要起 ffmpeg:放后台,不卡这一拍
            self._cover_task = asyncio.get_running_loop().create_task(self._cover_check())

    async def _lens_check(self) -> None:
        try:
            await self.lens.step()
        except asyncio.CancelledError:
            raise
        except Exception:                         # 镜头检测出毛病不许带走代理
            log.exception("热像镜头检测这一次炸了")

    def _overheat_refusal(self, kind: str) -> str:
        """过热时不接的:降负载起不接新的建图(录包、重建);危急不接新的自主任务(对桩、遥控照接)。"""
        lvl = getattr(self.board, "level", "ok")
        if kind in ("mapping", "map_build") and lvl in ("shed", "critical"):
            return "overheat"
        if kind in ("goto", "patrol", "standoff", "follow") and lvl == "critical":
            return "overheat"
        return ""

    async def _watch_board(self) -> None:
        if self.board is None:
            return
        try:
            await self.board.step()
        except Exception:                               # 读温度出毛病不许带走这一拍
            log.exception("板子温度这一拍炸了")
        if self.board.level == "critical":
            # 外审 R1:保持距离不归引擎管(引擎那边自己结束这一趟、回原点),
            # 危急时这一拍就让它收尾(停下)
            cur = self._standoff_task()
            if cur is not None and not cur.aborting:
                log.warning("上装严重过热:保持距离收尾(%s)", self.board.reason)
                try:
                    await cur.abort("overheat")
                except Exception:
                    log.exception("过热时让保持距离收尾没成")
        shed = self.board.level in ("shed", "critical")
        if shed == self._shedding:
            return
        self._shedding = shed
        log.warning("上装%s:%s", "过热,降负载(停热像录像、暂停上传、不接新建图)" if shed
                    else "温度回来了,恢复热像录像和上传", self.board.reason)
        if self.recorder is not None and hasattr(self.recorder, "hold"):
            try:
                self.recorder.hold({"thermal"} if shed else set())
            except Exception:
                log.exception("热像录像停 / 恢复没成")
        if self.upload_hold is not None:
            try:
                self.upload_hold(shed)
            except Exception:
                log.exception("上传暂停 / 恢复没成")

    # ------------------------------------------------------------ 地图(W00c5d 第二部分)

    async def _load_active_map(self) -> None:
        """起来时(连站点之前):狗上有站点下发过的正在用的那张图,**先完整校验**(W09g,在线程里算
        哈希),过了交给适配器载入,就用它(覆盖 ``--map``)。校验不过见 :meth:`_map_integrity_failed`
        (不退回 ``--map``);载不进去就照旧用 ``--map``,并发一条 ``map_load_failed`` 让站点知道。"""
        if self.maps is None:
            return
        from nexwar_agent.maps import MapIntegrityError
        try:
            ref = await asyncio.to_thread(self.maps.verify_active)
        except Exception as exc:  # noqa: BLE001 —— 什么错都按「坏了」收,不让代理起不来(内审阻断 1)
            self._map_integrity_failed(exc if isinstance(exc, (MapIntegrityError, OSError))
                                       else MapIntegrityError(f"{type(exc).__name__}: {exc}"))
            return
        if ref is None:
            return
        if self._locsrv is not None:
            why = prior_missing(f.name for f in ref.files)
            if why:                       # 定位器要读的先验不在清单里:没校验过(内审小 1)
                self._map_integrity_failed(MapIntegrityError(
                    f"正在用的图 {ref.map_id}:{ref.version}:{why},配了定位器的机器人不可用"))
                return
        if self._locsrv is not None:                  # 配了定位器:换图不经 HAL(W09c 决定 6)
            self._switch_map(ref)
            return
        loader = getattr(self.hal, "load_map", None)
        if loader is None:
            return
        try:
            await asyncio.wait_for(loader(ref.map_id, ref.version, self.maps.dir_of(ref)),
                                   LOAD_MAP_TIMEOUT_S)
        except Exception as exc:
            log.exception("起来时载入正在用的图 %s:%s 失败,照旧用 --map", ref.map_id, ref.version)
            self.events.emit("map_load_failed", {"map_id": ref.map_id, "version": ref.version,
                                                 "reason": f"{type(exc).__name__}: {exc}"[:200]})
            return
        self._switch_map(ref)

    def _map_integrity_failed(self, exc: BaseException) -> None:
        """正在用的图校验不过(W09g):不载 HAL 地图、不给定位器先验,**也不退回 ``--map``** —— 站点以为
        狗在它下发的那张图上。没有图:不报 goto、巡检、设位置、标原点,锚定与定位器作废。代理照常起来
        连站点:叫停、遥控、日志、换图(站点再发一次同一版就是修)都能用。"""
        decl = self.maps.active() if self.maps is not None else None
        self.map_problem = str(exc)[:200] or type(exc).__name__
        log.error("正在用的图校验不过,不载、不宣告能自主:%s", self.map_problem)
        self.loaded_map = None
        self.processor.loaded_map = None
        self.processor.supported = self._supported()
        self._rtk_check.on_map(None)
        if self.parts is not None:
            self.parts.nav.anchor.on_map(None)
        data: dict[str, Any] = {"reason": self.map_problem}
        if decl is not None:
            data |= {"map_id": decl.map_id, "version": decl.version}
        self.events.emit("map_integrity_failed", data)

    def _map_busy(self) -> bool:
        """正在**换**图(载入、切坐标系)那一小段:这时候不接自动任务。下载、重建都不算。"""
        return self._switching

    @staticmethod
    def _running(job: asyncio.Task | None) -> bool:
        return job is not None and not job.done()

    def _tls_expires_ms(self) -> int | None:
        """在用证书哪天到期(毫秒);读不了是 None。按文件修改时间缓存(换证书重启代理也会重读)。"""
        p = self.tls_cert
        if p is None:
            return None
        try:
            mtime = Path(p).stat().st_mtime
        except OSError:
            return None
        c = self._tls_cache
        if c is not None and c[0] == Path(p) and c[1] == mtime:
            return c[2]
        end: int | None = None
        try:
            import ssl
            info = ssl._ssl._test_decode_cert(str(p))    # type: ignore[attr-defined]
            end = int(ssl.cert_time_to_seconds(info["notAfter"]) * 1000)
        except Exception:                                  # noqa: BLE001 - 读不了就不报
            log.warning("读不了本机证书 %s 的到期时间", p)
        self._tls_cache = (Path(p), mtime, end)
        return end

    def _tasks_idle(self) -> bool:
        cur = self.processor.current
        return (cur is None or cur.done) and not self.processor.pending

    def _save_person_snapshot(self, path: Path, camera: str) -> str:
        """看到人的截图(W24)存成一趟只有一张照片的归档,跟别的归档一样传站点。**归到最近一趟事件任务
        名下**(到拦截点的 goto):手机看那条入侵告警的现场时,跟到了拍的那张一起看得到。没有事件任务
        就归到 ``persons``。回那一趟的名字(空 = 没存成)。"""
        from nexwar_agent.engine.archive import RunArchive
        from nexwar_contract.mission import Mission, MissionWaypoint, Policy
        if self.parts is None:
            return ""
        name = "persons"
        procs = self.processor
        for t in [procs.current, *reversed(procs.finished)]:
            if t is not None and t.task_id.startswith(INCIDENT_TASK_PREFIX):
                name = t.task_id
                break
        data = path.read_bytes()
        eng = self.parts.engine
        suffix = getattr(eng, "run_suffix", None)
        mission = Mission(mission=name, map_id=(self.loaded_map or ("-",))[0],
                          waypoints=(MissionWaypoint(name="person", pose=Pose.from_xy_yaw(0, 0)),),
                          policy=Policy(photo_optional=True))
        arch = RunArchive(eng._runs_root, mission, suffix=suffix() if suffix else "")
        try:
            arch.save_photo("person", camera, data)
            arch.write_manifest(getattr(eng, "_fingerprint", {}) or {},
                                {"result": "done", "kind": "person_snapshot"})
        finally:
            arch.close()
        try:
            path.unlink()                       # 存进归档了:检测节点的截图目录不留
        except OSError:
            pass
        return name

    def attach_ops(self, desk: Any) -> None:
        """W55:接上远程运维(:class:`nexwar_agent.ops.OpsDesk`);它要问「在不在忙」就问这里。"""
        desk.busy = self._busy_reason
        self.ops = desk

    def _extra_tasks(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if self.ops is not None:
            out.update(self.ops.kinds())            # W55 远程运维
        cams = getattr(self.video, "cameras", None)
        if callable(cams):
            # W40:这只狗有哪几路能看(上装 V1.2 多一路热像)。不报的老狗,站点当它有前后两路
            out["video"] = {"cameras": list(cams())}
        if self.maps is not None and (self._locsrv is not None
                                      or getattr(self.hal, "load_map", None) is not None):
            # 正在用的图校验不过的原因(W09g 内审再议):告警被人手动解决之后,单狗视图里还看得到
            out["map_activate"] = {"problem": self.map_problem} if self.map_problem else {}
        if self.mapper is not None:
            out["mapping"] = {"live": True}     # W09c2:能边走边建(站点据此放行带版本的开录)
            out["mapping_trail"] = {}           # W00c6h:录包时的轨迹(手机画哪儿走过了)
            if callable(getattr(self.mapper, "preview", None)):
                out["mapping_preview"] = {}     # W09f:边走边建时的预览(手机看正在长的图)
            out["map_build"] = {}
        if self.recorder is not None:
            out["recording"] = self.recorder.caps()  # W18:在录哪几路、一段多长(站点、手机据此显示)
        if self.releases is not None:
            # 站点据此显示每台狗在跑哪一版。
            cur = self.releases.current()
            out["release_install"] = {"current": cur}
            build = getattr(self.releases, "build_of", lambda _n: None)(cur)
            if build is not None:
                out["release_install"]["build"] = build   # 真机 11-25:网页、App 写「build 35」
            out["release_activate"] = {}
            out["release_rollback"] = {}
            out["release_precheck"] = {}        # W00c6d:升级前检查,清单在回执里
        if self.mapper is not None and getattr(self.mapper, "log_dir", None) is not None:
            out["proc_log"] = {}                # W00c6g:录包、重建子进程的日志(列表、尾巴)
        if self.parts is not None and self.loaded_map is not None:
            # W00c6e:设位置(里程锚定)。真狗要人给位置;仿真按原样,也收(测试挪坐标用)。
            out["relocalize"] = {"needs_pose": not self.parts.nav.anchor.identity}
            if self._global_ok():
                out["relocalize"]["global"] = True        # W41:能「自动找位置」(点云套全图)
            # W00c6f:在当前位置标原点(定位不好就拒);W13a:也能只标待命点(不动原点)
            out["mark_home"] = {"standby": True}
            # SF4:致命故障消了以后的人工确认(锁存着才有内容)
            fl = self.fault_latch
            src = self._device_fault_contract()
            blockers = self._ack_blockers()
            out["fault_ack"] = {"latched": fl.latched is not None, "items": fl.latched or "",
                                "gen": fl.gen, "instance": fl.instance,
                                "store_error": fl.store_error, "source": src,
                                # D52:哪一类锁存、此刻能不能确认、挡着的是什么(界面照这个显示)
                                "category": self._latch_category(),
                                "ack_ready": fl.latched is not None and not blockers,
                                "blockers": blockers,
                                # D64 / R8b:本机记录里的上一个进程(站点按启动记录核连续)
                                "prev": fl.prev_instance or None,
                                "prev_state": fl.prev_state or None,
                                "continuity": fl.latched == _FL.CONTINUITY_WHY}
            out["fault_continuity"] = {}
            # 记下发出去的是哪个状态:_watch_fault_latch 只在真变了时重发(不白白重发一遍能力)
            self._latch_told = (fl.latched, fl.gen, fl.store_error, src, tuple(blockers))
            # W17:goto 到了能拍一张(事件派遣的现场照片,跟巡检点位的照片一样归档、传站点)。只报配了
            # 取流的相机;一路都没有就不报(站点不带 photo)。
            from nexwar_contract.mission import CAMERAS
            cams = [c for c in self.parts.engine.cameras if c in CAMERAS]
            if cams:
                out["goto_photo"] = {"cameras": cams}
            # W11a、W09i:头尾方向、这会儿能不能自己走(站点据此派不派会自己走的任务)
            head, blocked = self._head_key()
            out["head"] = {"direction": head, "autonomy": not blocked}
            # W10:区域修订号、守不守(直线桥不守禁行区)、能不能规划。站点按它补发、拒派。
            nav = self.parts.nav
            # teleop_hard(决策 65):这台狗遥控时守硬禁区(老狗不报,站点据此提醒操作的人)
            # erase(地图台账 44):认得抹掉区(老狗不报,站点发给它时换成同一块禁行区)
            z: dict[str, Any] = {"rev": self._zones.revision if self._zones else 0,
                                 "enforced": self._planned, "teleop_hard": True, "erase": True,
                                 "ignore": True}
            if self._zones_pending is not None:
                z["pending_rev"] = self._zones_pending.revision
            if self._planned:
                z["plan_ok"] = bool(nav.plan_ok)
                if nav.plan_problem:
                    z["problem"] = nav.plan_problem
            out["zones_set"] = z
            if self._planned:
                # W48:路网修订号(站点按它补发)、几个点
                rn = self._route_net
                out["route_net_set"] = {"rev": rn.revision if rn else 0,
                                        "nodes": len(rn.nodes) if rn else 0}
        rc = self._running_config()
        if rc is not None:
            out["running_config"] = rc
        if self.obs_view is not None:
            # W11:避障能不能用(``ok`` 才派会自己走的任务);外参自检没过带原因
            o: dict[str, Any] = {"state": self.obs_view.state(), "rear": self.obs_view.rear}
            if self.obs_view.reason:
                o["reason"] = self.obs_view.reason[:200]
            if self.obs_view.frames:
                o["stamp_ok"] = self.obs_view.stamp_trusted   # 外审 11-14:帧龄可不可信
            fv = self._fov_caps()
            if fv is not None:
                o["fov"] = fv
            out["obstacles"] = o
        n2 = self._nav2_caps()
        if n2 is not None:
            out["nav2"] = n2        # W71:Nav2 起没起来(不就绪时机器人退回自己的规划,照样能走)
        if self._storage is not None:
            out["outbox_retry"] = {}
        if self.bind is not None:
            out["unbind"] = {}                         # W42:解绑 = 恢复出厂(配网服务清机)
            out["wifi_confirm"] = {}                   # W42 §6:站点确认 / 不同意换 WiFi
        if self.rtk is not None:
            out["rtk"] = {"source": self.rtk.kind}  # W09e:站点、手机据此显示 RTK
        if self.person_view is not None:
            out["persons"] = self.person_view.caps()  # W24:人员检测在不在看(站点据此联动驱离)
        if self._standoff_ok():
            out["standoff"] = self._standoff_caps()   # W25:在不在守、在不在退、是不是无路可退
        if self._standoff_ok() and "follow" in self._supported():
            out["follow"] = self._follow_caps()       # W74:在不在跟、在不在回最后位置
        if self.parts is not None:
            out["speed_cap"] = self._speed_cap_caps()  # W29:全狗限速(站点下雨、雷暴时发)
        if self._payload_estop_ok():
            out["estop_release"] = self._estop_caps()  # 外审 POC C1:站点恢复时带代次发解锁
        if self.hal.hal_capabilities().recharge_mode != "none":
            out["dock"] = self._dock_caps()         # W13:会对桩;在不在桩上、桩上危险
        if self.evidence_sealed is not None:
            out["evidence"] = {"sealed": self.evidence_sealed}   # W30b:没封站点报 P2
        if self.cover is not None:
            # W74 四期:被遮挡(站点按它对账报 P1、开声光)
            out["cover"] = {"state": "covered" if self.cover.covered else "ok"}
        else:
            # 外审 r1:没开遮挡检测(定位器不报雷达被挡、或不是 RTSP 相机)要说出来
            out["cover"] = {"state": "off"}
        if self.force is not None:
            out["force"] = self.force.caps()        # W26:翻倒、被抱起来(站点按它对账报 P1)
        end = self._tls_expires_ms()
        if end is not None:
            out["tls"] = {"expires_ms": end}         # 工单 9:续签了没换上,站点照这个报
        # 商业化 A7:兼容级别、旁路进程的协议号(站点据此报「狗太老」「站点太老」)
        from nexwar_contract.compat import AGENT_LEVEL
        compat: dict[str, Any] = {"level": AGENT_LEVEL}
        hello = getattr(getattr(self.hal, "_b", None), "_hello", None)   # 真狗适配器的旁路握手
        if getattr(hello, "proto", None) is not None:
            compat["sidecar_proto"] = hello.proto
        out["compat"] = compat
        deter = self.deter.caps()
        if deter is not None:
            out["deter"] = deter                    # W21:接了哪几路上装、能放哪些话术
            # 真机 11-25:跟人有关的自动话术此刻放不放(站点按布防 / 静音发 ``auto_voice``)
            out["auto_voice"] = {"person": bool(self.autovoice.person)}
        postures = self.hal.hal_capabilities().postures
        if postures:
            out["posture"] = {"modes": list(postures)}   # POC:站起、趴下、蹲下
        return out

    def _running_config(self) -> dict[str, Any] | None:
        """狗**实际在跑**的配置(R4,能力里的 ``running_config``):地图号与版本、地图内容摘要(取自
        ``active.json`` 里的清单 —— 不重新读文件)、正在守的那份区域的修订与内容摘要(R3)、最近一趟
        巡检命令带的任务修订、本地库里留着哪几版(R5:回退不用重新下载)、换图要不要等定位器确认。
        站点拿它跟自己登记的比,对不上不派自主任务。没加载地图 → ``None``。"""
        if self.loaded_map is None:
            return None
        from nexwar_contract.maps import map_digest
        from nexwar_contract.zones import zones_digest
        m_id, m_ver = self.loaded_map
        rc: dict[str, Any] = {"map_id": m_id, "map_version": m_ver}
        if self.maps is not None:
            act = self.maps.active()
            if act is not None and (act.map_id, act.version) == self.loaded_map:
                rc["map_digest"] = map_digest(act)     # 老狗、命令行指定的图没有清单:不报
            prev = self.maps.previous()
            rc["previous"] = None if prev is None else [prev.map_id, prev.version]
            rc["kept"] = [list(k) for k in self.maps.kept()]
        zs = self._zones or ZoneSet(m_id, m_ver, 0, ())
        rc["zones_rev"] = zs.revision
        rc["zones_digest"] = zones_digest(zs)
        anchor = self.parts.nav.anchor if self.parts is not None else None
        rc["confirms"] = "localizer" if callable(getattr(anchor, "prior_status", None)) else "load"
        if self._last_patrol is not None:
            rc["last_patrol"] = dict(self._last_patrol)
        return rc

    async def _on_posture(self, cmd: Command) -> str | tuple[str, dict[str, Any]]:
        """换姿态。急停按着、读不到急停都不做(放行要保守);适配器做完才回(等状态帧跟上)。"""
        mode = cmd.payload.get("mode") if isinstance(cmd.payload, dict) else None
        modes = self.hal.hal_capabilities().postures
        if not isinstance(mode, str) or mode not in modes:
            return f"payload: mode 要是 {'/'.join(modes)} 之一,给的是 {mode!r}"
        try:
            estop = await self.hal.estop_status()
        except Exception:  # noqa: BLE001 - 读不到急停:按按着算
            estop = True
        if estop:
            return "estop: 急停按着(或读不到急停):先解除急停"
        try:
            await self.hal.set_motion_mode(mode)
        except Exception as exc:  # noqa: BLE001 - 适配器拒、超时:原因带回去给人看
            log.warning("换姿态 %s 没做成:%s", mode, exc)
            return f"failed: {exc}"
        log.info("姿态换成 %s", mode)
        return "", {"mode": mode}

    def _payload_estop_ok(self) -> bool:
        fn = getattr(self.hal, "payload_estop_supported", None)
        return bool(fn()) if callable(fn) else False

    def _payload_estop_pressed(self) -> None:
        """上装急停按钮按下(外审 POC r1 C1):HAL 已经锁住、停车;这里当场中止会动的任务,
        不等站点那一圈(断网也一样)。"""
        from nexwar_agent.commands import _MOTION_KINDS

        async def go() -> None:
            try:
                await self.processor.abort_kinds(_MOTION_KINDS, "payload_estop")
            except Exception:
                log.exception("上装急停:中止任务没成")
            try:
                await self._stop_motion()
            except Exception:
                log.exception("上装急停:停车没成")
        try:
            asyncio.get_running_loop().create_task(go())
        except RuntimeError:
            log.error("上装急停:没在事件循环里,任务没中止(HAL 的锁照样拦着速度)")

    async def _on_estop_release(self, cmd: Command) -> str:
        """站点「恢复」:人确认现场安全了,解开上装急停的本地锁。机器人不会自己动,等再派。
        要带 ``gen``(这一次锁上的代次,能力里报的):解过以后又按过,旧命令解不开(外审 POC r2 #1)。"""
        gen = cmd.payload.get("gen") if isinstance(cmd.payload, dict) else None
        if not isinstance(gen, int) or isinstance(gen, bool):
            return "payload: 要带 gen(这一次急停的代次)"
        try:
            ok = await self.hal.payload_estop_release(gen)
        except Exception as exc:  # noqa: BLE001 - 解不开:原因带回去
            log.warning("上装急停解锁没成:%s", exc)
            return f"failed: {exc}"
        if not ok:
            return "stale_estop: 急停之后又按过,请重新确认现场再点恢复"
        log.info("上装急停解锁(%s,第 %d 次)", cmd.command_id, gen)
        return ""

    def _estop_caps(self) -> dict[str, Any]:
        latched, gen = self.hal.payload_estop_state()
        return {"latched": bool(latched), "gen": int(gen)}

    def _on_speed_cap(self, cmd: Command) -> str:
        """全狗限速(W29):记下、马上用上。``null`` 取消。"""
        from nexwar_contract.errors import ContractError
        from nexwar_contract.speedcap import parse_speed_cap
        try:
            req = parse_speed_cap(cmd.payload)
        except ContractError as exc:
            return f"payload: {exc}"
        self._speed_cap = (None if req.max_speed_mps is None
                           else (req.max_speed_mps, self._mono_ms() + req.ttl_s * 1000))
        log.info("全机器人限速:%s", "取消" if req.max_speed_mps is None
                 else f"{req.max_speed_mps} m/s,{req.ttl_s} 秒")
        self._apply_speed_cap()
        return ""

    def _apply_speed_cap(self) -> tuple:
        """到点就取消;交给导航。回能力里那一份的指纹(变了要重发)。"""
        if self._speed_cap is not None and self._mono_ms() >= self._speed_cap[1]:
            log.info("全机器人限速到点取消(站点没续)")
            self._speed_cap = None
        if self.parts is not None:
            self.parts.nav.speed_cap = math.inf if self._speed_cap is None else self._speed_cap[0]
        return (None,) if self._speed_cap is None else (self._speed_cap[0],)

    def _speed_cap_caps(self) -> dict[str, Any]:
        if self._speed_cap is None:
            return {"max_speed_mps": None}
        return {"max_speed_mps": self._speed_cap[0],
                "left_s": max(0, (self._speed_cap[1] - self._mono_ms()) // 1000)}

    # ------------------------------------------------------------ 充电桩(W13 外审)

    def _set_dock_hazard(self, why: str) -> None:
        self._dock_hazard = why or "无法确定是否已离开充电桩"
        self._dock_clear_ms = None
        self.events.emit("dock_hazard", {"reason": self._dock_hazard})

    def _guard_velocity(self, hal: RobotHAL) -> None:
        """**所有运动出口的统一那一道**(系统审查 S01、S03):导航、遥控、保持距离发速度都经
        ``hal.set_velocity``,这里把它换成先过闸的那一个(装在 HAL 实例上:谁拿着这个 HAL 都绕不过去,
        包括主程序先装好的引擎)。
        - 受力锁着(翻倒、抱起来、安全处置没做完):速度一律拒、再叫一次停 —— 撤任务失败时旧任务还在
          ``step``,不许把刚做完的停车盖掉;
        - 全狗限速(W29)有效:平移速度按比例压到上限以内(遥控、保持距离以前只有导航守)。"""
        inner = hal.set_velocity
        inner_stop = hal.stop
        st = _CT.CmdTrace.stage

        async def guarded(cmd: VelocityCommand) -> VelocityResult:
            tr = getattr(self, "_cmdtrace", None)
            r = None
            if tr is not None:
                try:
                    r = tr.begin(cmd, self._trace_ctx())
                except Exception:                       # noqa: BLE001 — 追踪不许挡控制
                    r = None
            async with self._mlock():
                out = await gate(cmd, r)
            if tr is not None and r is not None:
                tr.end(r, *out[1:])
            return out[0]

        async def traced_stop() -> None:
            tr = getattr(self, "_cmdtrace", None)
            if tr is None:
                await inner_stop()
                return
            try:
                await inner_stop()
            except Exception as exc:
                try:
                    tr.stop("hal.stop", self._trace_ctx(), ok=False, err=str(exc))
                except Exception:                       # noqa: BLE001
                    pass
                raise
            try:
                tr.stop("hal.stop", self._trace_ctx(), ok=True)
            except Exception:                           # noqa: BLE001
                pass

        async def gate(cmd: VelocityCommand, r: Any) -> tuple[VelocityResult, Any, Any]:
            why = self._force_gate()
            if why:
                if cmd.vx or cmd.vy or cmd.wz:
                    try:
                        await hal.stop()
                    except Exception:
                        log.exception("受力锁着时停车失败")
                st(r, "force", "reject", why)
                res = VelocityResult(applied_vx=0.0, applied_wz=0.0, clamped=False,
                                     rejected=True, reason=why.split(":", 1)[0] or "force")
                return res, None, res
            code, why = self.arbiter.check(cmd, self.loaded_map)
            if code:
                self.arbiter.rejected += 1
                if cmd.vx or cmd.vy or cmd.wz:
                    try:
                        await hal.stop()
                    except Exception:
                        log.exception("仲裁拒了速度命令后停车失败")
                st(r, "arbiter", "reject", f"{code}: {why}")
                res = VelocityResult(applied_vx=0.0, applied_wz=0.0, clamped=False,
                                     rejected=True, reason=f"{code}: {why}")
                return res, None, res
            st(r, "arbiter", "pass")
            if self._d81_mode == "isolated" and getattr(cmd, "origin", "nav") in (
                    "nav", "relative") and (cmd.vx or cmd.vy or cmd.wz):
                c81 = self._d81
                d81 = None if c81 is None else c81.tick(self._d81_clock())
                if d81 is None or d81.state != "READY":
                    why81 = "没接激活控制器" if d81 is None else f"{d81.state}: {d81.reason}"
                    st(r, "d81", "reject", why81)
                    try:
                        await hal.stop()
                    except Exception:
                        log.exception("D81 拒了速度命令后停车失败")
                    res = VelocityResult(applied_vx=0.0, applied_wz=0.0, clamped=False,
                                         rejected=True, reason=f"d81_backend: {why81}")
                    return res, None, res
            mg = self._mgate
            d85_tok: Any = None
            if mg is not None and getattr(cmd, "origin", "nav") in ("nav", "relative") \
                    and (cmd.vx or cmd.vy or cmd.wz):
                gpose = await self._gate_pose(hal)
                mv = self._mgate_check(mg, cmd, gpose)
                if not mv.ok:
                    st(r, "d74", "audit" if self._mgate_mode == "audit" else "reject",
                       f"{mv.code}: {mv.why}")
                    if self._mgate_mode in ("enforce", "strict"):
                        try:
                            await hal.stop()
                        except Exception:
                            log.exception("D74 拒了速度命令后停车失败")
                        res = VelocityResult(applied_vx=0.0, applied_wz=0.0, clamped=False,
                                             rejected=True, reason=f"d74_{mv.code}: {mv.why}")
                        return res, None, res
                elif self._mgate_mode == "strict":
                    st(r, "d74", "pass", f"cmd_id={cmd.seq} ev={mv.event}")
                    d85_tok = mv.token
            cap = self._cap_now()
            if getattr(cmd, "origin", "nav") == "teleop" and (cmd.vx or cmd.vy or cmd.wz):
                tg = self._teleop_fault_gate()
                if tg[0] == "refuse":
                    self.arbiter.rejected += 1
                    try:
                        await hal.stop()
                    except Exception:
                        log.exception("致命故障在时拒了遥控、停车失败")
                    st(r, "teleop_fault", "reject", tg[1])
                    res = VelocityResult(applied_vx=0.0, applied_wz=0.0, clamped=False,
                                         rejected=True, reason=f"teleop_fatal: {tg[1]}")
                    return res, None, res
                if tg[0] == "cap":
                    cap = min(cap, TELEOP_UNKNOWN_MPS)
                    if abs(cmd.wz) > TELEOP_UNKNOWN_RADPS:
                        cmd = dataclasses.replace(
                            cmd, wz=math.copysign(TELEOP_UNKNOWN_RADPS, cmd.wz))
                    st(r, "teleop_fault", "cap", tg[1])
            v = math.hypot(cmd.vx, cmd.vy)
            if v > cap:
                k = cap / v
                cmd = dataclasses.replace(cmd, vx=cmd.vx * k, vy=cmd.vy * k)
                st(r, "speed_cap", "clamp", f"上限 {cap:.2f} m/s")
            if d85_tok is not None and not mg.confirm(d85_tok):
                # D85:核完到交给执行端之前,授权代次或上下文变了 → 不发(停车照发)
                st(r, "d74", "reject", "核完以后授权或上下文变了")
                try:
                    await hal.stop()
                except Exception:
                    log.exception("D85 拒了速度命令后停车失败")
                res = VelocityResult(applied_vx=0.0, applied_wz=0.0, clamped=False,
                                     rejected=True, reason="d74_toctou")
                return res, None, res
            res = await inner(cmd)
            return res, cmd, res
        hal.set_velocity = guarded  # type: ignore[method-assign]
        if self._cmdtrace is not None:                  # 关着时 HAL 原样不动
            hal.stop = traced_stop  # type: ignore[method-assign]

    def attach_backend_activation(self, ctrl: Any) -> None:
        """D81:接上激活控制器(隔离环境;真机的设备发现没做)。撤销时撤 D74 全部授权并停车。"""
        self._d81 = ctrl
        ctrl.on_revoke = self._d81_on_revoke

    def _d81_on_revoke(self, why: str, actions: tuple[str, ...]) -> None:
        self.d81_revocations.append(why)
        if self._mgate is not None:
            self._mgate.revoke_all(f"D81 后端撤销:{why}")
        cur = getattr(getattr(self, "processor", None), "current", None)
        if cur is not None and not getattr(cur, "done", True) and self._mgate is not None:
            self._mgate.needs_reauth.add(cur.task_id)        # 不续旧任务:要任务层重授权
        try:
            asyncio.get_running_loop().create_task(self.hal.stop())
        except RuntimeError:                                 # 没有事件循环(单元测试直接调)
            pass

    #: D74 动作授权的上限(PROVISIONAL 台架值,不是 D1 Max 标定)
    D74_LIMITS: dict[str, tuple[float, float, float, float]] = {
        # 种类: (半径 m, 累计转角 rad, 累计位移 m, 有效期 s)
        "rotate": (0.3, 2 * math.pi + 0.5, 0.4, 15.0), "look": (1.0, 0.3, 2.2, 8.0),
        "retreat": (3.0, 1.6, 3.5, 25.0), "recovery": (1.0, 2 * math.pi, 1.5, 20.0),
        "rejoin": (1.0, 1.0, 1.5, 8.0)}

    def _mgate_sync(self, mg: Any) -> None:
        """D74:把这一刻的上下文给闸;当前自主任务没有授权就按**这一份新许可**签(许可号当证据号,
        同一份许可不能签 / 续两次 —— 许可不续,授权跟着过期)。"""
        from nexwar_agent import motion_gate as _MG
        arb = self.arbiter
        nav = getattr(getattr(self, "parts", None), "nav", None)
        if nav is not None and getattr(nav, "motion_gate", None) is not mg:
            nav.motion_gate = mg
        p = arb.permit                              # 属性:过期的读出来是 None
        m = self.loaded_map
        if mg.strict:
            self._d85_sync(mg, nav, p)
            return self._mgate_task(mg, nav, p)
        mg.set_context(_MG.Context(
            map_digest=None if m is None else f"{m[0]}@{m[1]}",      # 缺口:不是完整清单摘要
            loc_session=arb.session, exec_epoch=id(nav),               # 缺口:没有执行端进程身份
            loc_valid=p is not None,
            tf_age_s=0.0 if p is not None else None))                  # 缺口:主线没有 TF 年龄
        return self._mgate_task(mg, nav, p)

    def _mgate_task(self, mg: Any, nav: Any, p: Any) -> None:
        from nexwar_agent import motion_gate as _MG
        cur = getattr(getattr(self, "processor", None), "current", None)
        if cur is None or getattr(cur, "done", True) or cur.kind not in _AUTONOMOUS_KINDS:
            if mg.task is not None:
                mg.revoke_all("没有在跑的自主任务")
            return
        route = nav._route_key() if nav is not None and hasattr(nav, "_route_key") else None
        route = route or "relative"
        ev = None if p is None else f"{p.kind}:{p.session}:{p.seq}"
        t = mg.task
        if t is not None:
            self._d86_last_task, self._d86_last_route = t.task_id, t.route_digest
        if t is None or t.task_id != cur.task_id or t.route_digest != route:
            if ev is not None:
                tok = None
                c86 = getattr(self, "_d86", None)
                if c86 is not None and (mg.fault != "none" or cur.task_id in mg.needs_reauth):
                    tok = c86.token_for(cur.task_id, route, mg)
                got = mg.issue_task(task_id=cur.task_id, route_digest=route,
                                    actions={k: _MG.Limits(*v)
                                             for k, v in self.D74_LIMITS.items()},
                                    ttl_s=1.0, evidence=ev, reauth=tok)
                if got is not None and tok is not None:
                    c86.consumed(cur.task_id)
        elif ev is not None and ev != t.evidence:
            mg.renew_task(evidence=ev, ttl_s=1.0)

    # ------------------------------------------------------------ D86 恢复(隔离)

    def attach_d86(self, client: Any) -> None:
        """D86:接恢复客户端(只申请 + 本地核;授权由站点的恢复服务签)。"""
        self._d86 = client
        self._d86_epoch = getattr(self.hal, "exec_epoch", None)

    async def _d86_feed_motion(self) -> None:
        """严格模式每拍:把**实测**运动反馈(里程速度 + 反馈年龄)喂给闸,判停稳用;执行端代次变了,
        存着的恢复授权全部作废。读不到就不喂(停稳判不成立,fail closed)。"""
        mg = self._mgate
        ep = getattr(self.hal, "exec_epoch", None)
        c = getattr(self, "_d86", None)
        if c is not None and ep != getattr(self, "_d86_epoch", None):
            c.revoke_all()
            self._d86_epoch = ep
        try:
            o = await self.hal.odometry()
        except Exception:                               # noqa: BLE001
            return
        age = max(0.0, (self._now() - o.stamp_ms) / 1000.0)
        mg.observe_motion(o.vx, o.wz, age)

    def d86_request(self, health: dict[str, bool]) -> Any:
        """给站点的恢复申请(旧任务 = 最近被撤的那一个)。"""
        c, mg = getattr(self, "_d86", None), self._mgate
        if c is None or mg is None:
            return None
        nav = getattr(getattr(self, "parts", None), "nav", None)
        route = (nav._route_key() if nav is not None and hasattr(nav, "_route_key") else None) \
            or self._d86_last_route
        old = next(iter(mg.needs_reauth), None) or self._d86_last_task
        if old is None or route is None:
            return None
        return c.build(mg, old_task_id=old, route_digest=route, health=health)

    _d86_last_task: str | None = None
    _d86_last_route: str | None = None

    # ------------------------------------------------------------ D85 严格模式(隔离)

    def attach_d85(self, *, region_for: Any, coverage: Any, tf_age: Any,
                   body: Any = None, dyn: Any = None, step: float = 0.04) -> None:
        """D85:接任务的物理区域(``region_for(task) -> Region``,由任务层给,不是代理自己画)、
        独立观测覆盖(:mod:`nexwar_agent.obs_coverage`)、TF 年龄来源。只在严格模式下有用。"""
        self._d85 = {"region_for": region_for, "cov": coverage, "tf_age": tf_age,
                     "body": body, "dyn": dyn, "step": step, "sweep": None, "task": None}
        nav = getattr(getattr(self, "parts", None), "nav", None)
        if nav is not None:
            nav.d85_validate = self._d85_validate

    def _d85_full_digest(self) -> str | None:
        """完整清单摘要(``maps.map_digest``);没清单 / 跟在用的不是一张 → None(严格模式拒)。"""
        if self.maps is None or self.loaded_map is None:
            return None
        act = self.maps.active()
        if act is None or (act.map_id, act.version) != self.loaded_map:
            return None
        from nexwar_contract.maps import map_digest
        return map_digest(act)

    def _d85_sync(self, mg: Any, nav: Any, p: Any) -> None:
        from nexwar_agent import motion_gate as _MG
        d = self._d85
        tf = d["tf_age"]() if d.get("tf_age") else None
        cov = d.get("cov")
        mg.set_context(_MG.Context(
            map_digest=self._d85_full_digest(), loc_session=self.arbiter.session,
            exec_epoch=getattr(self.hal, "exec_epoch", None), loc_valid=p is not None,
            tf_age_s=tf, obs_ver=None if cov is None else cov.version))

    def _d85_validate(self, vx: float, wz: float, seq: int) -> tuple[Any, ...]:
        from nexwar_agent import corridor_sweep as _CS
        d = self._d85
        epoch = getattr(self.hal, "exec_epoch", None)
        cov = d.get("cov")
        ver = None if cov is None else cov.version
        nav = getattr(getattr(self, "parts", None), "nav", None)
        q = getattr(nav, "last_here", None)
        pose = None if q is None else (q.x, q.y, q.yaw)
        cur = getattr(getattr(self, "processor", None), "current", None)
        tid = getattr(cur, "task_id", None)
        if d.get("task") != tid:
            reg = d["region_for"](cur) if (d.get("region_for") and cur is not None) else None
            d["sweep"] = None if reg is None else _CS.CorridorSweep(
                reg, d.get("body") or _CS.Body(), d.get("dyn") or _CS.Dyn(), step=d["step"])
            d["task"] = tid
        cs = d.get("sweep")
        name = "corridor_sweep+obs"
        if pose is None or cs is None or cov is None:
            self.d85_reasons.append((seq, "没有位姿 / 任务区域 / 观测覆盖"))
            return name, False, pose, ver, epoch
        now = self._d81_clock()
        ok1, why1 = cs.check(pose, vx, wz, now)
        ok2, why2 = cov.covered_free(pose, cs.swept_new(pose, vx, wz), now) if ok1 else (False, "")
        if not (ok1 and ok2):
            self.d85_reasons.append((seq, why1 or why2))
            if len(self.d85_reasons) > 5000:
                del self.d85_reasons[:2500]
        return name, ok1 and ok2, pose, ver, epoch

    async def _gate_pose(self, hal: Any) -> tuple[float, float, float] | None:
        """闸自己这一刻的位姿:重新读里程、用导航的锚算(不拿出口说的位姿当证据)。读不到 → None。"""
        nav = getattr(getattr(self, "parts", None), "nav", None)
        anchor = getattr(nav, "anchor", None)
        if anchor is None or not hasattr(anchor, "estimate"):
            return None
        try:
            o = await hal.odometry()
            q = anchor.estimate((o.x, o.y, o.yaw))
        except Exception:                               # noqa: BLE001
            return None
        return None if q is None else (q.x, q.y, q.yaw)

    def _mgate_check(self, mg: Any, cmd: Any, gpose: Any = None) -> Any:
        from nexwar_agent import motion_gate as _MG
        self._mgate_sync(mg)
        claim = _MG.CLAIM.get()
        cur = getattr(getattr(self, "processor", None), "current", None)
        tid = getattr(cur, "task_id", None)
        if getattr(cmd, "origin", "nav") == "relative":
            age = getattr(cmd, "obs_age_ms", None)       # 缺口:只核观测新鲜,不是扫掠
            claim = _MG.Claim("relative", tid, None, None,
                              ("relative_obs", age is not None and age <= 500), mg.clock())
        elif claim is not None:
            claim = dataclasses.replace(claim, task_id=tid)
        pose = gpose
        return mg.check(cmd.vx, cmd.vy, cmd.wz, claim, pose, cmd_id=getattr(cmd, "seq", None))

    def _trace_ctx(self) -> dict[str, Any]:
        """D67:这一刻的上游身份(任务、导航目标、许可代次、停车世代)。读不到就 None,不许抛。"""
        cur = getattr(getattr(self, "processor", None), "current", None)
        nav = getattr(getattr(self, "parts", None), "nav", None)
        arb = getattr(self, "arbiter", None)
        p = getattr(arb, "_permit", None)
        return {"task_id": getattr(cur, "task_id", None), "task_kind": getattr(cur, "kind", None),
                "nav_goal": getattr(nav, "_nav2_goal", None),
                "loc_session": getattr(arb, "session", None),
                "permit": None if p is None else [getattr(p, "kind", None),
                                                  getattr(p, "session", None),
                                                  getattr(p, "seq", None)],
                "stop_gen": getattr(arb, "stop_gen", None)}

    # ------------------------------------------------------------ Phase 3:运动许可、撤销、提交事务

    def _anchor_now(self) -> Any:
        return self.parts.nav.anchor if self.parts is not None else None

    def _teleop_lease_why(self, lease: str | None) -> str:
        """P3-I2:遥控免许可只认当前任务就是那个遥控、还在跑、租约是它的。"""
        import secrets

        from nexwar_agent.tasks.teleop import TeleopTask
        from nexwar_contract.messages import TaskState
        cur = self.processor.current
        if not isinstance(cur, TeleopTask) or cur.done or cur.state is not TaskState.RUNNING:
            return "当前没有正在跑的遥控会话:标成遥控的命令不免许可"
        if not isinstance(lease, str) or not secrets.compare_digest(lease, cur.lease_token):
            return "遥控租约对不上(不是正在跑的那个遥控会话发的)"
        return ""

    def _relative_stamp(self) -> tuple[int | None, int | None]:
        """P3-I2:跟人、保持距离发速度时带的(会话号, 按的观测有多旧 ms)。评审 P5-I5:会话号是**收到
        那一帧观测时**的定位会话(不是发命令这一刻补的标签)—— 会话换过之后,旧会话里看到的人不能
        按新会话的许可去追。"""
        age = self.person_view.target_age_s()
        return (self.person_view.target_session(),
                None if age is None else max(0, int(round(age * 1000))))

    def _hook_anchor(self, a: Any) -> None:
        """定位源的两条通道接到仲裁器:会话作废 → 直接撤销;新会话 → 提交事务。已经有会话的(仿真按原样
        的里程锚定一装上就锚好了)当场补做提交事务。起飞前检查问得到「签不签得出许可」。"""
        if self.parts is not None:
            nav = self.parts.nav
            # 起飞前检查:签不出许可不起飞;定位变差(降级)时也不接新任务(设计 §6.2)
            nav.permit_why = lambda: self.permits.new_task_why(bool(getattr(nav, "odom_ok", True)))
            nav.permit_hold = self.permits.hold_why
            ack = getattr(nav, "loc_ack_why", None)
            self.permits.nav_ack = ack if callable(ack) else None
        a.on_void = self._loc_revoke
        a.on_commit = self._loc_commit
        if hasattr(a, "on_src_epoch"):
            a.on_src_epoch = self._sh_backend_epoch      # 第 4 轮 C3:后端代次变化 = 身份事件
        pl = getattr(self, "_prod_log", None)
        if pl is not None:                               # 第 4 轮 F:实际写回监控(默认关)
            from nexwar_agent.prod_log import ANCHOR_WRITES, ARBITER_WRITES
            pl.watch(a, ANCHOR_WRITES, "anchor")
            pl.watch(self.arbiter, ARBITER_WRITES, "arbiter")
        if getattr(a, "session", None) is not None and self.arbiter.session != a.session:
            self._loc_commit(a.session)

    def _space_evidence(self) -> Any:
        """运动许可的空间证据(评审 P5-I1):近场障碍栅格量的两侧、前后空距。没装近场感知、帧不新鲜
        → None(生产拒签)。"""
        v = getattr(self, "obs_view", None)
        if v is None:
            return None
        from nexwar_agent.safety_margin import Space
        from nexwar_contract.footprint import BODY_LEN, BODY_WID
        got = v.space(BODY_LEN / 2, BODY_WID / 2)
        if got is None:
            return None
        return Space(side_m=got[0], front_m=got[1], back_m=got[2], at=got[3],
                     body_half_m=BODY_WID / 2, source="近场栅格")

    def _loc_commit(self, n: int) -> None:
        """提交事务(§4.2a):许可此刻是空的(作废时撤销过)→ 导航丢掉旧路径、旧指令、重新规划 →
        仲裁器切到新会话。下一拍许可管理才签新会话的许可。哪一步抛错,定位源就不提交这个会话。"""
        prev = self.arbiter.session
        if self.parts is not None:
            self.parts.nav.on_loc_session(n)
        sh = getattr(self, "shadow3d", None)
        if sh is not None and prev != n:
            # 第 4 轮 C4:**首次**提交也推进代次(不留例外);提交前发出、提交后才回的结果只进历史诊断
            sh.on_identity_change(f"session_commit:{prev}->{n}", kill=prev is not None)
        pl = getattr(self, "_prod_log", None)
        if pl is not None:
            pl.event("commit", session=n, prev=prev)
        self.arbiter.switch(n)
        if self._recovering:
            self._recovering = False
            self.permits.hold_after_recovery(n)          # §7.5:恢复提交后任务不马上续
        log.info("定位会话 %d:导航、仲裁器已切过去,等许可", n)

    def _loc_revoke(self, why: str) -> None:
        """独立撤销(§6.3a):定位会话作废 → 仲裁器当场不认这个会话;最近还在动就马上叫停,不等下一条
        命令、不等许可过期。"""
        if self.arbiter.moving or (self.parts is not None and not self._tasks_idle()):
            self._recovering = True                      # 任务进行中丢的:核回来算「恢复」(§7.5)
        sh = getattr(self, "shadow3d", None)
        if sh is not None:
            sh.on_identity_change(f"session_revoked:{why}"[:60])
            # 会话作废 = 这次定位尝试结束:之后的恢复是新的尝试(不沿用核过那次的尝试号,
            # 否则「这次尝试自己核过的锚点不开窗口」会把恢复搜索也挡掉)
            if isinstance(getattr(self, "_sh_attempts", None), dict):
                self._sh_attempts.clear()
            self._sh_void_n = int(getattr(self, "_sh_void_n", 0)) + 1
            # 第 4 轮 A2 / A3:短暂失锁(丢 / 初始化 / 定位器断开)留历史锚点,只给恢复搜索用;
            # 换图、重新设位置、搬动、严重异常、不知道的 → 作废。当前定位可信度一律清掉。
            from nexwar_agent.loc3d_lifecycle import anchor_after_void
            an = getattr(self, "_anchor_now", None)
            kind = getattr(an() if callable(an) else None, "void_kind", "") or "unknown"
            keep, note = anchor_after_void(kind)
            if not keep:
                self._sh_trusted = None
            if isinstance(getattr(self, "_sh_anchor", None), dict):
                self._sh_anchor = {"current": False, "kept": keep and self._sh_trusted is not None,
                                   "why": note, "void_kind": kind}
        pl = getattr(self, "_prod_log", None)
        if pl is not None:
            pl.event("revoke", why=why[:120])
        if not self.arbiter.revoke(why):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._revoke_stop(why, self.arbiter.stop_gen))

    def _verify_tick(self) -> None:
        """Phase 4:定位源的候选在等独立核对(人给的位置只当先验)→ 后台核一次;没核过隔
        :data:`~nexwar_agent.prior_verify.VERIFY_RETRY_S` 再核(换一份点云)。"""
        a = self._anchor_now()
        if getattr(self, "shadow3d", None) is not None:
            self._shadow_wait_tick(a)
        if self._running(self._verify_job) or self._mono() < self._verify_next:
            return
        want = getattr(a, "verify_want", None)
        if want is not None:
            self._verify_job = asyncio.get_running_loop().create_task(self._verify(a, want))
            return
        bp = getattr(a, "budget_pose", None)
        if callable(bp) and bp() is not None:
            self._verify_job = asyncio.get_running_loop().create_task(self._renew(a))

    async def _renew(self, a: Any) -> None:
        """Phase 5 绝对锚预算用完:机器人停下以后拿点云独立核一次当前位置,核过预算重算;没核过照旧
        不信(引擎按丢定位等,等不回来叫人),隔一会儿再核。

        评审 P5-I2:要核的那一帧在**确认停稳之后**才取(停稳前的那一帧可能是车还在动时的);核对结论
        只对那一帧、那个会话、那张图、那个位姿世代有效 —— 核的时候换了图、会话、定位器给的位置变了,
        :meth:`~nexwar_agent.bridge_localizer.BridgeLocalizer.renew_absolute` 都不认。"""
        from nexwar_agent.prior_verify import VERIFY_RETRY_S
        t0 = self._mono()
        try:
            if not await self.hal.stopped():
                self._verify_next = self._mono() + 0.5
                return
            ticket = a.budget_pose()
            if ticket is None:
                return
            v = await self.verifier.verify(ticket.pose)
        except Exception:
            log.exception("绝对锚预算:重新核对出错")
            self.loc_stats.check("renew", "error", self._mono() - t0)
            self._sh_drop("重新核对出错(未知故障):锚点作废")
            self._verify_next = self._mono() + VERIFY_RETRY_S
            return
        vmap = v.detail.get("map") if isinstance(v.detail, dict) else None
        if v.ok and vmap is not None and tuple(vmap) != tuple(ticket.map_ref or ()):
            log.warning("重新核对套的不是这张图(%s 对 %s):不算", vmap, ticket.map_ref)
            self.loc_stats.check("renew", "wrong_map", self._mono() - t0)
            self._sh_drop("重新核对套错了图:锚点作废")
        elif v.ok and a.renew_absolute(ticket, f"停下点云核对:{v.why}"[:120]):
            self.loc_stats.check("renew", "ok", self._mono() - t0)
            self._sh_trust(a, ticket.fix, "renew")
            return
        else:
            self.loc_stats.check("renew", "stale" if v.ok else "rejected", self._mono() - t0)
            if not v.ok:
                # 第 4 轮 A4:停下重新核对判当前位置不对 → 之前的可信锚点预测出来的正是这个位置,
                # 算被污染,作废(不再拿它开局部窗口)
                self._sh_drop(f"重新核对没过:{v.why}"[:120])
        log.warning("绝对锚预算用完,重新核对没过:%s", v.why)
        self._verify_next = self._mono() + VERIFY_RETRY_S

    async def _verify(self, a: Any, want: tuple[int, tuple[float, float, float]]) -> None:
        from nexwar_agent.prior_verify import VERIFY_RETRY_S
        gen, pose = want
        t0 = self._mono()
        fx = getattr(a, "verify_fix", None)              # 第 4 轮 A6:被核那一帧(带配上的里程)
        attempt = self._sh_attempt_of(gen) if isinstance(gen, int) else ""
        try:
            v = await self.verifier.verify(pose)
        except Exception as exc:                          # 核对坏了 = 没核过(不放行)
            log.exception("候选位置独立核对出错")
            self.loc_stats.check("verify", "error", self._mono() - t0)
            a.verify_failed(gen, f"核对出错:{exc}"[:160])
            self._verify_next = self._mono() + VERIFY_RETRY_S
            return
        if v.ok and a.confirm_verified(gen, pose, v.why):
            self.loc_stats.check("verify", "ok", self._mono() - t0)
            # 第 4 轮 B1:先把这次核对交影子(全局消歧 + 一致性检查,不以候选为窗口),**之后**才记
            # 可信锚点 —— 这次尝试刚核过的位姿不给同一次核验开窗口
            self._shadow_offer(a, gen, pose, v, True, self._mono() - t0)
            ok_fx = fx is not None and getattr(fx, "pose", None) is not None and all(
                abs(float(fx.pose[i]) - float(pose[i])) < 1e-6 for i in range(3))
            self._sh_trust(a, fx if ok_fx else None, "verify", attempt=attempt)
            return
        self.loc_stats.check("verify", "stale" if v.ok else "rejected", self._mono() - t0)
        a.verify_failed(gen, v.why if not v.ok else "核的时候定位器已经离开那里:再核")
        self._verify_next = self._mono() + VERIFY_RETRY_S
        if not v.ok and not getattr(v, "ambiguous", False):
            self._sh_drop_if_in_window(a, pose, f"锚点窗口里的候选核对没过:{v.why}"[:120])
        self._shadow_offer(a, gen, pose, v, False, self._mono() - t0)

    # ------------------------------------------------ 第 3 轮:影子的身份 / 可信先验(只读生产状态)
    def _sh_map_identity(self, a: Any) -> tuple[str, str, str, str] | None:
        """D81 地图身份。第 4 轮 D2:**每次都重新读清单**(很小;不缓存 —— 同名清单内容变了要看得见),
        规则在 :mod:`nexwar_contract.map_identity`;不在这里核目录内容(不碰实时循环)。"""
        mdir = str(getattr(a, "_dir", "") or "")
        mr = getattr(a, "map_ref", None)
        from nexwar_agent.shadow3d import map_identity
        return map_identity(mdir, tuple(mr) if mr is not None else None) if mdir else None

    def _sh_calibration(self, a: Any) -> str:
        """第 4 轮 G:地图标定对本机机型(``NEXWAR_ROBOT_MODEL``)适不适用。"""
        try:
            from nexwar_agent.shadow3d import map_calibration
            mr = getattr(a, "map_ref", None)
            mdir = str(getattr(a, "_dir", "") or "")
            return map_calibration(mdir, tuple(mr) if mr is not None else None) if mdir \
                else "UNKNOWN:没有地图目录"
        except Exception:  # noqa: BLE001 - 影子不许带坏生产
            return "UNKNOWN:判不了"

    def _shadow_track_tick(self) -> None:
        """第 4 轮 B7:Known / Tracking 的真实接线 —— 会话已提交时,隔 ``NEXWAR_SHADOW3D_TRACK_S`` 秒
        (默认 0 = 关)交一次轻量三维核验(``op = check``,在当前位姿上,不搜候选、不出种子)。"""
        now = self._mono()
        if now - self._sh_track_last < self._sh_track_s:
            return
        self._sh_track_last = now
        try:
            a = self._anchor_now()
            if a is None or not isinstance(getattr(a, "session", None), int) or \
                    self._busy_reason():
                return
            fx = getattr(a, "_fix", None)
            if getattr(fx, "pose", None) is None:
                return
            nav = getattr(self.parts, "nav", None)
            ok = getattr(a, "ok", None)
            tracking = bool(ok(bool(getattr(nav, "odom_ok", False)))) if callable(ok) else False
            self._sh_find_n += 1
            self._shadow_stage("track", "tracking" if tracking else "known", a, None, fx.pose,
                               attempt=f"{self.boot_id}-t{self._sh_find_n}",
                               loc_committed=True, tracking=tracking)
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子跟踪核验出错(不影响生产)")

    def _prod_log_tick(self) -> None:
        """第 4 轮 F:生产 / 基线记录(状态变了马上记,没变每秒一次)。"""
        try:
            a = self._anchor_now()
            pm = getattr(self.arbiter, "permit", None)
            mi = self._sh_map_identity(a) if a is not None else None
            fx = getattr(a, "_fix", None)
            self._prod_log.sample(session=self.arbiter.session, map_digest=mi[3] if mi else None,
                                  pose=getattr(fx, "pose", None), permit=pm is not None,
                                  permit_id=getattr(pm, "seq", None))
        except Exception:                                 # 记录不许带坏生产
            log.exception("生产记录出错(不影响生产)")

    def _sh_attempt_of(self, gen: Any) -> str:
        """这一位姿世代当前的尝试号(运行时登记过的优先;会话作废过就带作废序号另起)。"""
        got = getattr(self, "_sh_attempts", {}).get(gen)
        if got:
            return str(got)
        n = int(getattr(self, "_sh_void_n", 0))
        return f"{getattr(self, 'boot_id', '')}-g{gen}" + (f"-v{n}" if n else "")

    def _sh_backend_epoch(self, old: Any, new: Any) -> None:
        """第 4 轮 C3:定位器源端会话(后端代次)换了 = 身份事件(同步作废在算的影子查询)。"""
        sh = getattr(self, "shadow3d", None)
        if sh is not None and old is not None:
            sh.on_identity_change(f"backend_epoch:{old}->{new}"[:60])

    def _sh_drop(self, why: str) -> None:
        """第 4 轮 A3 / A4:历史锚点作废(原定位错、重新核对没过、套错图、未知故障)。"""
        if getattr(self, "_sh_trusted", None) is not None:
            log.info("影子历史锚点作废:%s", why)
        self._sh_trusted = None
        if isinstance(getattr(self, "_sh_anchor", None), dict):
            self._sh_anchor = {"current": False, "kept": False, "why": why}

    def _sh_drop_if_in_window(self, a: Any, pose: Any, why: str) -> None:
        """候选核对没过(不是「两处都像」)且候选就在锚点预测的窗口里 → 锚点预测的那片地方被核过不对,
        锚点作废。窗口外的错候选跟锚点无关,不动它。"""
        t = getattr(self, "_sh_trusted", None)
        if t is None or pose is None:
            return
        try:
            pred = self._sh_predict(a, None)[0]
            if pred is None:
                return
            from nexwar_agent.loc3d_lifecycle import classify3
            w = classify3(committed=False, tracking=False, last_trusted=pred).window
            if w is not None and math.hypot(float(pose[0]) - w[0], float(pose[1]) - w[1]) <= w[3]:
                self._sh_drop(why)
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子锚点核对出错(不影响生产)")

    def _sh_predict(self, a: Any, attempt: str | None) -> tuple[Any, str]:
        from nexwar_agent.loc3d_lifecycle import predict
        mr = getattr(a, "map_ref", None)
        mi = self._sh_map_identity(a)
        od = getattr(a, "_odom", None)
        oh = getattr(a, "odom_health", None)
        return predict(
            self._sh_trusted, odom=tuple(od) if od is not None else None,
            segment=int(getattr(a, "_odom_seg", -1)), path=float(getattr(a, "_path", 0.0)),
            turned=float(getattr(a, "_turned", 0.0)), now=float(self._mono()),
            map_key=(*(tuple(mr) if mr is not None else ()), mi[3] if mi else ""),
            odom_health=oh() if callable(oh) else None,
            odom_id=getattr(a, "_odom_id", None), exclude_attempt=attempt)

    def _sh_probe(self) -> tuple[Any, ...]:
        a = self._anchor_now()
        mr = getattr(a, "map_ref", None)
        mi = self._sh_map_identity(a)
        return (tuple(mr) if mr is not None else None, mi[3] if mi else None,
                getattr(a, "_src_epoch", None))

    def _sh_trust(self, a: Any, fix: Any, how: str, *, attempt: str = "") -> None:
        """一次**真的核过**的那一帧(独立核对通过 / 停下重新核对通过)→ 记成历史可信锚点。

        第 4 轮 A6:位姿和里程**都取被核那一帧**(``fix`` 是定位器配好里程的那一帧:位姿、里程、
        影子里程连续段、累计里程 / 转角、时刻),不是核对结束那一刻的里程。那一帧没配上里程、地图没有
        D81 身份 → 不记(锚点作废)。只读;影子关着什么都不做。"""
        if getattr(self, "shadow3d", None) is None:
            return
        try:
            from nexwar_agent.loc3d_lifecycle import TrustedPose
            od = getattr(fix, "odom", None)
            pose = getattr(fix, "pose", None)
            mr = getattr(a, "map_ref", None)
            mi = self._sh_map_identity(a)
            seg = int(getattr(fix, "seg", -1))
            if od is None or pose is None or mi is None or seg < 0:
                self._sh_drop("被核那一帧没配上里程 / 地图没有 D81 身份:不记锚点")
                return
            sess = getattr(a, "session", None)
            self._sh_trusted = TrustedPose(
                pose=(float(pose[0]), float(pose[1]), float(pose[2])),
                odom=(float(od[0]), float(od[1]), float(od[2])), segment=seg,
                path=float(getattr(fix, "path", 0.0)), turned=float(getattr(fix, "turned", 0.0)),
                at=float(getattr(fix, "at", self._mono())),
                map_key=(*(tuple(mr) if mr is not None else ()), mi[3]),
                session=sess if isinstance(sess, int) else None, how=how,
                odom_id=getattr(a, "_odom_id", None), attempt_id=attempt)
            self._sh_anchor = {"current": True, "kept": True, "why": f"核过({how})"}
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子可信先验出错(不影响生产)")
            self._sh_trusted = None

    def _shadow_offer(self, a: Any, gen: int, pose: Any, v: Any, committed: bool,
                      dt: float) -> None:
        """D54:生产判定**之后**把这一次的冻结快照交给影子(值的拷贝,影子拿不到任何对象)。"""
        self._shadow_stage("verify", "accepted" if committed else "rejected", a, gen, pose,
                           v=v, committed=committed, dt=dt)

    def _shadow_wait_tick(self, a: Any) -> None:
        """D63:候选卡在提交前(定位器还在初始化 / 丢、MapFit 偏差大、在核、等独立核对)—— 原因
        **种类**变了才交一次影子(不每拍交)。只读,不改生产。"""
        try:
            why = str(getattr(a, "_settle_why", "") or "")
            gen = getattr(a, "pose_gen", None)
            if not why or not isinstance(gen, int) or getattr(a, "session", None) is not None:
                return
            kind = ("init" if "initializing" in why or "lost" in why
                    else "mapfit" if "定位偏差" in why
                    else "confirm" if "在核" in why
                    else "await_verify" if "独立核对" in why
                    else "other")
            if self._sh_wait == (gen, kind):
                return
            self._sh_wait = (gen, kind)
            fx = getattr(a, "_fix", None)
            self._shadow_stage("commit_wait", f"{kind}: {why}", a, gen,
                               getattr(fx, "pose", None))
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子快照出错(不影响生产)")

    def _shadow_stage(self, stage: str, outcome: str, a: Any, gen: int | None, pose: Any, *,
                      v: Any = None, committed: bool = False, dt: float = 0.0,
                      attempt: str | None = None, loc_committed: bool = False,
                      tracking: bool = False) -> None:
        """D63:定位尝试的每一步(找位置 / 请重定位 / 候选等着提交 / 最终核对)在生产判定**之后**
        交一份冻结快照给影子。影子关着什么都不做;开着只多读一次里程(拿报文头时间对录包),
        不改任何生产状态、不等结果。"""
        sh = getattr(self, "shadow3d", None)
        if sh is None:
            return
        try:
            t_dec = self._mono()
            if attempt is None:
                attempt = self._sh_attempt_of(gen)
            # 第 3 轮:身份代次、可信先验的预测、会话、地图身份都在**判定这一刻**取(之后要等 0.2 s
            # 读里程,那段时间里换图 / 撤会话 → 代次对不上,这条作废)
            mi = self._sh_map_identity(a)
            # 第 4 轮 A5 / B1:预测要里程连续性 VALID;这次尝试自己刚核过的锚点不给它开窗口
            pred, why_np = self._sh_predict(a, attempt)
            # 第 4 轮 C1:整次尝试的绝对截止在尝试**第一次**交影子时定下,之后各阶段(排队、采集、
            # 局部、升级全局、核验、收结果)共用,不再重新计时
            from nexwar_agent.shadow3d import attempt_budget_s
            now_ns = time.monotonic_ns()
            dl = self._sh_att_deadline.setdefault(attempt, now_ns + int(attempt_budget_s() * 1e9))
            while len(self._sh_att_deadline) > 64:
                self._sh_att_deadline.pop(next(iter(self._sh_att_deadline)))
            snap = dict(stage=stage, outcome=str(outcome)[:200], gen=gen, pose=pose, v=v,
                        committed=committed, dt=dt, attempt=attempt, t_dec=t_dec, a=a,
                        stamp=getattr(a, "_stamp", None), sgen=sh.identity_gen,
                        map_identity=mi, pred=pred, why_np=why_np, deadline_ns=dl,
                        loc_committed=loc_committed, tracking=tracking,
                        session=getattr(a, "session", None),
                        epoch=getattr(a, "_src_epoch", None))
            asyncio.get_running_loop().create_task(self._shadow_capture(snap))
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子快照出错(不影响生产)")

    async def _shadow_capture(self, snap: dict[str, Any]) -> None:
        try:
            o = None
            try:
                o = await asyncio.wait_for(self.hal.odometry(), 0.2)
            except Exception:  # noqa: BLE001 - 读不到 = 不可对齐
                o = None
            hdr = int(o.stamp_ms) * 1_000_000 if o is not None and o.valid else None
            err = round(self._mono() - snap["t_dec"], 4)
            self._shadow_build(snap, hdr, err)
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子快照出错(不影响生产)")

    def _shadow_build(self, snap: dict[str, Any], hdr_ns: int | None, err: float) -> None:
        sh = getattr(self, "shadow3d", None)
        if sh is None:
            return
        a, gen, pose, v = snap["a"], snap["gen"], snap["pose"], snap["v"]
        try:
            from nexwar_agent.shadow3d import ShadowQuery
            mr = getattr(a, "map_ref", None)
            icp = getattr(a, "_icp", None)
            sess = snap.get("session", getattr(a, "session", None))
            seq = getattr(a, "_src_last", None)
            from nexwar_agent.shadow3d import ALIGN_MAX_S, map_digest
            bag = os.environ.get("NEXWAR_SHADOW3D_BAG") or None
            # 3D-P0:在线来源(worker 自己订阅雷达 / 里程)只要机器人钟的报文头时间
            live = os.environ.get("NEXWAR_SHADOW3D_SOURCE") == "live"
            mdir = str(getattr(a, "_dir", "") or "")
            ok_align = (bag is not None or live) and hdr_ns is not None and err <= ALIGN_MAX_S
            from nexwar_agent.loc3d_lifecycle import classify3
            # 影子钩子只在一次定位尝试里触发(找位置 / 重定位 / 等提交 / 最终核对):这时位置还没
            # 定(哪怕这一步之后提交了,比的也是「这一次」的输入)。第 3 轮:局部窗口**只**从核过的
            # 可信位姿 + 同一段连续里程预测;这一步的二维候选没核过,只当提示(不开窗口、不当种子)。
            cand = (float(pose[0]), float(pose[1]), float(pose[2])) if pose is not None else None
            lc = bool(snap.get("loc_committed"))
            plan = classify3(committed=lc, tracking=bool(snap.get("tracking")),
                             last_trusted=snap.get("pred"), current=cand if lc else None,
                             candidate=None if lc else cand,
                             why_no_pred=str(snap.get("why_np") or ""),
                             stage=str(snap["stage"]))
            q = ShadowQuery(
                qid=f"{snap['attempt']}-{snap['stage']}-{self._now()}", wall_ms=int(self._now()),
                mono_s=float(self._mono()), map_ref=tuple(mr) if mr is not None else None,
                map_dir=str(getattr(a, "_dir", "") or ""),
                loc_session=sess if isinstance(sess, int) else None,
                src_epoch=snap.get("epoch", getattr(a, "_src_epoch", None)),
                src_seq=seq if isinstance(seq, int) and seq > 0 else None,
                candidate=(float(pose[0]), float(pose[1]), float(pose[2]))
                if pose is not None else None,
                candidate_gen=int(gen) if isinstance(gen, int) else -1,
                prod_verify_ok=bool(getattr(v, "ok", False)),
                prod_verify_why=str(getattr(v, "why", "")),
                prod_ambiguous=bool(getattr(v, "ambiguous", False)),
                prod_detail_json=json.dumps(getattr(v, "detail", {}), ensure_ascii=False,
                                            default=str)[:20000],
                prod_committed=bool(snap["committed"]), prod_verify_s=round(float(snap["dt"]), 4),
                icp_quality=float(icp) if isinstance(icp, (int, float)) else None,
                stage=snap["stage"], outcome=snap["outcome"], attempt_id=snap["attempt"],
                bag_id=bag if ok_align else None,
                capture_sensor_ns=hdr_ns if ok_align else None, align_err_s=err,
                map_digest=map_digest(mdir) if mdir else None,
                level=plan.level,
                prior_deg=plan.window[:3] if plan.window is not None else None,
                local_radius_m=plan.window[3] if plan.window is not None else None,
                capture_source="live" if live and bag is None else "bag",
                gen=int(snap.get("sgen", sh.identity_gen)),
                map_identity=snap.get("map_identity"), window=plan.window,
                window_trust_json=json.dumps(plan.trust, sort_keys=True) if plan.trust else "",
                hint_deg=plan.hint_deg, purpose=plan.purpose, check_pose_deg=plan.pose_deg,
                consistency_deg=plan.consistency_deg,
                attempt_deadline_ns=snap.get("deadline_ns"),
                calibration=self._sh_calibration(a))
            sh.offer(q)
        except Exception:                                 # 影子不许带坏生产
            log.exception("影子快照出错(不影响生产)")

    def _mlock(self) -> asyncio.Lock:
        if self._motion_lock is None:
            self._motion_lock = asyncio.Lock()
        return self._motion_lock

    async def _revoke_stop(self, why: str, gen: int) -> None:
        """P3-I3:等在途的那条命令落地(同一把锁)再叫停 —— 停车排在它后面;确认停下在每拍
        :meth:`_stop_confirm` 里等。P5-I5:叫停下发了才记「第 ``gen`` 次的叫停已下发」,之后运控说的
        「停了」才算数。"""
        async with self._mlock():
            try:
                await self.hal.stop()
            except Exception:
                log.exception("运动许可撤销后叫停失败(%s)", why)
                return
            self.arbiter.stop_sent(gen)

    async def _stop_confirm(self) -> None:
        """撤销后等运控确认停下(``stopped()``);过 :data:`STOP_CONFIRM_S` 还没停:再叫一次、
        记错误,确认之前一直不签新许可。"""
        a = self.arbiter
        if not a.stop_pending:
            return
        try:
            if a.stop_observed(await self.hal.stopped()):
                return
        except Exception:
            log.exception("问运控停了没有出错")
        from nexwar_agent.motion_permit import STOP_CONFIRM_S
        if a._mono() - a.stop_since > STOP_CONFIRM_S:
            log.error("撤销许可 %.1f 秒后运控还没确认停下(%s):再叫停", STOP_CONFIRM_S,
                      a.stop_pending)
            a.stop_since = a._mono()
            await self._revoke_stop(a.stop_pending, a.stop_gen)

    def _cap_now(self) -> float:
        """此刻有效的全狗限速(过期了就是不限)。"""
        sc = getattr(self, "_speed_cap", None)
        if sc is None or self._mono_ms() >= sc[1]:
            return math.inf
        return sc[0]

    def _force_gate(self) -> str:
        """W26:翻倒、被抱起来时不收、不起跑会让狗动的任务。W74 四期:被遮挡时也是。"""
        cover = getattr(self, "cover", None)
        if cover is not None and cover.covered:
            return "covered: 机器人被遮挡(雷达、相机都看不见):揭开之后才能动"
        if getattr(self, "force", None) is None:
            return ""
        st = self.force.state
        if st == "ok" and self.force is not None and self.force.owed:
            # W26 复查 2:姿态恢复了,可停车、急停还没确认做成:照旧锁着
            return "force: 翻倒、被抱起来后的安全处置尚未做完(" + "、".join(sorted(
                self.force.owed)) + "):做完之前不能动"
        if st == "flipped":
            return "flipped: 机器人翻倒:扶起来、解除急停之后才能动"
        if st == "lifted":
            return "lifted: 机器人被抱起(腿上不承重):放回地上之后才能动"
        return ""

    async def _watch_force(self) -> None:
        """W26(决策 52):每拍读姿态、受力判一次。
        - 翻倒:撤掉会让狗动的任务、停车、**软急停**(等人扶、人工解除);
        - 被抱起来:撤任务、停车(悬空迈腿会伤人);
        - 被撞:只报。
        都发事件(留个底、带时刻好对录像);翻倒、抱起来、恢复了都重发能力(站点按能力里的状态对账报警)。"""
        if self.force is None:
            return
        from nexwar_contract.hal import MotionStatus
        try:
            s = await self.hal.imu()
        except HalUnsupported:
            s = None
        try:
            motion: MotionStatus | None = await self.hal.motion_status()
        except Exception:                         # noqa: BLE001 - 说不清就不进基线、不判抱起来
            motion = None
        standing = motion in (MotionStatus.STANDING, MotionStatus.READY)
        # 工单 2:运控状态也给它(换姿势那几秒、趴着不判撞);读不到当「说不清」
        found = self.force.feed(s, self._now(), standing=standing,
                                motion=motion.value if motion is not None else "unknown")
        for f in found:
            log.warning("受力检测:%s %s", f.kind, f.data)
            self.events.emit(f"force_{f.kind}", f.data)
        self._force_moved(found)
        # 系统审查 S02:**先落盘、再做要等的安全动作** —— 等撤任务、停车的时候进程没了,重启也还记得
        # 危险和欠着的动作。写不进去照样马上做安全动作,标记留着下一拍再写。
        self._force_save()
        await self._force_secure()
        self._force_save()                        # 安全动作划掉了几样:再写一次
        key = (self.force.state, tuple(sorted(self.force.checks.items())),
               tuple(sorted(self.force.owed)))
        if key != self._force_told:
            self._force_told = key
            if self.transport.connected:
                await self._publish_caps()

    def _force_moved(self, found: Any) -> None:
        """D53 / T11:抱起来、翻倒 = 可能被搬动过,腿式里程不变、定位器也不一定跳 → 证明不了位置
        还有效:会话作废、旧锚不当证据(放回地上后要重新核对才签许可)。"""
        anchor = self.parts.nav.anchor if self.parts is not None else None
        mv = getattr(anchor, "moved_unobserved", None)
        if not callable(mv):
            return
        for f in found:
            if f.kind in ("lifted", "flipped"):
                mv("被抱起来" if f.kind == "lifted" else "翻倒")

    def _force_save(self) -> None:
        if self.force.dirty:                      # W26 复查 1:没写成盘的每拍重写,写成为止
            try:
                self.force.save()
            except OSError:
                log.exception("受力状态写不进盘(下一拍再写)")

    async def _force_secure(self) -> None:
        """W26 外审 1:翻倒、抱起来时欠着的安全动作**各做各的**、每拍补,确认做成了才划掉(落盘):
        - ``abort``:撤掉会让狗动的任务(对桩的改成停对桩、不出桩);
        - ``stop``:停车(先撤导航目标再停 HAL);
        - ``estop``:软急停,读回急停确实开着才算(只翻倒要)。
        一样失败不挡别的。"""
        f = self.force
        if not f.owed:
            return
        before = set(f.owed)
        why = f.state if f.state != "ok" else "force"     # 姿态恢复了还欠着(复查 2)
        if "abort" in f.owed:
            try:
                from nexwar_agent.commands import _MOTION_KINDS
                cur = self.processor.current
                if cur is not None and not cur.done and hasattr(cur, "force_stop"):
                    await cur.force_stop(why)
                await self.processor.abort_kinds(_MOTION_KINDS, why)
                cur = self.processor.current
                if cur is None or cur.done or cur.kind not in _MOTION_KINDS or cur.aborting:
                    f.owed.discard("abort")
            except Exception:
                log.exception("%s:撤任务没成(下一拍再撤)", f.state)
        if "stop" in f.owed:
            try:
                await self._stop_motion()
                f.owed.discard("stop")
            except Exception:
                log.exception("%s:停车没成(下一拍再停)", f.state)
        if "estop" in f.owed:
            try:
                await self.hal.emergency_stop(True)
                # W26 复查 3:要新鲜状态明确说软急停开着;estop_status 不知道时也回真,不能当证明
                if await self.hal.soft_estop_confirmed():
                    f.owed.discard("estop")
            except Exception:
                log.exception("翻倒了:软急停没成(下一拍再急停)")
        if f.owed != before:
            f.dirty = True

    def _motion_gate(self) -> str:
        if self._dock_hazard:
            return f"on_dock: 桩上危险,运动锁住({self._dock_hazard});离了桩确认之后才放"
        if self._on_dock is None:
            return "on_dock: 尚未确定是否在充电桩上"
        if self._on_dock:
            return "on_dock: 机器人在充电桩上:先出桩(派对桩任务出桩)"
        return ""

    async def _sense_dock(self) -> None:
        """每拍实测在不在桩上;挂着「桩上危险」的,实测离桩稳 5 秒才摘。"""
        from nexwar_agent.tasks.dock import SETTLE_S
        on: bool | None
        try:
            b = await self.hal.battery()
            on = bool(b.charging)
            try:
                on = on or str(await self.hal.recharge_status()) in ("docked", "docking",
                                                                     "charging")
            except Exception:  # noqa: BLE001 - 状态读不到:在充就是在桩上,不在充是不知道
                # W13 复查:不在充不等于离了桩(桩断电时狗照样停在桩上)
                on = True if on else None
        except Exception:  # noqa: BLE001 - 电池读不到:不知道
            on = None
        self._on_dock = on
        if self._dock_hazard:
            now = self._mono_ms()
            if on is False:
                self._dock_clear_ms = self._dock_clear_ms or now
                if now - self._dock_clear_ms >= SETTLE_S * 1000:
                    log.info("实测离了桩:桩上危险摘掉(%s)", self._dock_hazard)
                    self._dock_hazard = ""
                    self.events.emit("dock_hazard_cleared", {})
            else:
                self._dock_clear_ms = None

    def _dock_caps(self) -> dict[str, Any]:
        d: dict[str, Any] = {"mode": self.hal.hal_capabilities().recharge_mode,
                             "on_dock": self._on_dock}
        if self._dock_hazard:
            d["hazard"] = self._dock_hazard[:200]
        return d

    def _standoff_caps(self) -> dict[str, Any]:
        t = self._standoff_task()
        if t is None:
            return {"state": "idle"}
        d: dict[str, Any] = {"state": t.mode, "task_id": t.task_id}
        if t.mode == "cornered" and t.why:
            d["reason"] = t.why[:200]
        return d

    async def _map_command(self, cmd: Command) -> str | tuple[str, dict[str, Any]]:
        """地图、发布、发件箱命令:收下(空串)或拒绝原因。下载、载入、录包、重建都在后台做,做完发事件。
        **各用各的后台槽**(W00c5d 第二部分内部评审):重建一小时、下载十几分钟都不许挡出警;
        只有换图(载入、切坐标系)那一小段不接自动任务。"""
        from nexwar_contract.maps import MapRef, mapping_target, parse_map_build, parse_mapping
        kind = cmd.kind
        if kind not in self._extra_tasks():
            return "unsupported"
        if self._restarting:
            return "restarting"
        if kind == "relocalize":
            return await self._relocalize(cmd)
        if kind == "mark_home":
            return await self._mark_home(cmd)
        if kind == "fault_ack":
            return await self._fault_ack(cmd.payload)
        if kind == "fault_continuity":
            return self._fault_continuity(cmd.payload)
        if kind == "auto_voice":
            return await self._auto_voice(cmd.payload)
        if kind == "zones_set":
            return await self._zones_set(cmd)
        if kind == "route_net_set":
            return await self._route_net_set(cmd)
        if kind == "proc_log":
            return await asyncio.to_thread(self._proc_log, cmd.payload)
        if self.ops is not None and kind.startswith(("ops_", "cert_")):
            return await self._ops_command(kind, cmd.payload)
        if kind == "mapping_trail":
            n = cmd.payload.get("since", 0)
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                return "payload: since 要是不小于 0 的整数"
            starting = self._running(self._rec_job) and self._rec_action == "start"
            # POC Top Glove:开录时估的还能录几分钟、上一个包录完的小结(编排器给;仿真的没有)
            # 没有编排器(仿真)就不报:报 0 手机会当成盘满了(外审)
            orch = getattr(self.mapper, "orch", None)
            extra = {} if orch is None else {
                "est_minutes": int(getattr(orch, "est_minutes", 0) or 0),
                "last_record": dict(getattr(orch, "last_record", None) or {})}
            disk = await self._mapping_disk()
            return "", self.trail.since(n) | {"recording": bool(self.mapper.recording),
                                              "starting": starting} | extra | disk
        if kind == "mapping_preview":
            n = cmd.payload.get("since", 0)
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                return "payload: since 要是不小于 0 的整数"
            try:
                alive_fn = getattr(self.mapper, "preview_alive", None)
                alive = alive_fn() if callable(alive_fn) else True
                got = await asyncio.to_thread(self.mapper.preview, n)
            except Exception as exc:  # noqa: BLE001 —— 回 read_failed,别让这条命令没回执
                return f"read_failed: {type(exc).__name__}: {exc}"[:200]
            if got.get("live") and got.get("recording"):
                got["preview_running"] = alive
            starting = self._running(self._rec_job) and self._rec_action == "start"
            return "", got | {"starting": starting} | await self._mapping_disk()
        if kind.startswith("release_"):
            return await self._release_command(cmd)
        if kind in ("unbind", "wifi_confirm"):
            # W42:转给本机配网服务(清机在它那儿做,会把代理自己也停掉:先回执再清)
            if self.bind is None:
                return "unsupported: 此设备没有配网服务"
            p = cmd.payload
            if kind == "unbind":
                why = await asyncio.to_thread(self.bind.unbind, p.get("cert"))
            else:
                why = await asyncio.to_thread(self.bind.wifi_confirm, p.get("id"),
                                              p.get("approve"))
            self.events.emit(kind, {"task_id": cmd.task_id, "ok": not why,
                                    **({"reason": why} if why else {})})
            return why
        if kind == "outbox_retry":
            # 放隔离要拿上传线程的锁(它可能正卡在一次上传里):不在事件循环里等。
            n = await asyncio.to_thread(self._outbox_retry) if self._outbox_retry is not None \
                else 0
            self.events.emit("outbox_retry", {"task_id": cmd.task_id, "released": n})
            return ""
        try:
            if kind == "map_activate":
                ref = MapRef.from_wire(cmd.payload)
                home = _parse_home(cmd.payload.get("home"))
            elif kind == "mapping":
                action, name = parse_mapping(cmd.payload)
                target = mapping_target(cmd.payload)
            else:
                bag, map_id, version = parse_map_build(cmd.payload)
        except ContractError as exc:
            return f"payload: {exc}"
        loop = asyncio.get_running_loop()
        if kind == "map_activate":
            if self._running(self._map_job) or self._running(self._release_job):
                return "busy"
            self._map_job = loop.create_task(self._activate(ref, home, cmd.task_id))
            return ""
        if kind == "mapping":
            if self._running(self._rec_job):
                return "busy"
            if action == "start":
                if self.mapper.recording:
                    return "busy"
                if self._overheat_refusal("mapping"):
                    return "overheat"             # W46:过热降负载时不录新的(在线建很吃 CPU)
                if target is not None and self._running(self._build_job):
                    return "busy"                 # 还在重建 / 打包上一趟:不同时在线建
                f = self._storage() if self._storage is not None else None
                if f is not None and f.full():
                    return "storage_full"         # 录包很大:发件箱满了不录
            elif not self.mapper.recording:
                return "not_recording"
            pack = "site" if action == "start" and cmd.payload.get("pack") == "site" else "robot"
            self._rec_job = loop.create_task(self._record(action, name, cmd.task_id, target,
                                                          pack=pack))
            return ""
        if self._running(self._build_job) or self._running(self._rec_job) \
                or self.mapper.recording:
            return "busy"
        if not self._tasks_idle():
            return "busy"                         # 重建吃 CPU:开跑时不跟巡检抢(开跑后不挡出警)
        if self._overheat_refusal("map_build"):
            return "overheat"
        self._build_job = loop.create_task(self._build(bag, map_id, version, cmd.task_id))
        return ""

    async def _record(self, action: str, name: str, task_id: str,
                      target: tuple[str, str] | None = None, pack: str = "robot") -> None:
        """录包的开始、停止(在后台做:起、停 ros2 bag 要十几秒,不能在命令锁里等)。``pack="site"``
        (W75):站点让这一版在站点主机上打包。"""
        self._rec_action = action
        try:
            if action == "start":
                if target is None:
                    await self.mapper.start(name)
                elif pack == "site":
                    await self.mapper.start(name, target=target, task_id=task_id, pack="site")
                else:
                    await self.mapper.start(name, target=target, task_id=task_id)
                # 录上了:当场清空、换一趟(W00c6h 内审:不靠每拍看边沿 —— 两拍之间又停又开会漏)。
                self.trail.reset()
                self._trail_on = True
            else:
                await self.mapper.stop()
            self.events.emit("mapping", {"task_id": task_id, "action": action,
                                         "name": self.mapper.last_bag})
        except Exception as exc:  # noqa: BLE001 - 起不来/停不了:原因发给站点
            log.warning("录包 %s 没成:%s", action, exc)
            reason = f"{type(exc).__name__}: {exc}"[:200]
            self.events.emit("mapping_failed", {"task_id": task_id, "action": action,
                                                "reason": reason})
            if target is not None:
                # 这一版没建成:站点据此放开这个版本号(W09c2 内审阻断 2)
                self.events.emit("map_build_failed", {"task_id": task_id, "bag": "",
                                                      "map_id": target[0], "version": target[1],
                                                      "reason": reason})
        if action == "stop" and getattr(self.mapper, "pending", None) is not None \
                and not self._running(self._build_job):
            # 边走边建的(W09c2):打包放到重建那个后台槽里(吃 CPU,跟重建一样不挡出警)。停录报了错
            # 也照样收尾(服务层照样记了待打包;不收的话它一直挂着、之后都开不了 —— 外审复查阻断)
            self._build_job = asyncio.get_running_loop().create_task(
                self._finish_live(task_id))

    async def _release_command(self, cmd: Command) -> str | tuple[str, dict[str, Any]]:
        """发布命令(W00c5d 第三部分):装在后台做,双槽所在的盘不够不装;切、退要空闲(不跑任务、
        不在换图、录包、重建)、电量不低于 ``RELEASE_MIN_BATTERY_PCT``。收下切、退之后到重启之前
        什么都不再接(``_restarting``)。

        W00c6d:切版本按升级前检查的清单判(``release_precheck``),被拒时回执里带整份清单;
        ``release_precheck`` 只算清单、什么都不做。"""
        from nexwar_agent.release_precheck import first_block, report
        from nexwar_contract.releases import ReleaseRef, check_release_name
        try:
            if cmd.kind == "release_install":
                ref = ReleaseRef.from_wire(cmd.payload)
            elif cmd.kind in ("release_activate", "release_precheck"):
                name = check_release_name(cmd.payload.get("name"))
                schema = cmd.payload.get("mission_schema")
                if schema is not None and (isinstance(schema, bool) or not isinstance(schema, int)
                                           or schema < 1):
                    raise ContractError("mission_schema 要是 ≥1 的整数")
        except ContractError as exc:
            return f"payload: {exc}"
        if cmd.kind in ("release_activate", "release_precheck"):
            items, needs = await self._release_precheck(name, schema)
            if cmd.kind == "release_precheck":
                return "", report(name, items, needs)
            reason = first_block(items)
            if reason == "busy":
                # 真机 11-25「我一直点立即切换一直显示 busy」:说清在忙什么、要等什么
                reason = "busy: " + next((it.detail for it in items if it.code == "busy"),
                                         "机器人在忙")
            if reason:
                return reason, report(name, items, needs)
            self._restarting = True               # 清单里的空闲是最后取的,取完到这儿没有让出
            self._release_job = asyncio.get_running_loop().create_task(
                self._release_switch("activate", name, cmd.task_id))
            return ""
        if self._running(self._release_job) or self._running(self._map_job):
            return f"busy: {self._busy_reason()}"
        if cmd.kind == "release_install":
            if not self.releases.disk_ok(ref.size):
                return "storage_full"             # 下载、解开、落槽、建 venv 都在系统盘上
            job = self._release_install(ref, cmd.task_id)
            self._release_job = asyncio.get_running_loop().create_task(job)
            return ""
        if self._busy_reason():
            return f"busy: {self._busy_reason()}"  # 重启那几秒谁都停不了它;也会悄悄掐掉录包、重建
        try:
            battery = (await self.hal.battery()).percent
        except Exception:  # noqa: BLE001 - 读不到电量(适配器还没收到第一帧):不切
            return "battery_unknown"
        if battery < RELEASE_MIN_BATTERY_PCT:
            return "low_battery"                  # 切过去起不来还要再退、再起一次
        if not self.releases.disk_ok(0):
            return "storage_full"                 # 在途标记、幂等记录、事件簿都要写得进去
        if not self.releases.can_roll_back():
            return "nothing_to_roll_back"
        if self._busy_reason():
            return f"busy: {self._busy_reason()}"  # 上面读电量让出过一次:收下之前再看一眼
        self._restarting = True
        self._release_job = asyncio.get_running_loop().create_task(
            self._release_switch("rollback", "", cmd.task_id))
        return ""

    async def _relocalize(self, cmd: Command, *, auto: bool = False) -> Any:
        """设位置(W00c6e):人给一个地图位姿(或者「狗在原点」),同时记下此刻的里程,锁定锚定。**狗要停着**
        (丢定位暂停时狗停着,可以给;正在走的时候不行)。坐标按狗当前加载的那张图;命令里带了图号就核。"""
        p = cmd.payload
        m = self.loaded_map
        if self.parts is None or m is None:
            return "no_map"
        if "map_id" in p or "map_version" in p:
            if (p.get("map_id"), p.get("map_version")) != m:
                return "map_mismatch"
        if self._running(self._map_job) or self._switching:
            return "busy: 在换图"                 # 给的是这张图上的位置,换完就作废(W09a 内审应修 2)
        found: dict[str, Any] | None = None
        scan_ref: Any = None
        sh_att: str | None = None
        if "confirm" in p:
            return self._confirm_loc(p)
        if "global" in p:
            # W41:自动找位置 —— 拿此刻看到的墙那一层在整张图上套
            if p.get("global") is not True:
                return "payload: global 只能是 true"
            if not self._global_ok():
                return "unsupported: 此机器人不能自动找位置(要配避障和定位器)"
            if getattr(self, "shadow3d", None) is not None:
                self._sh_find_n += 1
                sh_att = f"{self.boot_id}-f{self._sh_find_n}"
            got = await self._global_find()
            if sh_att is not None:
                self._shadow_stage("find", got if isinstance(got, str) else "found",
                                   self.parts.nav.anchor, None,
                                   None if isinstance(got, str) else got[0], attempt=sh_att)
            if isinstance(got, str):
                return got
            pose, found, scan_ref = got
            source = "auto_global" if auto else "global"
        elif "at_home" in p:
            if p.get("at_home") is not True:
                return "payload: at_home 只能是 true"
            home = self.parts.home
            if home is None:
                return "no_home"
            pose = (home.pose.position.x, home.pose.position.y, home.pose.yaw)
            source = "home"
        else:
            vals = []
            for k in ("x", "y", "yaw"):
                v = p.get(k)
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                    return f"payload: {k} 要是有限数"
                vals.append(float(v))
            pose = (vals[0], vals[1], vals[2])
            source = "manual"
        cur = self.processor.current
        if cur is not None and not cur.done and cur.kind in ("goto", "patrol") \
                and self.parts.engine.state not in (RunState.PAUSED, RunState.SUSPENDED):
            # 任务跑着、狗只是一时停着(驻留、两段之间)不收:当场改了下一段怎么走(W00c6e 内审阻断 2)。
            # 丢定位暂停、人工暂停/接管时收。
            return "busy"
        o = await self.hal.odometry()
        if not o.valid:
            return "odom_invalid"                 # 先说里程读不到:这时 stopped() 也答不上来
        if not await self.hal.stopped():
            return "moving"
        if found is not None:
            # 复查 N1、N5:读里程、问停没停的这会儿狗动了 —— 拿**刚从狗上读到的**里程比(导航那边的
            # 缓存可能还没跟上);问完停没停再读一次
            o2 = await self.hal.odometry()
            if not (o2.valid and self.globalloc.still_valid(scan_ref, (o.x, o.y, o.yaw))
                    and self.globalloc.still_valid(scan_ref, (o2.x, o2.y, o2.yaw))):
                return "not_found: 找位置的这段时间机器人动了,停稳了再试一次"
        loc = self.parts.nav.anchor
        if auto and found is not None and isinstance(loc, BridgeLocalizer) \
                and loc.agrees((o.x, o.y, o.yaw), pose):
            # Phase 2b:图上没有另一处也很像的,当绝对位置证据(候选卡在「没有能核的锚」时用得上)
            if not isinstance(found.get("rival"), dict):
                loc.confirm_found(pose)
            return "same: 定位器此刻给的位置跟找到的一致,不打扰它"
        if auto and isinstance(loc, BridgeLocalizer) and (
                self.loaded_map != m or loc.ok(bool(getattr(self.parts.nav, "odom_ok", True)))):
            # 外审 r2 #3:套图这几秒定位自己好了(或换了图):不拿找到的去打断它
            return "same: 找的这会儿定位已经好了,不打扰它"
        if isinstance(loc, BridgeLocalizer):
            # 配了定位器(W09a):请它按人给的位置(初值)重定位;稳下来的时候修正量经 on_corrected
            # 交给引擎。自动找到的(W41)给大一点的偏差,定位器在附近再找。
            from nexwar_agent.globalloc import GLOBAL_SIGMA_M
            why = await (loc.relocalize(m, pose, GLOBAL_SIGMA_M, human=not auto,
                                        evidence="search")
                         if found is not None else loc.relocalize(m, pose))
            if getattr(self, "shadow3d", None) is not None:
                g = getattr(loc, "pose_gen", None)
                att = sh_att or f"{self.boot_id}-{source}-{self._now()}"
                if not why and isinstance(g, int):
                    self._sh_attempts[g] = att
                    while len(self._sh_attempts) > 64:
                        self._sh_attempts.pop(next(iter(self._sh_attempts)))
                self._shadow_stage("reloc", why or "accepted", loc, g if not why else None, pose,
                                   committed=not why, attempt=att)
            if why:
                return why
            self._scan_relocs = 0
            self._soft_check = bool(found and found.get("refine"))
            if found is not None and isinstance(found.get("rival"), dict):
                await self._mark_unconfirmed(loc, found)
            if not auto:
                # 人给的位置:RTK 核对之前的结论作废、一阵子不按 RTK 自动请(W09e 内审应修 4)
                self._rtk_check.human_override(self._mono())
                loc.rtk_disagree = ""
                # 人设过了(W68):自动找位置从头算,给这次设的位置留出对上的时间
                self._find_since, self._find_tries, self._find_human = self._mono(), 0, True
        else:
            delta = loc.anchor(m, pose, (o.x, o.y, o.yaw))
            # 引擎记的出发点与来路按修正量挪过去(修正量给不出就来路作废);丢定位的次数从头算。
            self.parts.engine.relocalized(delta)
        self.events.emit("relocalized", {"task_id": cmd.task_id, "source": source,
                                         "map_id": m[0], "map_version": m[1],
                                         "x": round(pose[0], 3), "y": round(pose[1], 3),
                                         "yaw": round(pose[2], 4)} | (found or {}))
        if found is not None:
            return "", found
        return ""

    async def _mark_unconfirmed(self, loc: Any, found: dict[str, Any]) -> None:
        """用户 11-27:自动找到的位置图上另有一处也很像 —— 照用,但标可疑、等人确认。丢定位停着的
        那一趟(goto、巡检……)不接着走:中止,机器人原地停着,人确认了再派。"""
        r = found["rival"]
        loc.rival = r
        loc.unconfirmed = (f"位置是自动找的,图上另一处 ({r['x']:.1f}, {r['y']:.1f}) 也很像"
                           f"(贴合度 {found['fit']:.2f} 对 {r['fit']:.2f}),说不准是哪一处:"
                           "看画面确认位置没错,或者在地图上给它设位置")
        log.warning("自动找位置:%s", loc.unconfirmed)
        if await self.processor.abort_kinds(_AUTONOMOUS_KINDS, "loc_unconfirmed"):
            log.warning("位置可疑:中止正在跑(丢定位停着)的那一趟")

    def _device_fault_state(self) -> tuple[str, str]:
        dev = self.parts.device if self.parts is not None else None
        fs = getattr(dev, "fault_state", None)
        return fs() if callable(fs) else ("", "")

    def _teleop_fault_gate(self) -> tuple[str, str]:
        """D64:我方遥控(``teleop`` 来源)按故障状态分三档 —— 只管**我方**发的速度,管不到厂家 App /
        遥控器,也不抢控制权:

        - **致命故障此刻在**(厂家报 fatal)→ ``refuse``:普通遥控一律不发。厂家的等级 / 停机语义
          没有书面说明(B3 / B5),不知道哪些致命故障下还能安全走,按都不能处理(保守,待所有者 /
          厂家确认);救援走厂家控制权或人到场;
        - **故障状态不明**(断流、过期、HAL 没声明)→ ``cap``:只许慢速(:data:`TELEOP_UNKNOWN_MPS`,
          :data:`TELEOP_UNKNOWN_RADPS`,暂定)—— 可能正是要把机器人挪到安全处,但不知道有没有故障;
        - 故障消了只是锁着没确认、定位丢了、存储坏了、``none`` 机型 → 照常(遥控是救援手段)。"""
        if self.parts is None:
            return "", ""
        if self._device_fault_contract() == "none":
            return "", ""
        kind, txt = self._device_fault_state()
        if kind == "fatal":
            return "refuse", f"致命故障在,我方遥控不发(待厂家说明哪些故障下能安全移动):{txt}"[:200]
        if kind or self._device_fault_contract() == "":
            return "cap", f"故障状态不明,遥控限慢速:{txt}"[:200]
        return "", ""

    def _continuity_arm(self) -> None:
        """D64 / R8b:只做一次。``snapshot`` 机型(重连后读到的就是完整故障列表,所以从不明恢复时
        不锁)从**正常退出记录**起来、没锁 → 锁成「连续性待证」:本机证明不了上次正常退出之后
        没有别的进程跑过、锁过又一笔都没写进盘。站点按启动记录证明连续才解(或人确认)。
        ``fresh`` 机型(D1 Max)每次启动本来就锁着要人确认;``none`` / 没声明的不适用。"""
        if getattr(self, "_cont_armed", False):
            return
        self._cont_armed = True
        fl = self.fault_latch
        if (self._device_fault_contract() == "snapshot" and fl.latched is None
                and fl.prev_state == "clean_stop"):
            fl.latch(_FL.CONTINUITY_WHY)

    def _fault_continuity(self, p: dict[str, Any]) -> str | tuple[str, dict[str, Any]]:
        """D64:站点按启动记录回的连续性证明(``{"instance", "prev", "gen", "ok", "why"}``)。

        - 不是给本进程的(实例号对不上)→ ``stale_instance``,不动;
        - 站点说不连续(``ok`` 假)→ 改锁成 :data:`~nexwar_agent.fault_latch.DISCONTINUITY_WHY`
          (要人确认);
        - 站点说连续 → 只解「连续性待证」这一种,要落盘。别的锁存不受影响。"""
        fl = self.fault_latch
        inst, prev, gen, ok = p.get("instance"), p.get("prev"), p.get("gen"), p.get("ok")
        if not isinstance(inst, str) or not isinstance(prev, str) or not isinstance(ok, bool) \
                or isinstance(gen, bool) or not isinstance(gen, int):
            return "payload: 要 instance、prev(字符串)、gen(整数)、ok(真假)"
        if inst != fl.instance:
            return "stale_instance: 证明的是代理另一次启动"
        if not ok:
            if fl.latched == _FL.CONTINUITY_WHY:
                why = str(p.get("why") or "")[:200]
                fl.latch(f"{_FL.DISCONTINUITY_WHY}:{why}" if why else _FL.DISCONTINUITY_WHY)
            return "", {"cleared": False, "latched": fl.latched}
        why = fl.prove_continuity(prev, gen)
        if why:
            return why
        self.events.emit("fault_ack", {"gen": gen, "by": "site_continuity",
                                       "items": _FL.CONTINUITY_WHY})
        return "", {"cleared": True}

    def _fault_state_now(self) -> tuple[str, str]:
        """SF4 持续故障联锁,给运动许可用:设备桥的当前故障状态 + 本进程的锁存。

        致命故障在 → ``fatal``(同时锁存);消了但没人确认 → ``latched``;
        读不到 / 过期 → ``unknown``。"""
        self._continuity_arm()
        kind, txt = self._device_fault_state()
        prev = getattr(self, "_fatal_prev", None)
        # DEV-42:从「没致命故障」变成「有」= 新的一次发生,同样内容也加世代(操作员看到的是上一次)
        fresh = kind == "fatal" and prev != "fatal"
        self._fatal_prev = kind
        # D51 / S3:故障来源从「不明」(刚启动、断开、过期)恢复成健康,而 HAL 只保证「新鲜」、不保证
        # 「完整快照」(``faults="fresh"``,D1 Max 现在就是):不明的那段里厂家只推一次的故障
        # 可能漏掉 → 锁上要人确认,不把「重连后没看到」当成「没发生」。``snapshot`` 的 HAL
        # (重连后读到的就是当前完整故障列表)不锁;``none`` 的机型没有故障接口,不适用。
        if kind == "" and prev != "" and self._device_fault_contract() == "fresh":
            seen = getattr(self, "_fault_seen_ok", False)
            self.fault_latch.latch(FAULT_GAP_WHY if seen else FAULT_START_WHY,
                                   new_occurrence=True)
        if kind == "":
            self._fault_seen_ok = True
        if kind == "fatal":
            self.fault_latch.latch(txt, new_occurrence=fresh)   # 先落盘;写不进去内存里也锁着
            return kind, txt
        if self.fault_latch.latched is not None:
            return "latched", self.fault_latch.latched
        return kind, txt

    def _device_fault_contract(self) -> str:
        dev = self.parts.device if self.parts is not None else None
        fc = getattr(dev, "fault_contract", None)
        return str(fc()) if callable(fc) else ""

    def _latch_category(self) -> str:
        """D52:锁存是哪一类(界面分开说;确认的条件都一样)。没锁 = 空。"""
        from nexwar_agent import fault_latch as F
        fl = self.fault_latch
        if fl.latched is None:
            return ""
        if fl.store_error or fl.latched == F.STORE_WHY:
            return "store_failure"
        if fl.latched.startswith(F.DISCONTINUITY_WHY):
            return "abnormal_restart"
        return {F.MISSING_WHY: "first_install", F.ABNORMAL_WHY: "abnormal_restart",
                F.PREV_UNPROVEN_WHY: "abnormal_restart",
                F.CONTINUITY_WHY: "continuity_pending",
                F.OLD_FORMAT_WHY: "upgrade", FAULT_START_WHY: "fault_source_gap",
                FAULT_GAP_WHY: "fault_source_gap"}.get(fl.latched, "fault")

    def _ack_blockers(self) -> list[str]:
        """D52:此刻确认会被拒的原因(机器人确认时再核一遍,这里只给界面看)。

        - ``fault_present`` 致命故障还在;``fault_unknown`` 读不到 / 过期;``no_fault_source`` 这台
          没有故障接口(没有任何故障证据,不能显示可确认);
        - ``store_error`` 锁存写不进盘;
        - ``not_stopped`` 没停稳;``motion_unknown`` 问不到运控停了没有。"""
        out: list[str] = []
        if self.fault_latch.latched is None:          # 没锁就没有要确认的(也不因此重发能力)
            return out
        src = self._device_fault_contract()
        kind, _ = self._device_fault_state()
        if src == "none":
            out.append("no_fault_source")
        elif kind == "fatal":
            out.append("fault_present")
        elif kind:
            out.append("fault_unknown")
        if self.fault_latch.store_error:
            out.append("store_error")
        st = getattr(self, "_stopped_now", None)
        if st is None:
            out.append("motion_unknown")
        elif not st:
            out.append("not_stopped")
        return out

    async def _fault_ack(self, p: dict[str, Any]) -> str | tuple[str, dict[str, Any]]:
        """SF4:人确认致命故障已处理(``{"confirm": true, "gen": 世代, "by": 谁}``)。

        - 世代号要跟当前锁存对上(确认竞态:确认那一刻又锁了新内容就拒,``stale_gen``);
        - 此刻故障状态要**健康**:故障还在(``fault_present``)、读不到 / 过期(``fault_unknown``)
          都不收;
        - 解锁先落盘,写不进去不解(``store_failed``);
        - 没锁存也收(回 ``cleared: false``),重复点不报错;
        - 确认只解锁存,**不恢复**任何旧任务。权限在站点(管理员);站点审计是权威记录,这里只记一笔。"""
        if p.get("confirm") is not True:
            return "payload: confirm 只能是 true"
        gen = p.get("gen")
        if isinstance(gen, bool) or not isinstance(gen, int):
            return "payload: gen 要是整数(能力 fault_ack.gen,确认的是哪一次锁存)"
        by = p.get("by") if isinstance(p.get("by"), str) else ""
        inst = p.get("instance")
        if not isinstance(inst, str) or not inst:
            return "payload: instance 要是字符串(能力 fault_ack.instance,确认的是哪一次启动的锁存)"
        if self._device_fault_contract() == "none":
            return "no_fault_source: 这台没有故障接口,没有故障证据可确认"
        kind, txt = self._device_fault_state()
        if kind == "fatal":
            return f"fault_present: 致命故障还在:{txt}"
        if kind:
            return f"fault_unknown: 读不到当前故障状态,不能确认:{txt}"
        # D52:锁着的时候停稳了才收(确认那一刻再问一次运控,不用缓存);没锁存的重复确认是空操作
        if self.fault_latch.latched is not None:
            try:
                stopped = bool(await self.hal.stopped())
            except Exception as exc:  # noqa: BLE001 - 问不到 = 不知道,不收
                return f"motion_unknown: 问不到机器人停了没有:{exc}"[:200]
            if not stopped:
                return "not_stopped: 机器人还在动,停稳以后再确认"
        was = self.fault_latch.latched
        why = self.fault_latch.ack(gen, by=by, instance=inst)
        if why:
            return why
        return "", {"cleared": was is not None, "gen": self.fault_latch.gen}

    def _confirm_loc(self, p: dict[str, Any]) -> str | tuple[str, dict[str, Any]]:
        """用户 11-27:人看了画面,确认自动找到的位置没错(``{"confirm": true}``):不再可疑。
        本来就不可疑也收(回 ``confirmed: false``),重复点不报错。"""
        if p.get("confirm") is not True:
            return "payload: confirm 只能是 true"
        loc = self.parts.nav.anchor
        was = bool(getattr(loc, "unconfirmed", ""))
        if was:
            log.warning("人确认了自动找到的位置:%s", loc.unconfirmed)
            loc.unconfirmed, loc.rival = "", None
        return "", {"confirmed": was}

    def _loc_unconfirmed(self) -> str:
        if self.parts is None:
            return ""
        return str(getattr(self.parts.nav.anchor, "unconfirmed", "") or "")

    def _global_ok(self) -> bool:
        return (self.globalloc is not None and self.globalloc.ready and self.parts is not None
                and isinstance(self.parts.nav.anchor, BridgeLocalizer))

    def _maybe_auto_find(self) -> None:
        """W68 开机自己找位置(用户 2026-11-02):定位不可信连着 :data:`AUTO_FIND_WAIT_S` 秒(人刚设过
        位置 :data:`AUTO_FIND_HUMAN_GRACE_S` 秒)就后台跑一次全图找位置;找到了(跟定位器此刻给的
        不一致)请定位器按它重定位,找不到把原因写进定位的「为什么不可信」(遥测、站点「定位不可信:无法派单」
        告警都带它)并报事件。一段不可信里最多 :data:`AUTO_FIND_MAX` 次;人设位置照常收,设了
        从头算。可信之前导航本来就起不来。"""
        if not self._global_ok() or self.loaded_map is None or self._running(self._find_job):
            return
        anchor = self.parts.nav.anchor
        now = self._mono()
        if self._find_map != self.loaded_map:
            self._find_map, self._find_since, self._find_tries = self.loaded_map, None, 0
            self._find_next = -math.inf
        if anchor.ok(bool(getattr(self.parts.nav, "odom_ok", True))):
            self._find_since, self._find_tries, anchor.find_note = None, 0, ""
            self._find_human = False
            return
        if self._find_since is None:
            self._find_since = now
        wait = AUTO_FIND_HUMAN_GRACE_S if self._find_human else AUTO_FIND_WAIT_S
        if (now - self._find_since < wait or now < self._find_next
                or self._running(self._map_job) or self._switching):
            return
        if self._find_tries >= AUTO_FIND_MAX:              # W71:上一轮用完、隔够了:新开一轮
            log.info("开机自己找位置:上一轮 %d 次没找到,隔了 %g 秒,再开一轮", AUTO_FIND_MAX,
                     AUTO_FIND_ROUND_S)
            self._find_tries = 0
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._find_next = now + AUTO_FIND_RETRY_S          # 跑完按结果再定
        self._find_job = loop.create_task(self._auto_find())

    async def _auto_find(self) -> None:
        m = self.loaded_map
        if m is None:
            return
        now_ms = self._now()
        self._find_seq += 1
        cmd = Command(command_id=f"auto-find-{self._find_seq}", task_id="auto-find",
                      kind="relocalize", issued_at=now_ms, expires_at=now_ms + 60_000,
                      control_epoch=0, payload={"global": True})
        async with self._cmd_lock:                         # 跟站点来的命令(人设位置)排队
            # 外审 r1 #3:等锁这会儿人可能刚设了位置、定位可能已经好了 —— 拿到锁再看一遍
            human_fresh = self._find_human and self._find_since is not None \
                and self._mono() - self._find_since < AUTO_FIND_HUMAN_GRACE_S
            if self.loaded_map != m or human_fresh \
                    or self.parts.nav.anchor.ok(bool(getattr(self.parts.nav, "odom_ok", True))):
                return
            # 外审 r1 #9:有任务在跑、机器人在动就不找(不计次、不报),过一会儿再看
            cur = self.processor.current
            if (cur is not None and not cur.done) or not await self.hal.stopped():
                self._find_next = self._mono() + AUTO_FIND_RETRY_S
                return
            if await self._lying():
                # W71:趴着雷达太低,对不上图(11-03 8 分钟用完 3 次):不找、不计次,站起来再找
                self.parts.nav.anchor.find_note = "机器人趴着:雷达太低对不上图,站起来后自动找位置"
                self._find_next = self._mono() + AUTO_FIND_RETRY_S
                return
            got = await self._relocalize(cmd, auto=True)
        why = got if isinstance(got, str) else got[0]
        anchor = self.parts.nav.anchor
        now = self._mono()
        if not why:
            self._find_tries += 1
            self._find_next = now + AUTO_FIND_EVERY_S
            log.warning("开机自己找位置:找到了(第 %d 次),请定位器按它重定位", self._find_tries)
            return
        if why.startswith("same"):
            log.info("开机自己找位置:%s", why)
            self._find_next = now + AUTO_FIND_EVERY_S
            return
        kind = self._find_kind if why.startswith("not_found") else ""
        if kind not in ("off_map", "ambiguous"):
            # 还没有点云、机器人在动、在忙……:不算一次,过一会儿再看
            log.info("开机自己找位置这次没找:%s", why)
            self._find_next = now + AUTO_FIND_RETRY_S
            return
        self._find_tries += 1
        self._find_next = now + AUTO_FIND_EVERY_S
        detail = why.removeprefix("not_found: ")
        note = ("位置偏差过大:机器人可能不在地图上(或周围变化太大)" if kind == "off_map"
                else "有几处差不多像,无法确定机器人在哪")
        if self._find_tries >= AUTO_FIND_MAX:
            note += (f";自动找位置 {AUTO_FIND_MAX} 次未成功,"
                     f"{AUTO_FIND_ROUND_S / 60:g} 分钟后再找一轮,或请到场设位置")
            self._find_next = now + AUTO_FIND_ROUND_S
        else:
            note += ",请到场设位置"
        anchor.find_note = note
        log.warning("开机自己找位置没找到(第 %d 次):%s —— %s", self._find_tries, note, detail)
        self.events.emit("loc_not_found", {"map_id": m[0], "map_version": m[1], "cause": kind,
                                           "reason": note, "detail": detail[:200],
                                           "try": self._find_tries})

    async def _lying(self) -> bool:
        """运控明说趴着(读不到、说不清都当没趴)。"""
        from nexwar_contract.hal import MotionStatus
        try:
            return await self.hal.motion_status() == MotionStatus.LYING
        except Exception:                                  # noqa: BLE001 - 说不清就照常找
            return False

    async def _global_find(self) -> str | tuple[tuple[float, float, float], dict[str, Any], Any]:
        """自动找位置(W41):→ 拒收原因,或者 (位姿, 回执里带的东西)。"""
        from nexwar_agent import globalloc as G
        from nexwar_agent.globalloc import GlobalLocError, decide
        self._find_kind = ""
        try:
            ref = self.globalloc.scan_ref()
            pts = self.globalloc.scan()
            cands = await self.globalloc.locate(pts)
        except GlobalLocError as exc:
            self._find_kind = "no_scan"
            return f"not_found: {exc}"[:200]
        if not self.globalloc.still_valid(ref):
            # 外审 R3、复查 N1:算的这段时间狗动了 —— 结果对不上此刻(来了新点云、狗没动不算,N4)
            return "not_found: 找位置的这段时间机器人动了,停稳了再试一次"
        best, why = decide(cands, soft=True)      # 真机 11-24:先交定位器精配,稳下来再复核
        top = [c.to_wire() for c in cands[:3]]
        if best is None and not await self.hal.stopped():
            # 外审 r2 #9:套图途中机器人动了(里程缓存可能还没跟上):这次的「没找到」不算数
            return "not_found: 找位置的这段时间机器人动了,停稳了再试一次"
        from nexwar_agent.globalloc import MIN_FIT, SOFT_FIT
        if best is None:
            self._find_kind = "off_map" if not cands or cands[0].fit < SOFT_FIT else "ambiguous"
            return f"not_found: {why}"[:200]
        got = {"fit": round(best.fit, 3), "candidates": top}
        r = G.rival(cands, best)
        if r is not None:
            got["rival"] = r.to_wire()            # 用户 11-27:另一处也很像,认了也标可疑
        if best.fit < MIN_FIT:
            got["refine"] = True                  # 先认的:定位器精配完复核(_scan_check)
        return (best.x, best.y, best.yaw), got, ref

    async def _mapping_disk(self) -> dict[str, Any]:
        """真机 11-25:建图时录包占了多少、盘还剩多少(``{"disk": …}``);说不清就不带。每份最多算一次 /
        5 秒(轨迹每 2 秒问一次,几十 GB 的包要走一遍目录)。"""
        fn = getattr(self.mapper, "disk_view", None)
        if not callable(fn):
            return {}
        now = self._mono()
        cached = getattr(self, "_disk_cache", None)
        if cached is None or now - cached[0] >= 5.0:
            try:
                got = await asyncio.to_thread(fn)
            except Exception:
                log.exception("录包占盘算不出来")
                got = None
            cached = self._disk_cache = (now, got)
        return {"disk": cached[1]} if cached[1] else {}

    async def _auto_voice(self, payload: dict[str, Any]) -> str:
        """真机 11-25:站点说跟人有关的自动话术放不放(布防、没静音才放)。变了马上报能力。"""
        on = payload.get("person")
        if not isinstance(on, bool):
            return "payload: person 要 true / false"
        if on != self.autovoice.person:
            log.info("自动话术(有人走近、人多):站点说%s", "放" if on else "不放")
            self.autovoice.person = on
            if self.transport.connected:
                await self._publish_caps()
        return ""

    async def _mark_home(self, cmd: Command) -> str | tuple[str, dict[str, Any]]:
        """在当前位置标原点(W00c6f):用**此刻锚定后的地图位姿**当这张图上的原点。狗要停着、不在忙;定位
        要好 —— 锚过、里程新鲜、偏差不大于 ``HOME_MAX_SIGMA_M``。收下:**先落盘**(``homes.json``,
        重启照用;落不了盘就拒)再生效(返航目标、起飞检查),位置放在回执里给站点登记(站点是权威)。

        ``target: "standby"``(W13a,决策 16:原点与待命点拆开):同样的检查、同样回位置,但**不动原点**
        —— 站点拿它登记一个待命点。能力里 ``mark_home.standby`` 报了站点才发(老代理不认这个字段,
        会当成标原点)。"""
        m = self.loaded_map
        if self.parts is None or m is None:
            return "no_map"
        name = cmd.payload.get("name", "home")
        if not isinstance(name, str) or not _HOME_NAME.fullmatch(name):
            return "payload: name 只许字母、数字、. _ -(1–64 字)"
        target = cmd.payload.get("target", "home")
        if target not in ("home", "standby"):
            return "payload: target 只许 home 或 standby"
        busy = self._home_busy()
        if busy:
            return f"busy: {busy}"
        if any(k in cmd.payload for k in ("x", "y", "yaw")):
            return self._mark_home_at(cmd, m, name, target)
        if not await self.hal.stopped():
            return "moving"
        h = await self.hal.health()
        o = await self.hal.odometry()
        anchor = self.parts.nav.anchor
        why = anchor.why_not(h.loc_quality > 0.0 and o.valid)
        if why:
            return f"loc_poor: {why}"
        if anchor.sigma_xy > HOME_MAX_SIGMA_M:
            return (f"loc_poor: 位置偏差可能到 {anchor.sigma_xy:.1f} m(标原点要不大于 "
                    f"{HOME_MAX_SIGMA_M:g} m),先在这儿设一次位置再标")
        est = anchor.estimate((o.x, o.y, o.yaw))
        if est is None:
            return "loc_poor: 报不出地图位姿"
        if (est.map_id, est.map_version) != m or self.loaded_map != m:
            return "busy: 刚换了图"
        data = {"map_id": m[0], "map_version": m[1], "x": round(est.x, 3),
                "y": round(est.y, 3), "yaw": round(est.yaw, 4), "sigma_m": round(est.sigma_xy_m, 2),
                "target": target}
        if target == "standby":
            return "", data                       # 待命点归站点管:狗上什么都不改
        try:
            self.homes.put(m[0], m[1], (est.x, est.y, est.yaw), now_ms=self._now())
        except OSError as exc:
            log.warning("标原点落不了盘:%s", exc)
            return f"persist_failed: {exc}"[:200]
        self.parts.home = HomePoint(map_id=m[0], pose=Pose.from_xy_yaw(est.x, est.y, est.yaw),
                                    marked_at_ms=self._now(),
                                    note=f"W00c6f:在当前位置标的({name})")
        self.events.emit("home_marked", {"task_id": cmd.task_id, "name": name, **data})
        return "", data

    def _mark_home_at(self, cmd: Command, m: tuple[str, str], name: str,
                      target: str) -> str | tuple[str, dict[str, Any]]:
        """定位实施 Phase 4(V0.2.1 §9.1,评审「建图原点与初始定位解耦」):按给的**地图坐标**标原点 ——
        确定性的坐标操作,不需要机器人先定位、不用停在那儿(建完图、还没定位时就能设)。带了图号就核。
        它**不是**定位证据:设完之后第一次定位照样按先验 + 独立核对。"""
        p = cmd.payload
        if ("map_id" in p or "map_version" in p) \
                and (p.get("map_id"), p.get("map_version")) != m:
            return "map_mismatch"
        vals = []
        for k in ("x", "y", "yaw"):
            v = p.get(k)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                return f"payload: {k} 要是有限数"
            vals.append(float(v))
        x, y, yaw = vals
        data = {"map_id": m[0], "map_version": m[1], "x": round(x, 3), "y": round(y, 3),
                "yaw": round(yaw, 4), "sigma_m": 0.0, "target": target, "given": True}
        if target == "standby":
            return "", data
        try:
            self.homes.put(m[0], m[1], (x, y, yaw), now_ms=self._now())
        except OSError as exc:
            log.warning("标原点落不了盘:%s", exc)
            return f"persist_failed: {exc}"[:200]
        assert self.parts is not None
        self.parts.home = HomePoint(map_id=m[0], pose=Pose.from_xy_yaw(x, y, yaw),
                                    marked_at_ms=self._now(),
                                    note=f"按给的地图坐标标的({name},不需要定位)")
        self.events.emit("home_marked", {"task_id": cmd.task_id, "name": name, **data})
        return "", data

    def _proc_log(self, payload: dict[str, Any]) -> str | tuple[str, dict[str, Any]]:
        """建图进程日志(W00c6g,在线程里跑):``{}`` 列表,``{name, bytes?}`` 那一个的尾巴。"""
        from nexwar_agent import proc_logs
        d = Path(self.mapper.log_dir)
        try:
            if "name" not in payload:
                return "", proc_logs.list_logs(d)
            return "", proc_logs.tail(d, payload)
        except proc_logs.LogError as exc:
            return str(exc)
        except OSError as exc:
            return f"read_failed: {exc}"[:200]

    def _loc_corrected(self, delta: tuple[float, float, float] | None, human: bool) -> None:
        """定位器跳过之后稳下来、重定位完(W09a):同人工重设(W00c6e),来路、出发点按修正量挪;给不出
        就来路作废。人给的位置、或者修正量很小(:func:`small_correction`,定位器本来是对的、只是晚;
        11-02 工单 18)才把丢定位的次数从头算;大的修正(来回跳、锁错)照算(内审应修 4)。

        W41:稳下来之后拿点云套图核一遍(:meth:`_scan_check`,后台):现场 MOLA 两次锁到 5 m 外的
        错解,自己还说可信。"""
        if self.parts is not None:
            self.parts.engine.relocalized(delta, reset_attempts=human or small_correction(delta))
        if self._global_ok() and not self._running(self._scan_job):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._scan_job = loop.create_task(self._scan_check(self._mono()))

    def _maybe_conflict_check(self) -> None:
        """工单 10(2026-10-28 3z.18):设错位置后定位器自己回对了,代理却一直「对不上,请重新设位置」。
        卡在对不上就拿点云在两处各套一次图(冷却 :data:`CONFLICT_EVERY_S` 秒)。"""
        if not self._global_ok() or self._running(self._conflict_job):
            return
        if self._mono() < self._conflict_next or self.parts.nav.anchor.conflict_poses() is None:
            return
        self._conflict_next = self._mono() + CONFLICT_EVERY_S
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._conflict_job = loop.create_task(self._conflict_check())

    async def _conflict_check(self) -> None:
        from nexwar_agent.globalloc import GLOBAL_SIGMA_M, GlobalLocError, resolve_conflict
        anchor = self.parts.nav.anchor
        m = self.loaded_map
        poses = anchor.conflict_poses()
        if poses is None or m is None:
            return
        gen = anchor.pose_gen
        try:
            ref = self.globalloc.scan_ref()
            pts = self.globalloc.scan()
            fit_loc, fit_given = await self.globalloc.fits(pts, list(poses))
        except GlobalLocError as exc:
            log.info("对不上的两处核不了:%s", exc)
            return
        if self.loaded_map != m or anchor.conflict_poses() is None or anchor.pose_gen != gen:
            return                                       # 外审 R4:这期间位置换过,结论作废
        if not await self._still_since(ref):
            log.info("对不上的两处核完时机器人动过了:这次的结论作废,过一会儿再核")
            return
        trust = resolve_conflict(fit_loc, fit_given)
        (lx, ly, _), (gx, gy, gyaw) = poses
        log.warning("对不上的两处点云套图:定位器 (%.1f, %.1f) %.2f,"
                    "人给的那处 (%.1f, %.1f) %.2f → %s",
                    lx, ly, fit_loc, gx, gy, fit_given, trust or "说不准,等人")
        data = {"map_id": m[0], "map_version": m[1], "trust": trust or "none",
                "fit_localizer": round(fit_loc, 3), "fit_given": round(fit_given, 3),
                "localizer": [round(lx, 2), round(ly, 2)], "given": [round(gx, 2), round(gy, 2)]}
        if trust == "localizer":
            anchor.accept_localizer(f"点云套图:定位器那处贴合度 {fit_loc:.2f}、"
                                    f"人给的那处 {fit_given:.2f}")
            self.events.emit("loc_conflict_resolved", data)
        elif trust == "anchor":
            self.events.emit("loc_conflict_resolved", data)
            why = await anchor.relocalize(m, (gx, gy, gyaw), GLOBAL_SIGMA_M, human=False,
                                          evidence="search")
            if why:
                log.warning("按人给的那处请定位器重定位没成:%s", why)

    async def _scan_check(self, since: float) -> None:
        """定位器稳下来以后核一遍(W41):等一份「之后收到、狗没动」的点云(最多
        :data:`SCAN_CHECK_WAIT_S` 秒),按定位器给的位置算贴合度;对得上就算了;锁错了 —— 能认出
        对的那处就请定位器按那处重定位(连着最多 :data:`SCAN_RELOC_MAX` 次,定位器又锁回错处就
        不再请),认不出就标定位不可信、等人。"""
        from nexwar_agent import globalloc as G
        from nexwar_agent.globalloc import GLOBAL_SIGMA_M, GlobalLocError
        anchor = self.parts.nav.anchor
        m = self.loaded_map
        deadline = self._mono() + SCAN_CHECK_WAIT_S
        pts = ref = None
        while self._mono() < deadline:
            await asyncio.sleep(0.5)
            if self.loaded_map != m:
                return
            pts = self.globalloc.view.wall_scan(since=since + 1.0)
            if pts is not None:
                ref = self.globalloc.scan_ref()           # 同一拍取:攒这份点云时狗在哪
                break
        if pts is None or m is None:
            log.info("点云套图核对:%s 秒内没等到机器人停着的点云,这次不核", SCAN_CHECK_WAIT_S)
            return
        o = await self.hal.odometry()
        est = anchor.estimate((o.x, o.y, o.yaw)) if o.valid else None
        if est is None or (est.map_id, est.map_version) != m:
            return
        pose = (est.x, est.y, est.yaw)
        gen = getattr(anchor, "pose_gen", None)
        try:
            v = await self.globalloc.check(pts, pose)
        except GlobalLocError as exc:
            log.info("点云套图核对不了:%s", exc)
            return
        if self.loaded_map != m:
            return
        if getattr(anchor, "pose_gen", None) != gen:
            log.info("点云套图核对算完时位置已经换过(人设过位置或又重定位了):这次的结论作废")
            return
        if not await self._still_since(ref):
            log.info("点云套图核对算完时机器人动过了:这次的结论作废")
            return
        soft, self._soft_check = getattr(self, "_soft_check", False), False
        if soft and v.fit < G.REFINE_FIT:
            # 真机 11-24:自动找到的位置是先认、交定位器精配的;精配完再套图还不到门槛 —— 不认,等人
            # (门槛 11-25 放到 REFINE_FIT 0.4;图上别处明显更像的照旧由下面 judge 的结论拦)
            reason = (f"自动找到的位置交定位器精配后,点云套图贴合度 {v.fit:.2f}"
                      f"(要 {G.REFINE_FIT:g} 以上),位置不可信:请人给位置")
            log.warning("%s", reason)
            anchor.scan_disagree = reason[:200]
            self.events.emit("loc_wrong_solution", {
                "map_id": m[0], "map_version": m[1], "fit": round(v.fit, 3),
                "x": round(pose[0], 2), "y": round(pose[1], 2), "reason": reason[:200],
                "stuck": True})
            return
        if v.ok:
            log.info("点云套图核对:定位器给的 (%.2f, %.2f) 贴合度 %.2f,对得上", pose[0], pose[1],
                     v.fit)
            self._scan_relocs = 0
            return
        log.warning("%s", v.reason)
        data: dict[str, Any] = {"map_id": m[0], "map_version": m[1], "fit": round(v.fit, 3),
                                "x": round(pose[0], 2), "y": round(pose[1], 2),
                                "reason": v.reason[:200]}
        if v.reloc is not None and self._scan_relocs < SCAN_RELOC_MAX:
            self._scan_relocs += 1
            self.events.emit("loc_wrong_solution", data | {"reloc": v.reloc.to_wire()})
            why = await anchor.relocalize(m, (v.reloc.x, v.reloc.y, v.reloc.yaw), GLOBAL_SIGMA_M,
                                          human=False, evidence="search")
            if not why:
                return
            log.warning("按点云套图请定位器重定位没成:%s", why)
        anchor.scan_disagree = (v.reason if v.reloc is None else
                                f"{v.reason};定位器又锁回去了,请重新设位置")[:200]
        self.events.emit("loc_wrong_solution", data | {"stuck": True})

    async def _still_since(self, ref: Any) -> bool:
        """后台点云核对算完、要提交之前:攒点云以后狗没挪过 —— 导航这边的里程、此刻从狗上读到的里程
        都算(外审 2026-10-29 R4:两处核对、稳下来后的核对原来只看位置换没换过,狗走着也提交;
        跟自动找位置同一套判法,复查 N1、N4、N5)。"""
        if not self.globalloc.still_valid(ref):
            return False
        try:
            o = await self.hal.odometry()
        except Exception:                                # noqa: BLE001 - 读不到就当说不准
            return False
        return bool(o.valid) and self.globalloc.still_valid(ref, (o.x, o.y, o.yaw))

    async def _loc_health(self) -> Any:
        return self.parts.nav.anchor.health()

    def _home_busy(self) -> str:
        """标原点时在忙什么(W00c6f 内审应修 3);空串 = 可以标。遥控不算忙(「开过去再标」)。"""
        if self._running(self._release_job):
            return "在装或在切版本"
        if self._running(self._map_job) or self._switching:
            return "在换图"
        cur = self.processor.current
        if cur is not None and not cur.done and cur.kind in ("goto", "patrol"):
            return f"正在执行任务 {cur.task_id}"
        if any(t.kind in ("goto", "patrol") for t in self.processor.pending):
            return "有任务排着队"
        return ""

    async def _ops_command(self, kind: str, payload: dict[str, Any]) -> Any:
        """W55 远程运维命令。重启整机、换证书(随后重启代理)、重启服务**只在空闲时**,
        而且收下的那一刻起什么新任务都不接(``_restarting``),直到重启(外审 W55-1 第 8、16 条:
        只在提交时看一眼空闲的话,等重启那几秒里还能派出巡逻、开遥控、开建图)。没做成就放开。"""
        hold = kind in _OPS_HOLD
        if hold:
            why = self._busy_reason()
            if why:
                return f"busy: {why}"
            self._restarting = True
        try:
            got = await asyncio.to_thread(self.ops.handle, kind, payload)
        except BaseException:
            if hold:
                self._restarting = False
            raise
        if hold:
            failed = got if isinstance(got, str) else got[0]
            gone = kind in ("ops_reboot", "cert_install") or payload.get("unit") == "nexwar_agent"
            if failed.startswith("priv_pending"):
                # 执行器拿走了请求、结果未知(外审 W55-2 C3):还可能重启、换证书 —— 维护状态不放,
                # 按请求号接着查,确定没做成才放
                rid = failed.split()[1] if len(failed.split()) > 1 else ""
                self._ops_watch = asyncio.get_running_loop().create_task(
                    self._watch_priv(rid, release_on_ok=not gone))
            elif failed or not gone or (not isinstance(got, str) and isinstance(got[1], dict)
                                         and got[1].get("no_restart")):
                self._restarting = False              # W61:演示的模拟执行器不会真重启,做完就放开
        return got

    #: 结果未知的特权请求:多久查一次结果、查多久(测试改小)。
    OPS_WATCH_EVERY_S = 5.0
    OPS_WATCH_GIVE_UP_S = 1800.0

    async def _watch_priv(self, rid: str, *, release_on_ok: bool) -> None:
        """结果未知的特权请求:等执行器回结果。没做成 → 放开;做成了 → 重启、换证书的等它重启
        (不放),别的放开。半小时还没结果:执行器卡住了,维护状态照旧不放(宁可不接任务),记错误。"""
        priv = getattr(self.ops, "priv", None)
        loop = asyncio.get_running_loop()
        every_s = self.OPS_WATCH_EVERY_S
        end = loop.time() + self.OPS_WATCH_GIVE_UP_S
        while loop.time() < end:
            got = await asyncio.to_thread(priv.result, rid) if priv is not None and rid else None
            if got is not None:
                if not got.get("ok") or release_on_ok:
                    self._restarting = False
                    clear = getattr(self.ops, "clear_hold", None)
                    if clear is not None:
                        clear()
                log.warning("特权请求 %s 有结果了:%s", rid, "成功" if got.get("ok") else
                            got.get("error"))
                return
            await asyncio.sleep(every_s)
        log.error("特权请求 %s 半小时没有结果:维护状态不放(不接新任务);查 nexwar_ops 的日志", rid)

    def _busy_reason(self) -> str:
        """在忙什么(升级前检查的「空闲」那一项);空串 = 空闲。"""
        if self._running(self._release_job):
            s = self._release_step
            if s is not None:
                return (f"正在装 {s['name']}({RELEASE_STAGE_TEXT.get(s['stage'], s['stage'])},"
                        f"{s['pct']}%)")
            return "在切版本"
        if self._running(self._map_job):
            return "在换图"
        if not self._tasks_idle():
            cur = self.processor.current
            what = cur.task_id if cur is not None and not cur.done else "排着队的任务"
            return f"正在执行任务 {what}"
        if self._running(self._build_job):
            return "在重建地图"
        if self._running(self._rec_job) or (self.mapper is not None and self.mapper.recording):
            return "在录包"
        return ""

    async def _release_precheck(self, name: str, mission_schema: int | None):
        """升级前检查(W00c6d):取好事实,交给纯函数算清单 → ``(清单, 槽里那一版要的任务包 schema)``。

        核槽要读整棵槽(放线程里)、来源各等一会儿 —— 这一切都握着命令锁(监护心跳、续租、中止都在
        后面排)。
        **狗在忙就不核、不问**:切版本反正会因为忙被拒(内审应修 2)。"""
        from nexwar_agent.release_precheck import PrecheckInputs, SourceCheck, precheck
        rel = self.releases
        busy_before = self._busy_reason()
        try:
            battery: float | None = (await self.hal.battery()).percent
        except Exception:  # noqa: BLE001 - 读不到电量(适配器还没收到第一帧):清单里写读不到
            battery = None
        installed = rel.ready(name)
        needs = rel.requires_mission_schema(name) if installed else None
        package_error = ""
        sources: list[SourceCheck] = []
        if installed and not busy_before:
            package_error = await asyncio.to_thread(rel.check_package, name)
        if not busy_before:
            for label, src in self.precheck_sources:
                try:
                    got = await asyncio.wait_for(src(), PRECHECK_SOURCE_TIMEOUT_S)
                    sources.append(SourceCheck(label, bool(got.ok), str(got.detail)))
                except asyncio.TimeoutError:
                    sources.append(SourceCheck(label, False,
                                               f"超过 {PRECHECK_SOURCE_TIMEOUT_S:g} s 未返回"))
                except Exception as exc:  # noqa: BLE001 - 来源自己炸了:这一项按不健康
                    log.warning("升级前检查的来源 %s 炸了: %s", label, exc)
                    sources.append(SourceCheck(label, False,
                                               f"无法检查: {type(exc).__name__}: {exc}"))
        # 空闲放在最后取:上面有 await,取完空闲到调用方收下之间不再让出(不会夹进任务)。
        items = precheck(PrecheckInputs(
            name=name, current=rel.current(), installed=installed, package_error=package_error,
            can_switch=rel.can_switch_to(name), disk_ok=rel.disk_ok(0), battery_pct=battery,
            busy=self._busy_reason(), sources=tuple(sources), mission_schema=mission_schema,
            requires_mission_schema=needs, skipped=bool(busy_before)))
        return items, needs

    async def _release_install(self, ref, task_id: str) -> None:
        base = {"task_id": task_id, "name": ref.name}
        loop = asyncio.get_running_loop()
        self._release_step = {"name": ref.name, "stage": "download", "pct": 0}
        self._release_step_sent = ("", -1, 0.0)

        def progress(stage: str, frac: float) -> None:      # 在装的线程里调
            loop.call_soon_threadsafe(self._release_progress, base, stage, frac)
        try:
            import inspect
            if "progress" in inspect.signature(self.releases.install).parameters:
                await asyncio.to_thread(self.releases.install, ref, progress=progress)
            else:
                await asyncio.to_thread(self.releases.install, ref)
            self.events.emit("release_installed", base)
        except Exception as exc:  # noqa: BLE001 - 装不上:原因发给站点
            log.warning("装版本没成(%s):%s", ref.name, exc)
            self.events.emit("release_install_failed",
                             base | {"reason": f"{type(exc).__name__}: {exc}"[:200]})
        finally:
            self._release_step = None

    def _release_progress(self, base: dict[str, Any], stage: str, frac: float) -> None:
        """装到哪一步了(真机 11-25「下载给机器人的时候需要有进度条」)。换了一步马上报;同一步里
        至少隔 :data:`RELEASE_PROGRESS_EVERY_S` 秒、涨了 2% 以上才报(下载每兆一次回调,别刷屏)。"""
        from nexwar_agent.release_ops import install_pct
        if self._release_step is None:
            return                                  # 已经装完 / 失败了:线程里晚到的那一下
        pct = install_pct(stage, frac)
        self._release_step = {"name": base["name"], "stage": stage, "pct": pct}
        last_stage, last_pct, last_t = self._release_step_sent
        now = time.monotonic()
        if stage == last_stage and (pct - last_pct < 2 or now - last_t < RELEASE_PROGRESS_EVERY_S):
            return
        self._release_step_sent = (stage, pct, now)
        self.events.emit("release_progress", base | {"stage": stage, "pct": pct})

    async def _release_switch(self, what: str, name: str, task_id: str) -> None:
        base = {"task_id": task_id, "name": name}
        try:
            if what == "activate":
                await asyncio.to_thread(self.releases.activate, name)
                self.events.emit("release_activating", base)
            else:
                back = await asyncio.to_thread(self.releases.rollback)
                self.events.emit("release_rolling_back", base | {"name": back})
        except Exception as exc:  # noqa: BLE001 - 切不过去:原因发给站点,照旧跑这一版
            self._restarting = False
            log.warning("%s 没成:%s", what, exc)
            self.events.emit(f"release_{what}_failed",
                             base | {"reason": f"{type(exc).__name__}: {exc}"[:200]})

    async def _activate(self, ref, home, task_id: str) -> None:
        """下载(不挡任务)→ 等空闲(最多 ``SWITCH_WAIT_S``)→ 载入、切坐标系(这一小段不接自动任务)
        → 记成正在用的。提交失败就把原来那张载回去;发不出能力不算换图失败。"""
        from nexwar_agent.maps import MapInstallError
        base = {"task_id": task_id, "map_id": ref.map_id, "version": ref.version}
        # 原来那张校验不过(W09g):提交失败时不把它载回去
        old = None if self.map_problem else self.maps.active()
        old_prev = self.maps.previous() if old is not None else None
        old_home = self.maps.home_of(old) if old is not None else None
        try:
            if self._locsrv is not None:
                # 配了定位器:这一版要带定位先验(站点上 slam_toolbox 时期的老版本没有;激活了定位器
                # 拒先验,狗之后一直定不了位 —— 内审应修 3)。下载之前就拒。
                why = prior_missing(f.name for f in ref.files)
                if why:
                    raise MapInstallError(f"{why},配了定位器的机器人不可用:换一版机器人上建的图")
            dst = await asyncio.to_thread(self.maps.install, ref)
            waited = 0.0
            while not self._tasks_idle():
                if waited >= SWITCH_WAIT_S:
                    self.maps.discard(ref)
                    raise MapInstallError(f"等了 {SWITCH_WAIT_S:g} s 机器人一直有任务:未换")
                await asyncio.sleep(1.0)
                waited += 1.0
            self._switching = True
            try:
                try:
                    await self._hal_load(ref.map_id, ref.version, dst)
                except Exception as exc:
                    self.maps.discard(ref)
                    raise MapInstallError(f"适配器载不进去: {type(exc).__name__}: {exc}") from exc
                try:
                    # 原点先记(站点是权威:带了就按它,没带就删掉标过的、按图里的 home.json)。
                    self.homes.put(ref.map_id, ref.version, home, now_ms=self._now())
                    self.maps.commit(ref, home=home)
                except Exception as exc:
                    # 适配器已经是新图了,狗报的还是老版本:把原来那张载回去,不留这种两边不一致。
                    if old is not None:
                        try:
                            await self._hal_load(old.map_id, old.version, self.maps.dir_of(old))
                        except Exception:
                            log.exception("提交失败后载回原来的图也失败了")
                    raise MapInstallError(f"记不下正在用的图: {exc}") from exc
                self._switch_map(ref)
                # R5:配了定位器的,等它确认收下新图的先验才算换成 —— 它不收(或一直不回),退回原来那张
                # (本地库里留着,不用重新下载),事件报失败。没有定位器的,载入成功就算。
                why = await self._prior_ack(ref)
                rolled = False
                if why and old is not None:
                    rolled = await self._revert_map(old, old_prev, old_home)
                if why:
                    tail = ("(已退回原来的 " + f"{old.map_id}:{old.version})" if rolled
                            else "(退回原来的也失败,机器人上现在的图见能力)") if old is not None \
                        else "(原来没有别的图可退)"
                    raise MapInstallError(why + tail)
            finally:
                self._switching = False
            self.events.emit("map_activated", base | {"confirmed": self._confirm_kind()})
            log.info("换图了:%s:%s", ref.map_id, ref.version)
        except MapInstallError as exc:
            log.warning("换图没成(%s:%s):%s", ref.map_id, ref.version, exc)
            self.events.emit("map_activate_failed", base | {"reason": str(exc)[:200]})
            try:
                await self._publish_caps()           # 退回之后狗报的图变回来了
            except Exception:
                log.exception("换图失败之后发能力没成")
            return
        except Exception as exc:
            log.exception("换图炸了")
            self.events.emit("map_activate_failed",
                             base | {"reason": f"{type(exc).__name__}: {exc}"[:200]})
            return
        try:
            await self._publish_caps()
        except Exception:
            log.exception("换图之后发能力没成(下次重连会再发)")

    def _confirm_kind(self) -> str:
        anchor = self.parts.nav.anchor if self.parts is not None else None
        return "localizer" if callable(getattr(anchor, "prior_status", None)) else "load"

    async def _prior_ack(self, ref) -> str:
        """等定位器对 ``ref`` 的先验表态(R5)。回空串 = 确认了(或这只狗没有定位器);否则回原因。"""
        anchor = self.parts.nav.anchor if self.parts is not None else None
        status = getattr(anchor, "prior_status", None)
        if not callable(status):
            return ""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PRIOR_ACK_WAIT_S
        key = (ref.map_id, ref.version)
        down_since: float | None = None
        while True:
            state, why = status(key)
            if state == "ok":
                return ""
            if state == "rejected":
                return f"定位器不收此地图的先验:{why}"[:200]
            if why == "定位器未连接":
                down_since = loop.time() if down_since is None else down_since
                if loop.time() - down_since >= LOC_DOWN_WAIT_S:
                    return (f"定位器没在运行({LOC_DOWN_WAIT_S:g} s 连不上):在机器人上 "
                            "sudo systemctl start nexwar_localizer 后再发布这张图")
            else:
                down_since = None
            if loop.time() >= deadline:
                tail = f"({why})" if why else ""
                return f"定位器 {PRIOR_ACK_WAIT_S:g} s 未确认此地图的先验{tail}"[:200]
            await asyncio.sleep(PRIOR_ACK_POLL_S)

    async def _revert_map(self, old, old_prev, old_home) -> bool:
        """新图定位器不认:换回原来那张(R5)。原来那张还在本地库里(``commit`` 留着上一张),不用下载;
        载入、记成正在用的、切坐标系,跟换图同一套。成了回 True。"""
        try:
            d = self.maps.dir_of(old)
            await self._hal_load(old.map_id, old.version, d)
            self.maps.commit(old, home=old_home, previous=old_prev)
            self._switch_map(old)
            return True
        except Exception:
            log.exception("换图没成之后退回原来的 %s:%s 也失败了", old.map_id, old.version)
            return False

    async def _hal_load(self, map_id: str, version: str, d: Path) -> None:
        """适配器载入一张图。配了定位器的狗不经 HAL(W09c 决定 6、W08 决定 5):换图归代理的导航后端,
        先验经本机桥交给定位器(:meth:`_switch_map`)。"""
        if self._locsrv is None:
            await self.hal.load_map(map_id, version, d)

    async def _finish_live(self, task_id: str) -> None:
        """边走边建的这一版收尾(W09c2):打包在线建好的,不成退回从录包建;发 ``map_built``(带是哪种
        建法、退回的原因)或 ``map_build_failed``。"""
        bag, map_id, version = self.mapper.pending
        # 带开录那条命令的号(站点按它认是哪一次,外审阻断 3);没有(老的恢复标记)才用停录的
        task = getattr(self.mapper, "pending_task", "") or task_id
        base = {"task_id": task, "bag": bag, "map_id": map_id, "version": version}
        try:
            _, mode = await self.mapper.finish()
            if mode == "site":
                # W75:关键帧清单写好了,发件箱传完站点就出图(站点出完自己登记、通知)
                self.events.emit("map_handoff", base)
                return
            rays = getattr(self.mapper, "last_rays", "")
            extra = {"mode": mode, **({"grid_rays": rays} if rays else {})}
            if self.mapper.last_fallback:
                extra["fallback"] = self.mapper.last_fallback
            self.events.emit("map_built", base | extra)
        except Exception as exc:  # noqa: BLE001 - 建不成:原因发给站点
            log.warning("边走边建的 %s:%s 没建成:%s", map_id, version, exc)
            self.events.emit("map_build_failed",
                             base | {"reason": f"{type(exc).__name__}: {exc}"[:200]})

    async def _build(self, bag: str, map_id: str, version: str, task_id: str) -> None:
        base = {"task_id": task_id, "bag": bag, "map_id": map_id, "version": version}
        try:
            await self.mapper.build(bag, map_id, version)
            rays = getattr(self.mapper, "last_rays", "")
            if rays.startswith("synthetic"):
                log.warning("建图的栅格用的是模拟射线(跟着机器人走的人清不掉):%s", rays)
            self.events.emit("map_built", base | ({"grid_rays": rays} if rays else {}))
        except Exception as exc:  # noqa: BLE001 - 重建失败:原因发给站点
            log.warning("重建没成(%s → %s:%s):%s", bag, map_id, version, exc)
            self.events.emit("map_build_failed",
                             base | {"reason": f"{type(exc).__name__}: {exc}"[:200]})

    def _switch_map(self, ref) -> None:
        self.map_problem = ""
        sh = getattr(self, "shadow3d", None)
        if sh is not None:
            # 第 3 轮:换图 / 撤回原图都是身份变更 —— 代次 +1,在算的影子查询撤销(A→B→A 也不认旧的)
            sh.on_identity_change(f"map_switch:{ref.map_id}:{ref.version}")
            self._sh_drop("换图 / 撤回原图")
            self._sh_ident.clear()
        self._rtk_check.on_map(self._load_geo(ref))
        self.loaded_map = (ref.map_id, ref.version)
        self.processor.loaded_map = self.loaded_map
        self.processor.supported = self._supported()
        if self.parts is not None:
            home = self.homes.get(ref.map_id, ref.version)
            if home is None and self.maps is not None:
                home = self.maps.home_of(ref)
            self.parts.switch_map(ref.map_id, None if home is None else Pose.from_xy_yaw(*home),
                                  now_ms=self._now())
            # 换了图:锚定作废(W00c6e);定位器换先验(W09a,带上这张图在狗上的目录)。
            self.parts.nav.anchor.on_map(
                self.loaded_map, str(self.maps.dir_of(ref)) if self.maps is not None else "")
        if getattr(self, "globalloc", None) is not None:     # 构造时换第一张图,它还没建
            self.globalloc.set_map(self.loaded_map,
                                   self.maps.dir_of(ref) if self.maps is not None else None)
            self._scan_relocs = 0
        # 区域跟着几何版本走(W10):换图就换成这一版记着的那份,等放宽的作废
        self._zones = self.zonebook.get(ref.map_id, ref.version)
        self._zones_pending = None
        # 路网也跟着几何版本走(W48);换图代次:落盘等着的那次下发落完一看换过图就不装(外审 W48-I1)
        self._route_net_gen = getattr(self, "_route_net_gen", 0) + 1
        self._route_net = self.routebook.get(ref.map_id, ref.version)
        if self._planned:
            self.parts.nav.set_route_net(self._route_net)
        if self._planned:
            nav = self.parts.nav
            self._grid_gen = getattr(self, "_grid_gen", 0) + 1     # 之前那次换图还在读的,读完不装
            nav.load_grid(None)
            nav.plan_problem = "规划栅格载入中"
            d = self.maps.dir_of(ref) if self.maps is not None else None
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._grid_job = loop.create_task(self._load_grid(d, self._grid_gen))

    @property
    def _planned(self) -> bool:
        return self.parts is not None and hasattr(self.parts.nav, "load_grid")

    async def _load_grid(self, d: Path | None, gen: int | None = None) -> None:
        """换图后载规划栅格与区域(W10,在线程里读图);完了重发能力(``plan_ok`` 变了)。
        区域取读完图**那一刻**的(内审阻断 1:读图期间站点发来的新区域已经换上了,不许拿换图
        那一刻的旧值盖回去)。

        外审 W39-I1:线程里只读、算(``read_grid`` 不碰后端),回到事件循环里**代次还是自己**才装;
        后面又换过图(连续换图、R5 定位器不收退回原图)的,旧结果、旧错误都不动当前的规划器。"""
        nav = self.parts.nav
        mine = getattr(self, "_grid_gen", 0) if gen is None else gen

        def stale() -> bool:
            return getattr(self, "_grid_gen", 0) != mine
        try:
            got = await asyncio.to_thread(nav.read_grid, d)
            if stale():
                log.info("规划栅格读完时已经换过图了(%s):不装", d)
                return
            nav.install_grid(*got)
            await nav.set_zones(self._zones)
        except Exception as exc:
            if stale():
                log.warning("已经换过图的那次载规划栅格出错(%s):不管", exc)
                return
            log.exception("载规划栅格出错")
            nav.load_grid(None)
            nav.plan_problem = f"载规划栅格出错:{type(exc).__name__}: {exc}"[:200]
        if stale():
            return
        self.processor.supported = self._supported()
        if self.transport.connected:
            await self._publish_caps()

    def _nav_event(self, kind: str, data: dict) -> None:
        self.autovoice.on_nav_event(kind, data)
        m = self.loaded_map or ("", "")
        self.events.emit(kind, dict(data) | {"map_id": m[0], "map_version": m[1]})

    async def _zones_set(self, cmd: Command) -> str | tuple[str, dict[str, Any]]:
        """站点下发区域(W10):整份换。收紧的(或狗空闲)立刻换上;放宽的等狗空闲再换。
        同一修订重发 = 收下不动;旧修订拒(``stale``);几何版本不是正在用的拒(``map_mismatch``)。"""
        try:
            zs = ZoneSet.from_wire(cmd.payload.get("zones"))
        except ContractError as exc:
            return f"payload: {exc}"
        if self.loaded_map != (zs.map_id, zs.map_version):
            return "map_mismatch"
        cur = self._zones or ZoneSet(zs.map_id, zs.map_version, 0, ())
        newest = self._zones_pending or cur
        if zs.revision < newest.revision or (zs.revision == newest.revision and zs != newest):
            return "stale"
        if zs == newest:
            return "", {"revision": zs.revision, "deferred": self._zones_pending is not None}
        try:
            await asyncio.to_thread(self.zonebook.put, zs)
        except OSError as exc:
            return f"store_failed: {exc}"[:200]
        if tightens(cur, zs) or self._tasks_idle():
            await self._apply_zones(zs)
            return "", {"revision": zs.revision, "deferred": False}
        log.info("区域修订 %d 是放宽:等机器人空闲再换", zs.revision)
        self._zones_pending = zs
        if self.transport.connected:
            await self._publish_caps()                # 站点看得到「等着换」的那一版
        return "", {"revision": zs.revision, "deferred": True}

    async def _route_net_set(self, cmd: Command) -> str | tuple[str, dict[str, Any]]:
        """站点下发路网(W48):整份换,下一次规划起按新的走。同一份重发 = 收下不动;旧修订、同修订内容
        不同拒(``stale``);几何版本不是正在用的拒(``map_mismatch``)。先落盘再换上。"""
        from nexwar_contract.routenet import RouteNet
        try:
            net = RouteNet.from_wire(cmd.payload.get("route_net"))
        except ContractError as exc:
            return f"payload: {exc}"
        if self.loaded_map != (net.map_id, net.map_version):
            return "map_mismatch"
        cur = self._route_net
        if cur is not None and (net.revision < cur.revision
                                or (net.revision == cur.revision and net != cur)):
            return "stale"
        if cur is not None and net == cur:
            return "", {"revision": net.revision}
        gen = getattr(self, "_route_net_gen", 0)
        try:
            await asyncio.to_thread(self.routebook.put, net)
        except OSError as exc:
            return f"store_failed: {exc}"[:200]
        if getattr(self, "_route_net_gen", 0) != gen:
            # 外审 W48-I1:落盘期间换过图。盘上照样记着那一版的(换回去时按它装),当前这张图不装;
            # 换回原图的,换图时已经按盘上取过了
            if self.loaded_map != (net.map_id, net.map_version):
                return "map_mismatch"
            self._route_net = self.routebook.get(net.map_id, net.map_version)
            if self._planned:
                self.parts.nav.set_route_net(self._route_net)
            if self.transport.connected:
                await self._publish_caps()
            return "", {"revision": net.revision}
        self._route_net = net
        if self._planned:
            self.parts.nav.set_route_net(net)
        log.info("路网换成修订 %d(%d 个点、%d 条线)", net.revision, len(net.nodes), len(net.edges))
        if self.transport.connected:
            await self._publish_caps()
        return "", {"revision": net.revision}

    async def _apply_zones(self, zs: ZoneSet) -> None:
        self._zones = zs
        self._zones_pending = None
        if self._planned:
            await self.parts.nav.set_zones(zs)
        if self.transport.connected:
            await self._publish_caps()

    async def _publish_caps(self) -> None:
        caps = compose_capabilities(
            robot_id=self.registration.robot_id, hal_caps=self.hal.hal_capabilities(),
            adapter_id=self.adapter_id, loaded_map=self.loaded_map,
            extra_tasks=self._extra_tasks(),
            nav_path=getattr(self.parts.nav, "PATH_KIND", "straight") if self.parts else "straight",
            autonomy=self.autonomy)
        wire = caps.to_wire()
        # 外审 POC r4 #2 / r5:记的是这一包里实际装进去的急停状态 —— 发之前取成局部快照,
        # 发的时候又按了、或者别的命令又装了一遍能力,都不影响;下一拍发现不一样再发
        sent = (wire.get("tasks") or {}).get("estop_release")
        sent = dict(sent) if isinstance(sent, dict) else None
        await self.transport.publish(self.topics.capabilities, _dumps(wire),
                                     qos=1, retain=True)
        if sent is not None:
            self._estop_told = sent

    def _fov_caps(self) -> dict[str, Any] | None:
        """用户 11-21:雷达视野表学没学好(网页、App 看得见)。``ready`` 有表;``learning`` 走起来在学,
        带已收帧数 / 要多少帧;``none`` 没表也没在学(感知没起来)。不归这台管的 None。"""
        nav = self.parts.nav if self.parts else None
        if nav is None or not getattr(nav, "occ_need_fov", False):
            return None
        if getattr(nav, "fov_mask", None) is not None:
            return {"state": "ready"}
        lr = self.obs_view.fov_learner if self.obs_view is not None else None
        if lr is not None:
            from nexwar_agent import fovmask
            return {"state": "learning", "frames": int(lr.frames), "need": fovmask.AUTO_FRAMES}
        return {"state": "none"}

    def _video_live(self) -> bool:
        """遥控「没画面不许动」在狗这头的那一道:本机推流器至少一路在推。站点那头还有一道。"""
        v = self.video
        return v is not None and bool(v.running())

    @property
    def adapter_id(self) -> str:
        return getattr(self.hal, "adapter_id", type(self.hal).__name__)

    # ------------------------------------------------------------ 生命周期

    async def _connect_hal(self) -> None:
        """起来时连运控旁路。旁路还没在听就在进程里等(:data:`HAL_CONNECT_WAIT_S`),别的错照旧马上抛。"""
        deadline = time.monotonic() + HAL_CONNECT_WAIT_S
        while True:
            try:
                await self.hal.connect()
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not _hal_not_listening(exc) or time.monotonic() >= deadline:
                    raise
                log.warning("运控旁路还没在听(%s):%g 秒后再试(最多等 %g 秒)", exc,
                            HAL_CONNECT_RETRY_S, HAL_CONNECT_WAIT_S)
                await asyncio.sleep(HAL_CONNECT_RETRY_S)

    async def _first_connect(self) -> None:
        """首次连站点。连不上不马上退出(W70,2026-11-03 C40221:装完新版那一刻隧道断着,退出 → systemd
        5 s 后再起 → 开机守卫 8 s 内数满 2 次,把好好的新版退回上一版):在进程里每
        :data:`FIRST_CONNECT_RETRY_S` 秒再试,等够 :data:`FIRST_CONNECT_WAIT_S` 还连不上才照旧退出、
        让守卫数。"""
        deadline = time.monotonic() + FIRST_CONNECT_WAIT_S
        while True:
            try:
                await self.transport.connect()
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if time.monotonic() >= deadline:
                    if self.releases is not None:
                        try:
                            self.releases.note_connect_failure()   # 守卫:这次不算新版坏
                        except Exception:
                            log.exception("给守卫留「连不上站点」的条子没留成")
                    raise
                log.warning("连不上站点(%s):%g 秒后再试(首次连接最多等 %g 秒)", exc,
                            FIRST_CONNECT_RETRY_S, FIRST_CONNECT_WAIT_S)
                await asyncio.sleep(FIRST_CONNECT_RETRY_S)

    async def _first_hal(self) -> bool:
        """起来时连运控旁路。**连不上不致命**(用户 11-27「要改」):照常上线、发遥测,运控断开、
        控制权 false,不收会让狗动的任务;:meth:`_watch_link` 每 :data:`HAL_RETRY_S` 秒重连。
        **例外:新版试跑**(升级还没提交)照旧退出 —— 开机守卫要数够次数把起不来的新版退回上一版。
        回连上没有。"""
        try:
            await self._connect_hal()
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._upgrading():
                raise
            log.warning("连不上运控旁路(%s):照常上线,运控断开、不收会让机器人动的任务;"
                        "每 %g 秒重连", exc, HAL_RETRY_S)
            self._control_held = False
            self._await_control = True
            self._bridges_owed = True
            self._link_down_at = self._mono()
            return False

    def _upgrading(self) -> bool:
        """正在试跑没提交的新版吗;说不准按「是」(照旧退出,守卫照旧数)。"""
        if self.releases is None:
            return False
        try:
            return bool(getattr(self.releases, "upgrading", lambda: True)())
        except Exception:
            log.exception("读在途升级失败:按新版试跑算")
            return True

    async def _bridges_up(self) -> None:
        """运控连上以后:读头尾方向、两个桥记「连上了」。"""
        self._bridges_owed = False
        if self.parts is None:
            return
        # 头尾方向(W11a)先读一次:不然导航桥走第一拍之前进来的 goto 会被当成「不知道」拒掉
        try:
            self.parts.nav.head = getattr(await self.hal.health(), "head", "unknown")
        except Exception:
            log.exception("起来时读不到头尾方向")
        self._head_told = self._head_key()
        # 两个桥各自记着「连上了」(老 HTTP 面的绿灯读它);HAL.connect 是幂等的。
        await self.parts.device.connect()
        await self.parts.nav.connect()

    async def _first_control(self) -> None:
        """起来时拿运动控制权。**拿不到不致命**(11-27 C40221:手持遥控器拿着时 SDK 回
        「another master exists」,原来代理退出、systemd 拉起来又退,站点一直看着离线):照常上线、
        发遥测,状态里的「控制权」是 false,站点和代理都不派、不收会让狗动的任务;
        :meth:`_watch_link` 每 :data:`HAL_RETRY_S` 秒看一次控制权回来没有(用户 12-05:默认**不**自己
        反复去拿,等人工确认接管或厂家明确释放;:data:`AUTO_RETAKE` 才再拿)。
        不会去抢人手上的控制权。"""
        try:
            await self.hal.acquire_control()
        except Exception as exc:  # noqa: BLE001 - 哪种失败都一样:先上线,等控制权回来
            log.warning("起来时没拿到运动控制权(%s):照常上线,不收会让机器人动的任务;%s", exc,
                        f"每 {HAL_RETRY_S:g} 秒再拿" if AUTO_RETAKE
                        else "不自己反复拿:等人工确认接管(Orin 上旁路 hold)或厂家释放")
            self._control_held = False
            self._await_control = True
            self._reclaim_at = self._mono() + HAL_RETRY_S
            return
        self._control_held = True

    async def start(self) -> None:
        """起不来就回滚:``close()`` 把已经拿到的控制权放掉、链路关掉,再把异常抛给调用方。"""
        try:
            await self._start()
        except BaseException:
            await self.close()
            raise

    async def _resume_ops_hold(self) -> None:
        """上一个代理进程留下的未决特权请求(外审 W55-3 C3):先核对,还说不准就保持维护、接着查,
        **在开放任务之前**。"""
        resume = getattr(self.ops, "resume_hold", None)
        if resume is None:
            return
        try:
            got = await asyncio.to_thread(resume)
        except Exception:
            log.exception("核对未决的特权请求出错:先不接新任务")
            self._restarting = True
            return
        if got is None:
            return
        rid, release_on_ok = got
        log.warning("上次留下未决的特权请求 %s:先不接新任务,等它有结果", rid)
        self._restarting = True
        self._ops_watch = asyncio.get_running_loop().create_task(
            self._watch_priv(rid, release_on_ok=release_on_ok))

    async def _resume_paused(self) -> None:
        """上一个代理进程建图时暂停了合并雷达、定位器,没来得及恢复(工单 21):恢复。尽力而为。"""
        orch = getattr(self.mapper, "orch", None) if self.mapper is not None else None
        leftover = getattr(orch, "resume_leftover", None)
        if leftover is None:
            return
        try:
            await leftover()
        except Exception:
            log.exception("恢复建图时暂停的服务出错")

    async def _start(self) -> None:
        await self._resume_ops_hold()
        self._paused_task = asyncio.get_running_loop().create_task(self._resume_paused())
        # 录像(W18)不靠 HAL 也不靠站点:先起,连不上站点期间照录、攒着。起不来(目录建不了)不许
        # 连累代理:报一条、照常起(每拍还会重试起 ffmpeg)
        if self.recorder is not None:
            try:
                self.recorder.start()
            except Exception as exc:
                log.exception("录像起不来")
                self.events.emit("recording_failed",
                                 {"camera": "*", "reason": f"起不来:{exc}"[:300]})
        # HAL 的生死归代理(总设计 §2.2「谁连 SDK」):先连上、核对厂商控制权,再对站点亮相。
        self._closed = False
        self._hal_touched = True
        if await self._first_hal():
            await self._first_control()
            await self._bridges_up()
        self.transport.set_will(
            self.topics.status,
            _dumps(offline_status(boot_id=self.boot_id,
                                  control_epoch=self.processor.control_epoch).to_wire()),
            qos=1, retain=True)
        self.transport.on_connection(self._on_connection)
        self._started = True
        # **先登记 cmd 的 handler,再连接。** 持久会话在 CONNACK 后立刻补投离线命令;handler
        # 要等连上才登记的话,进程重启期间站点派的 abort 会在无人接收时被投掉、永久丢失。
        await self.transport.subscribe(self.topics.cmd, self._on_cmd, qos=1)
        # 遥控帧(W00c5c):专用主题、QoS 0 —— 断线期间的帧不补投(决策 7:不许重放)。
        await self.transport.subscribe(self.topics.teleop, self._on_teleop, qos=0)
        if self.rtk is not None:
            # 基站改正数据(W09e):QoS 0,过时的没用
            await self.transport.subscribe(self.topics.rtcm, self._on_rtcm, qos=0)
            self.rtk.start()
        # 先载正在用的图,再连站点:连上之后进来的命令要按真的地图版本核对。
        await self._load_active_map()
        if self._route_net is None and self.loaded_map is not None:
            self._route_net = self.routebook.get(*self.loaded_map)
            if self._planned:
                self.parts.nav.set_route_net(self._route_net)
        if self._zones is None and self.loaded_map is not None:
            self._zones = self.zonebook.get(*self.loaded_map)
            if self._planned and self._grid_job is None:
                await self.parts.nav.set_zones(self._zones)
        if self._locsrv is not None:
            # 定位器可以先连上来,不等站点;但要在校验完正在用的图之后(W09g 内审应修 1:原来先开桥,
            # 校验几百 MB 的那几秒里定位器连上来,拿到的是命令行那张图的先验)
            await self._locsrv.start()
        if self._obs_srv is not None:
            await self._obs_srv.start()          # 感知节点(W11)也可以先连上来
        if self._nav2_srv is not None:
            await self._nav2_srv.start()         # Nav2 转接节点(W47)
        if self._pers_srv is not None:
            await self._pers_srv.start()         # 人员检测节点(W24)
        await self._first_connect()             # 首次连接:after_connect 会走 _flush_reconnect
        await self._publish_caps()
        if self.releases is not None:
            # 起来、连上站点了:在途的那一次升级算成(W00c5d 第三部分)。起不来的那种,
            # 开机守卫数够次数已经退回上一版了。
            try:
                done = self.releases.commit_if_pending()
            except Exception:
                log.exception("提交升级失败")
                done = None
            if done:
                self.events.emit("release_committed", {"name": done})
                await self._publish_caps()
            try:
                note = self.releases.take_guard_note()
            except Exception:
                log.exception("读开机守卫的条子失败")
                note = None
            if note is not None:
                # 新版起不来,开机守卫退回了上一版(W00c5d 第三部分内部评审):告诉站点。
                self.events.emit("release_rolled_back", {k: note.get(k) for k in
                                                         ("from", "to", "attempts", "at_ms",
                                                          "no_fallback")})
        self._resume_live()
        await self._publish_status(force=True)

    def _resume_live(self) -> None:
        """上次没收完的边走边建(代理重启了,W09c2 内审应修 1):接着收尾;收不了的报「没建成」,站点
        放开那个版本号。"""
        if self.mapper is None:
            return
        for bag, map_id, version, task in getattr(self.mapper, "lost", []):
            self.events.emit("map_build_failed", {"task_id": task, "bag": bag, "map_id": map_id,
                                                  "version": version,
                                                  "reason": "代理重启了,本次任务未接收完"})
        if getattr(self.mapper, "pending", None) is not None:
            self._build_job = asyncio.get_running_loop().create_task(self._finish_live(""))

    async def close(self) -> None:
        """收尾,顺序:引擎(停当前这趟)→ HAL 停 → 放控制权(能放的才放)→ 关桥与 HAL 链路
        → 关 transport。
        每一步单独兜异常:哪一步炸了只记日志,后面的照做 —— 控制权不能因为引擎关不干净就
        留在一个要退出的进程手里。可重入:没 start 过、start 到一半、调两次都安全。"""
        if self._closed:
            return
        self._closed = True
        if self._blackbox is not None:
            try:
                self._blackbox.box.close()      # 最多等 1 s,写线程是守护线程
            except Exception:                    # 收尾每一步单独兜
                log.exception("关黑匣子出错")
        if self._cmdtrace is not None:
            try:
                self._cmdtrace.close()
            except Exception:                    # 收尾每一步单独兜
                log.exception("关指令追踪出错")
        if self._devices_task is not None and not self._devices_task.done():
            self._devices_task.cancel()
        if self._scan_job is not None and not self._scan_job.done():
            self._scan_job.cancel()
        if self._find_job is not None and not self._find_job.done():
            self._find_job.cancel()
        if self._verify_job is not None and not self._verify_job.done():
            self._verify_job.cancel()
        if getattr(self, "shadow3d", None) is not None:
            try:
                await self.shadow3d.close()
            except Exception:
                log.exception("关影子出错")

        async def _step(what: str, fn) -> None:
            try:
                await fn()
            except Exception:
                log.exception("收尾:%s 失败,后面的照做", what)

        if self.parts is not None:
            await _step("关引擎", self.parts.engine.aclose)
        if self._planned:
            async def _planner_off() -> None:
                if self._grid_job is not None:
                    self._grid_job.cancel()
                self.parts.nav.close_planner()
            await _step("关规划子进程", _planner_off)
        if self.rtk is not None:
            async def _rtk_off() -> None:
                await asyncio.to_thread(self.rtk.close)
            await _step("停 RTK", _rtk_off)
        if self._locsrv is not None:
            await _step("关本机定位桥", self._locsrv.close)
        if self._obs_srv is not None:
            await _step("关本机障碍桥", self._obs_srv.close)
        if self._nav2_srv is not None:
            await _step("关 Nav2 转接", self._nav2_srv.close)
        if self._pers_srv is not None:
            await _step("关本机人员桥", self._pers_srv.close)
        if self.video is not None:
            async def _video_off() -> None:
                self.video.close()
            await _step("停推流", _video_off)
        if self.recorder is not None:
            async def _rec_off() -> None:
                self.recorder.close()
            await _step("停录像", _rec_off)
        if self._lens_task is not None and not self._lens_task.done():
            self._lens_task.cancel()
        if self._cover_task is not None and not self._cover_task.done():
            self._cover_task.cancel()
        if self._link_job is not None and not self._link_job.done():
            self._link_job.cancel()
        if self.board is not None:
            async def _board_off() -> None:
                self.board.close()
            await _step("停板子温度", _board_off)
        if self.mapper is not None and hasattr(self.mapper, "shutdown"):
            # 正在录就好好停下:录包写完索引、在线建图 SIGINT 存盘(W09c2),重启后接着打包
            await _step("停录包", self.mapper.shutdown)
        if self._hal_touched:
            await _step("HAL 停", self.hal.stop)
            if self.hal.hal_capabilities().control_releasable:
                await _step("放控制权", self.hal.release_control)
            else:
                # W00d:真狗的 SDK 控制权放了就得重启整机,常驻旁路进程一直握着。
                log.info("这台机器的控制权不可释放,收尾不放")
            if self.parts is not None:
                await _step("关导航桥", self.parts.nav.close)
                await _step("关设备桥(连带 HAL 链路)", self.parts.device.close)
            await _step("关 HAL 链路", self.hal.close)      # 幂等;设备桥那步炸了也要关到
            self._hal_touched = False
            log.info("HAL 已收尾:停、放控制权、关链路")
        if self._started and self.transport.connected:
            # LWT 只在异常断线时由 broker 代发;正常退出自己发一条,站点立刻知道。
            async def _offline() -> None:
                await self.transport.publish(self.topics.status, _dumps(offline_status(
                    boot_id=self.boot_id, control_epoch=self.processor.control_epoch
                ).to_wire()), qos=1, retain=True)
            await _step("发 offline status", _offline)
        await _step("关 transport", self.transport.close)
        self._started = False

        async def _latch_close() -> None:
            # D51:正常退出的最后一笔(HAL 已停):clean_stop + 内存里的锁存。
            # 写不进去 → 下次按异常退出锁着
            self.fault_latch.close()
        await _step("故障锁存正常退出记录", _latch_close)

    def _on_connection(self, up: bool) -> None:
        self.online = up
        if up:
            self._reconnect_pending = True
        else:
            self._went_offline = True
            log.warning("与站点断线;当前任务按断线策略表处理")

    async def _flush_reconnect(self) -> None:
        """重连后的第一批:reconcile → 未确认事件 → status。首次连接也走一遍(reconcile 里
        任务为空、区间 0..0,站点由此知道这是干净起步)。"""
        self.online = True
        self._reconnect_pending = False
        # 断线与重连发生在同一拍之间(真机上网络抖动是常态):既然已经连上,断线策略就不
        # 该再执行 —— 不然已在线的任务被停住且没人再解。
        self._went_offline = False
        lo, hi = self.events.unacked_range()
        rc = Reconcile(boot_id=self.boot_id, control_epoch=self.processor.control_epoch,
                       task=self.processor.task_summary(), unacked_from_seq=lo, unacked_to_seq=hi)
        await self.transport.publish(self.topics.reconcile, _dumps(rc.to_wire()), qos=1)
        await self._flush_events()
        if self._started and self._payload_estop_ok():
            # 外审 POC r3 #4:断网时按过上装急停,重连马上补报能力(站点恢复要带这一次的代次)
            await self._publish_caps()
        if self._started:
            if self.processor.current is not None:
                await self.processor.current.on_online()
            await self._publish_status(force=True)

    # ------------------------------------------------------------ 命令

    async def _on_rtcm(self, m: Message) -> None:
        """站点转来的基站改正数据:交给 RTK 来源(自己的写进模组;厂家的不用)。"""
        try:
            self.rtk.feed(bytes(m.payload))
        except Exception:                             # 一批写不进去就丢了(过时的改正没用)
            log.warning("改正数据交给 RTK 没成", exc_info=True)

    def _load_geo(self, ref: Any) -> Any:
        """这张图的地理配准(``geo.json``,可选);没有、坏了是 None(坏了记一笔)。"""
        if self.maps is None:
            return None
        from nexwar_contract.geo import GEO_FILE, GeoRef
        p = Path(self.maps.dir_of(ref)) / GEO_FILE
        try:
            return GeoRef.from_wire(json.loads(p.read_text("utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("这张图的 geo.json 读不了,不拿 RTK 核对定位器:%s", exc)
            return None

    async def _check_rtk(self) -> None:
        """RTK 核对定位器(W09e 决定 8):只核配了定位器的狗;不对就标不可信、请它在 RTK 的位置附近
        重定位。"""
        if self.rtk is None or self.parts is None or self.loaded_map is None:
            return
        anchor = self.parts.nav.anchor
        if not hasattr(anchor, "rtk_disagree"):
            return
        try:
            v = await self._rtk_verdict(anchor)
        except Exception:                             # 核对出错不许挡住这一拍后面的处理与发状态
            log.exception("RTK 核对出错,这一拍跳过")
            return
        for ev in v[:-1]:                             # 最后一个是这一拍的结论,前面的是事件
            self.events.emit(ev.event, (ev.data or {}) | {"map_id": self.loaded_map[0],
                                                           "map_version": self.loaded_map[1]})
        v = v[-1] if v else None
        if v is None:
            return
        if v.reason != anchor.rtk_disagree:
            log.warning("RTK 核对:%s", v.reason or "对回来了")
        anchor.rtk_disagree = v.reason
        if v.reloc is not None and not self._running(self._rtk_reloc):
            from nexwar_agent.rtk_check import RELOC_SIGMA_M
            m, pose = self.loaded_map, v.reloc

            async def _reloc() -> None:
                why = await anchor.relocalize(m, pose, RELOC_SIGMA_M, human=False,
                                              evidence="rtk")
                if why:
                    log.warning("按 RTK 请定位器重定位没成:%s", why)
            self._rtk_reloc = asyncio.get_running_loop().create_task(_reloc())

    async def _rtk_verdict(self, anchor: Any) -> list[Any]:
        """这一拍的结论(最后一个)与要发的事件(带 ``event`` 的那些)。解太旧(跟此刻的位姿比会差出
        v·Δt)、定位器正在重定位 / 等稳定时不比(W09e 内审小)。"""
        from nexwar_agent.rtk_check import Verdict
        out: list[Any] = []
        base = getattr(self.rtk, "base_ecef", lambda: None)()
        moved = self._rtk_check.on_base(base)
        if moved is not None:
            out.append(moved)
        fix = self.rtk.latest()
        if fix is not None and self._now() - int(fix.get("stamp_ms", 0)) > RTK_FIX_MAX_AGE_MS:
            fix = None
        est = None
        if not getattr(anchor, "busy", False):
            o = await self.hal.odometry()
            e = anchor.estimate((o.x, o.y, o.yaw)) if o.valid else None
            est = None if e is None else (e.x, e.y, e.yaw)
        v = self._rtk_check.step(fix, est, self._mono())
        if v.event:
            out.append(v)
        out.append(Verdict(v.reason, v.reloc, v.gap_m))
        return out

    def _log_rtk(self) -> None:
        """录包时把 RTK 解按收到的时刻记进包目录 ``rtk.jsonl``(W09e 决定 5:建图脚本拿来配经纬度)。
        只记浮点、固定解;同一条不重记。"""
        if self.rtk is None or self.mapper is None or not self.mapper.recording:
            return
        fix = self.rtk.latest()
        if fix is None or fix.get("stale") or fix.get("fix") not in ("fixed", "float") \
                or fix.get("stamp_ms") == self._rtk_logged:
            return
        self._rtk_logged = fix.get("stamp_ms")
        bag = Path(self.mapper.bags_root) / str(self.mapper.last_bag)
        rec = {"t": fix["stamp_ms"] / 1000.0} | {k: fix.get(k) for k in (
            "fix", "lat", "lon", "alt", "std_h_m", "sats")}
        base = getattr(self.rtk, "base_ecef", lambda: None)()
        if base is not None:
            rec["base_ecef"] = [round(v, 4) for v in base]   # 建图时的基站坐标(内审应修 3)
        try:
            with open(bag / "rtk.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
        except OSError as exc:
            log.warning("记 RTK 解没成:%s", exc)

    async def _on_teleop(self, m: Message) -> None:
        """一帧遥控。不合契约的丢掉、计数;合契约的交给当前那一趟遥控去判(代次、序号、在途)。"""
        try:
            frame = TeleopFrame.from_wire(json.loads(m.payload))
        except (ValueError, UnicodeDecodeError, ContractError):
            self.teleop_malformed += 1
            return
        self.processor.on_teleop_frame(frame, rx_ms=self._mono_ms())

    def _mono_ms(self) -> int:
        return int(self._mono() * 1000)

    async def _on_cmd(self, m: Message) -> None:
        try:
            wire = json.loads(m.payload)
        except (ValueError, UnicodeDecodeError) as exc:
            log.warning("cmd 报文不是 JSON,丢弃: %s", exc)
            return
        if isinstance(wire, dict) and wire.get("kind") == "halt":
            await self._halt_now(wire, m.topic)
        cid = wire.get("command_id") if isinstance(wire, dict) else None
        read = isinstance(wire, dict) and wire.get("kind") in READ_KINDS
        async with self._cmd_lock:
            try:
                if self._reconnect_pending and self.transport.connected:
                    # 真 broker 下离线补投的 cmd 可能比我们的重连收尾先到:reconcile 必须是第一条。
                    await self._flush_reconnect()
                ack = await self.processor.handle(wire, m.topic)
            finally:
                # 这条叫停排队那一路处理完了(收下、过期、重复都算):撤掉抢先那一路立的栅栏。
                if isinstance(cid, str):
                    self.processor.unfence(cid)
            if not read:
                await self.transport.publish(self.topics.ack, _ack_bytes(ack), qos=1)
                await self._publish_status()
        if read:
            # 只读查询(日志尾巴、录包轨迹)的回执可能上百 KB,发送要等 broker 收完整包 ——
            # 弱网上好几秒。
            # 放在锁外发(W00c6g 内审应修 1):不然这几秒里遥控续租、监护心跳都排在锁后面,租约会过期。
            # 它不改狗的状态,跟别的回执换个先后无害。
            await self.transport.publish(self.topics.ack, _ack_bytes(ack), qos=1)

    async def _halt_now(self, wire: dict, topic: str) -> None:
        """halt 不排队(W00c5c 内部评审):前面的命令在等回执的 PUBACK(上行拥堵时好几秒),halt 不能
        跟着等。主题是自己的 ``cmd``、报文成形 → 先让 HAL 停;中止任务、回执照旧排队去做。
        **不判过期**(W09d 外审):排队那一路已经不判叫停过期(``NEVER_EXPIRE``);这里还按狗的墙钟判
        的话,狗的钟快过有效期时站点刚发的叫停不抢先、只能排队。重投的旧叫停最多让狗停一下(下面只停车、
        不中止、不立栅栏),方向是安全的。"""
        if topic != self.topics.cmd:
            return
        try:
            cmd = Command.from_wire(wire)
        except ContractError:
            return
        p = self.processor
        # 重投的(回执会是 duplicate)、旧代次的(回执会是 stale_epoch)只停车,不中止任务、不立栅栏
        # (W00c6a 内审 S2)—— 停车本身无条件,那是偏安全的方向。
        fresh = p.idem.lookup(cmd.command_id) is None and cmd.control_epoch >= p.control_epoch
        if fresh:
            # **先立栅栏、清排队、中止当前的,再停车**(W00c6a 内审 B1、B2):只停车的话,活着的引擎
            # 把导航的 Cancelled 当「这个点没到」重发这个点(真 HAL 停车要等回执);只中止当前的话,
            # 排队里已收下的、排在锁前面的,照样起跑。栅栏等排队那一路处理完这条叫停才撤。
            p.fence(cmd.command_id)
            try:
                await p.abort_for_halt()
            except Exception:
                log.exception("halt 抢先中止任务失败,排队那一步还会再中止一次")
        try:
            await self._stop_motion()
        except Exception:
            log.exception("halt 抢先停车失败,排队那一步还会再停一次")

    # ------------------------------------------------------------ 监护(W00c6i)

    def _supervise(self, cmd: Command) -> str:
        """监护心跳:续(收到时刻 + ``ttl_ms``,单调钟)或放。**按会话**记:多人各自续、各自放;同一会话
        里序号不比见过的大的一律不认(断线补投的、手机到站点这一段迟到的旧心跳)。"""
        try:
            sup = parse_supervise(cmd.payload)
        except ContractError as exc:
            return f"payload: {exc}"
        now = self._mono()
        self._sessions = {k: v for k, v in self._sessions.items() if v[3] > now}
        prev = self._sessions.get(sup.session)
        if prev is not None and sup.seq <= prev[1]:
            return "stale_seq"
        # 放了的、过期的会话留 ``_SESSION_MEMORY_S``,挡同一会话里迟到的旧心跳
        # (站点的命令有效期 30 s)。
        if sup.action == "renew":
            if not self._supervised_now():
                log.info("有人现场监护了:%s", sup.operator or sup.session)
            until = now + sup.ttl_ms / 1000
            self._sessions[sup.session] = (sup.operator, sup.seq, until, until + _SESSION_MEMORY_S)
        else:
            log.info("监护放了:%s", sup.operator or sup.session)
            self._sessions[sup.session] = (sup.operator, sup.seq, 0.0, now + _SESSION_MEMORY_S)
        return ""

    def _supervised_now(self) -> bool:
        now = self._mono()
        return any(v[2] > now for v in self._sessions.values())

    async def _enforce_supervision(self) -> None:
        """``supervised`` 级别下没人监护了:当场中止 goto/巡检(排队的一起清掉),**再停车**
        (W00c6i 内审:顺序同叫停 —— 中止请求先进引擎队列;停车不依赖引擎,引擎卡住也停得住)。"""
        if self.autonomy != "supervised" or self._supervised_now():
            self._lapse_stopped = False
            return
        cur = self.processor.current
        moving = cur is not None and not cur.done and cur.kind in _AUTONOMOUS_KINDS
        if await self.processor.abort_kinds(_AUTONOMOUS_KINDS, "supervision_lost"):
            log.warning("监护过期或放了,中止 goto/巡检")
        if moving and not self._lapse_stopped:
            self._lapse_stopped = True
            try:
                await self._stop_motion()
            except Exception:
                log.exception("监护过期时停车失败(任务照样中止)")

    def _head_key(self) -> tuple[str, bool]:
        """(头尾方向, 不许自己走)。"""
        nav = self.parts.nav if self.parts is not None else None
        head = getattr(nav, "head", "unknown")
        block = getattr(nav, "head_block", None)
        return head, bool(block()) if callable(block) else head != "head"

    async def _enforce_head(self) -> None:
        """头尾方向(W11a、W09i):变了发事件、重发能力,**当场中止 goto/巡检、
        停车**(有人拿遥控器调了头:
        人在干预,行进方向也变了);能不能自己走变了也重发能力,变成不能就同样中止。不能自己走:头尾
        不知道,或者狗尾为前但后雷达没标定、没配避障。遥控照常。"""
        head, blocked = key = self._head_key()
        if key == self._head_told:
            return
        prev, self._head_told = self._head_told, key
        changed = bool(prev) and prev[0] != head
        if changed:                               # 起来后第一次读到不算「变了」
            self.events.emit("head_changed", {"head": head, "previous": prev[0]})
        if self.transport.connected:
            await self._publish_caps()
        if not blocked and not changed:
            return
        cur = self.processor.current
        moving = cur is not None and not cur.done and cur.kind in _AUTONOMOUS_KINDS
        if await self.processor.abort_kinds(_AUTONOMOUS_KINDS, "head_not_forward"):
            log.warning("头尾方向是 %s(%s):中止 goto/巡检", head,
                        "调了头" if changed else "不能自己走")
        if moving:
            try:
                await self._stop_motion()
            except Exception:
                log.exception("头尾调过来时停车失败(任务照样中止)")

    def _nav2_caps(self) -> dict[str, Any] | None:
        """W71:``{"ready": True}`` 或 ``{"ready": False, "reason": …}``;不是 Nav2 后端 None。
        停着没送时钟这种一派活就好的(``NAV2_TRANSIENT``)算就绪。"""
        nav = self.parts.nav if self.parts is not None else None
        if nav is None or not hasattr(nav, "nav2_ready"):
            return None
        from nexwar_agent.bridges.nav2_nav import NAV2_TRANSIENT
        why = nav.nav2_ready()
        if not why or any(k in why for k in NAV2_TRANSIENT):
            return {"ready": True}
        return {"ready": False, "reason": why[:200]}

    async def _stop_motion(self) -> None:
        """叫停(W00c6a):**先撤导航桥的目标**(桥进 Cancelled、从这一拍起不再发速度),再停 HAL。

        以前只停 HAL、指望引擎去停导航:引擎死了或卡住时,导航桥还在 ACTIVE,下一拍又发速度
        (仿真实测:叫停后 5 秒又走了 4 m,回执还是「收下」)。引擎活着时它会收到 Cancelled 和随后
        排进来的中止命令;重发下一个点之前要先等导航回待命(终态驻留),中止在那之前就处理掉了。
        停车本身失败照抛(站点回 502)。"""
        parts = self.parts
        nav_exc: Exception | None = None
        if parts is not None:
            try:
                await parts.nav.stop()
            except Exception as exc:  # noqa: BLE001 - 桥停不了也要接着停 HAL,最后再报
                nav_exc = exc
                log.warning("叫停时导航桥停不了(接着停 HAL): %s", exc)
        await self.hal.stop()
        if nav_exc is not None:
            raise nav_exc

    # ------------------------------------------------------------ 每拍

    async def step(self, dt_s: float) -> None:
        _cycle_tick("agent_ctl")                          # 代理控制环(不是执行端周期;默认关)
        if self._sh_track_s > 0 and getattr(self, "shadow3d", None) is not None:
            self._shadow_track_tick()                     # 第 4 轮 B7:跟踪期轻量核验(默认关)
        if self._prod_log is not None:
            self._prod_log_tick()                         # 第 4 轮 F:生产 / 基线记录(默认关)
        if self._mgate is not None and self._mgate.strict:
            await self._d86_feed_motion()
        if self._reconnect_pending and self.transport.connected:
            await self._flush_reconnect()
        if self._went_offline:
            self._went_offline = False
            await self._apply_offline_policy()
        await self._enforce_supervision()
        self._maybe_conflict_check()
        self._maybe_auto_find()
        if self._locsrv is not None:
            await self._locsrv.tick()            # 本机定位桥:心跳、定位器没声就当它断了
        if self._obs_srv is not None:
            self._obs_srv.tick()                 # 本机障碍桥:感知节点没声就当它断了
            st = self.obs_view.state()
            # 只在「能用 / 不能用 / 原因」变了时重发(ok 与 stale 之间来回翻不发,内审小)
            st = "ok" if st == "stale" else st
            if self.obs_view.frames:
                st += "/stamp_ok" if self.obs_view.stamp_trusted else "/stamp_bad"   # 外审 11-14
            fv = self._fov_caps()
            if fv is not None:
                # 视野表:学好了、或者进度每过一成,重发一次(不每帧发)
                st += f"/fov:{fv['state']}:{fv.get('frames', 0) * 10 // max(1, fv.get('need', 1))}"
            if st != self._obs_state_told:
                self._obs_state_told = st
                if self.transport.connected:
                    await self._publish_caps()   # 避障能不能用变了:站点、手机要知道
        if self._nav2_srv is not None:
            n2 = self._nav2_caps()
            if n2 != self._nav2_told:            # W71:Nav2 就绪没有、原因变了:站点要知道
                self._nav2_told = n2
                if self.transport.connected:
                    await self._publish_caps()
        if self._pers_srv is not None:
            self._pers_srv.tick()                # 本机人员桥:检测节点没声就当它断了
            self.person_view.tick()              # 人走了没有
            pst = self.person_view.key() + (
                tuple(self._standoff_caps().values()) if self._standoff_ok() else ()) + (
                (self._follow_caps().get("state"),) if self._standoff_ok() else ())
            tk = self.person_view.target_key()
            if pst != self._pers_state_told:     # 在不在看、有没有人、近不近变了:站点据此对账驱离
                self._pers_state_told = pst
                self._pers_target_told, self._pers_target_at = tk, self._mono()
                if self.transport.connected:
                    await self._publish_caps()
            elif tk != self._pers_target_told and self._mono() - self._pers_target_at >= 1.0:
                # 人还在、方向距离变了:站点在地图上标人要用新的(最多一秒一次)
                self._pers_target_told, self._pers_target_at = tk, self._mono()
                if self.transport.connected:
                    await self._publish_caps()
        pv = self.person_view
        if pv is not None and self._mono() >= getattr(self, "_snap_sweep_at", 0.0):
            # 真机 11-25:截图目录里没传走的旧截图,起来时和每小时清一次
            self._snap_sweep_at = self._mono() + 3600.0
            try:
                await asyncio.to_thread(pv.sweep_snapshots)
            except Exception:                            # 清不了不拖每拍
                log.exception("清旧截图出错")
        try:
            await self.autovoice.tick(
                moving=not self._tasks_idle(),
                persons=getattr(pv, "count", None) if pv is not None else None,
                nearest_m=getattr(pv, "nearest_m", None) if pv is not None else None)
        except Exception:                                # 自动放话术坏了不拖每拍
            log.exception("自动放话术出错")
        await self._boot_voice()
        if self.processor.motion_gate is not None:
            await self._sense_dock()             # W13 外审:实测在不在桩上、摘桩上危险
            dt = (self._on_dock, self._dock_hazard)
            if dt != self._dock_told:
                self._dock_told = dt
                if self.transport.connected:
                    await self._publish_caps()
        if self._payload_estop_ok():
            es = self._estop_caps()              # 外审 POC r2 #1:锁上、解开都马上告诉站点
            # 发出去了才算报过(外审 POC r3 #4:断网时先记上「报过了」,重连后就不再发)
            if es != getattr(self, "_estop_told", None) and self.transport.connected:
                await self._publish_caps()
        if self.parts is not None:
            sc = self._apply_speed_cap()         # W29:全狗限速到点取消
            if sc != self._speed_cap_told:
                self._speed_cap_told = sc
                if self.transport.connected:
                    await self._publish_caps()
            # Phase 3:运动许可每拍续签(条件不满足就撤回);导航这一拍发的速度按它仲裁
            await self._stop_confirm()
            self._verify_tick()
            await self._watch_control()
            permit_why = self.permits.tick(bool(getattr(self.parts.nav, "odom_ok", True)))
            self.loc_stats.permit(permit_why)
            await self.parts.step(dt_s)          # 两个桥:导航状态机 + 设备事件
            await self._enforce_head()
        try:
            await self._watch_force()
        except Exception:                         # 受力检测出毛病不许带走这一拍
            log.exception("受力检测这一拍炸了")
        try:
            await self._watch_cover()
        except Exception:                         # 遮挡检测出毛病不许带走这一拍
            log.exception("被遮挡检测这一拍炸了")
        try:
            await self._watch_fault_latch()
        except Exception:                         # 不许带走这一拍;锁存本身照样在许可那一路生效
            log.exception("故障锁存能力刷新这一拍炸了")
        await self._feed_trail()
        try:
            self._log_rtk()
        except Exception:                             # 记不下 RTK 解不许挡住这一拍
            log.exception("记 RTK 解出错")
        await self._check_rtk()
        await self.processor.step(dt_s)
        if self._zones_pending is not None and self._tasks_idle():
            await self._apply_zones(self._zones_pending)
        if self.video is not None:
            self.video.step()
        if self.recorder is not None:
            try:
                self.recorder.step()
            except Exception:                     # 录像出毛病不许带走这一拍(狗照样巡检、遥控)
                log.exception("录像这一拍炸了")
        await self._watch_board()
        if self.lens is not None and self.lens.due() \
                and (self._lens_task is None or self._lens_task.done()):
            # 取一帧要起 ffmpeg、最长等 15 s:放后台,不卡这一拍(遥测、导航照走)
            self._lens_task = asyncio.get_running_loop().create_task(self._lens_check())
        await self._watch_faults()
        await self._watch_link()
        await self._flush_events()
        await self._publish_status()
        await self._maybe_telemetry()
        if self._blackbox is not None:
            self._blackbox.tick(self)            # 自己吞异常、不阻塞
        if self._cmdtrace is not None:
            try:
                o = await self.hal.odometry()
                self._cmdtrace.feedback(o.vx, o.wz, o.stamp_ms)
            except Exception:                     # noqa: BLE001 — 追踪不许带走这一拍
                pass

    async def _watch_link(self) -> None:
        """跟运控断了(旁路进程重启、连接被关):过 :data:`HAL_RETRY_S` 在后台重连、核对控制权,
        不行每隔这么久再试。重连只是把链路接回来:断线时手上的任务照断线规矩处理过了,这里不让狗动。"""
        if self._closed or (self._link_job is not None and not self._link_job.done()):
            return
        try:
            h = await self.hal.health()
        except Exception:  # noqa: BLE001 - 健康都读不出:这一拍不判
            return
        ok, now = h.link_ok, self._mono()
        self._control_held = bool(ok and h.control)
        if ok:
            self._link_down_at = None
            if self._await_control and now >= self._reclaim_at:
                self._reclaim_at = now + HAL_RETRY_S
                if h.control:
                    self._await_control = False
                    log.warning("运动控制权回来了:开始收会让机器人动的任务")
                    return
                if not AUTO_RETAKE:
                    return                              # 状态不明:不自己去拿,等人工确认接管
                self._link_job = asyncio.get_running_loop().create_task(self._reclaim())
                return
            if self._reclaim_left > 0 and now >= self._reclaim_at:
                if h.control:
                    self._reclaim_left = 0
                    return
                self._reclaim_left -= 1
                self._reclaim_at = now + HAL_RETRY_S
                self._link_job = asyncio.get_running_loop().create_task(self._reclaim())
            return
        if self._link_down_at is None:
            self._link_down_at = now
            log.warning("跟运控断了:%g 秒后重连", HAL_RETRY_S)
            return
        if now - self._link_down_at < HAL_RETRY_S:
            return
        self._link_down_at = now                      # 没连上:从现在再等一个周期
        self._link_job = asyncio.get_running_loop().create_task(self._reconnect_hal())

    async def _reconnect_hal(self) -> None:
        try:
            await self.hal.connect()
        except Exception as exc:  # noqa: BLE001 - 还连不上:下个周期再试
            log.warning("重连运控没成:%s", exc)
            return
        log.warning("重新连上运控了")
        if self._bridges_owed:
            try:
                await self._bridges_up()
            except Exception:                  # HAL.connect 刚成过,桥不该炸:记下、照常拿控制权
                log.exception("连上运控以后补连桥没成")
        self._reclaim_left = HAL_RECLAIM_TRIES if AUTO_RETAKE else 0   # 默认只试这一次
        self._reclaim_at = self._mono() + HAL_RETRY_S
        await self._reclaim()

    async def _reclaim(self) -> None:
        """重连以后拿回控制权;没拿成 :meth:`_watch_link` 过一阵再拿
        (最多 :data:`HAL_RECLAIM_TRIES` 次)。
        只拿控制权,不复位急停、不接着跑断线前的任务。"""
        try:
            await self.hal.acquire_control()
        except Exception as exc:  # noqa: BLE001 - 这次没拿成:过一阵再拿
            if self._await_control:
                log.debug("还没拿到运动控制权:%s", exc)  # 起来时记过一次;人拿着遥控器时不刷屏
                return
            left = self._reclaim_left
            log.warning("重连后拿控制权没成:%s(%s)", exc,
                        f"{HAL_RETRY_S:g} 秒后再拿,还剩 {left} 次" if left
                        else "不再自己拿:等人工确认接管(Orin 上旁路 hold)")
            return
        self._reclaim_left = 0
        if self._await_control:
            self._await_control = False
            self._control_held = True
            log.warning("拿到运动控制权了:开始收会让机器人动的任务")
            return
        log.warning("重连后拿回控制权了")

    async def _feed_trail(self) -> None:
        """录包时的轨迹(W00c6h):录包开始那一拍清空,录着的每拍喂一帧里程(读不到、不新鲜不喂)。"""
        rec = self.mapper is not None and bool(self.mapper.recording)
        if rec and not self._trail_on:
            self.trail.reset()
        self._trail_on = rec
        if not rec:
            return
        try:
            o = await self.hal.odometry()
        except Exception:  # noqa: BLE001 - 这一拍读不到:不记,下一拍再说
            return
        if o.valid:
            self.trail.feed(o.x, o.y, o.yaw)

    def _unsealed_now(self) -> int | None:
        """W30b 复查:发件箱、录像暂存里封不上、扣着不传的证据有几个(随遥测的盘况报,站点按当前值对账
        告警)。没配证据加密回 ``None``(不报)。件数变了记一笔日志。"""
        if self._unsealed is None:
            return None
        n, why = self._unsealed()
        if self.recorder is not None:
            stuck = getattr(self.recorder, "seal_failed", {})
            n += len(stuck)
            why = why or next(iter(stuck.values()), "")
        if n != self._unsealed_told:
            (log.warning if n else log.info)("无法加密、扣着不传的证据:%d 个 %s", n, why)
            self._unsealed_told = n
        return n

    async def _watch_control(self) -> None:
        """Phase 6 控制权管理:每拍读 HAL 控制权;读不到按「未知」(= 没有)处理。"""
        try:
            st = await self.hal.control_status()
        except HalUnsupported:
            self.control_watch.update(None, "这台机器的 HAL 不报控制权")
            return
        except Exception as exc:  # noqa: BLE001 - 读不到一律按「未知」= 没有控制权(fail-closed)
            self.control_watch.update(None, f"读控制权失败:{type(exc).__name__}: {exc}")
            return
        held = getattr(st, "held", None)
        self.control_watch.update(held if isinstance(held, bool) else None,
                            str(getattr(st, "detail", "") or ""))

    async def _watch_faults(self) -> None:
        """HAL 故障集合变了就发一条 ``robot_fault``(W00c5a)。狗只报事实:哪条算跌倒、算不算
        P1,是站点的判定。故障帧是**状态**不是事件,厂商会一直重推同一组 —— 所以只在变的那一拍发。
        事件走事件簿:断线期间留在狗上,重连补投、站点确认即清。"""
        try:
            now = tuple(await self.hal.faults())
        except HalUnsupported:
            return
        except Exception as exc:
            # 同一个毛病只在变的那一拍记一条(带栈):每拍一条会把日志刷满。
            why = f"{type(exc).__name__}: {exc}"
            if why != self._faults_error:
                self._faults_error = why
                log.exception("读 HAL 故障失败,这一拍不判")
            return
        self._faults_error = ""
        if now != self._last_faults:
            self._last_faults = now
            self.events.emit("robot_fault", fault_event_data(now))

    async def _apply_offline_policy(self) -> None:
        cur = self.processor.current
        if cur is None:
            return
        policy = policy_for(cur.kind)
        if policy.on_disconnect == "continue_if_safe":
            h = await self.hal.health()
            b = await self.hal.battery()
            safe = (not h.estop) and bool(await self._loc_ok(h)) and h.control \
                and b.percent > BATTERY_FLOOR_PCT
            log.info("断线,当前任务 %s 按 continue_if_safe:%s", cur.task_id,
                     "继续" if safe else "停住等待")
            await cur.on_offline(safe)
        elif policy.on_disconnect == "stop_and_wait":
            await cur.on_offline(False)
        # execute_locally:什么都不做

    async def _boot_voice(self) -> None:
        """开机就绪播报(POC 11-05,:mod:`nexwar_agent.bootvoice`):一秒判一次,报完就不再判。"""
        bv = self.bootvoice
        now = self._bootvoice_mono()
        if bv.done or now - self._bootvoice_at < 1.0:
            return
        self._bootvoice_at = now
        try:
            h = await self.hal.health()
            n2 = self._nav2_caps()
            await bv.tick(site=bool(self.transport.connected), control=bool(h.control),
                          loc=await self._loc_ok(h) is True,
                          nav2=n2 is None or bool(n2.get("ready")))
        except Exception:                                # 播报坏了不拖每拍
            log.exception("开机就绪播报出错")

    async def _loc_ok(self, h) -> bool | None:
        """定位可不可信(W00c6e):看锚定;没有引擎零件(没加载地图)就是 ``None``(按运控的里程新鲜)。"""
        if self.parts is None:
            return None
        o = await self.hal.odometry()
        return self.parts.nav.anchor.ok(h.loc_quality > 0.0 and o.valid)

    async def _flush_events(self) -> None:
        if not self.transport.connected:
            return
        for ev in self.events.pending():
            await self.transport.publish(self.topics.event, _dumps(ev.to_wire()), qos=1)
            self.events.mark_acked(ev.seq)

    async def _publish_status(self, *, force: bool = False) -> None:
        if not self.transport.connected:
            return
        h = await self.hal.health()
        motion = await self.hal.motion_status()
        st = compose_status(online=True, boot_id=self.boot_id,
                            ready=compose_ready(h, motion, loc_ok=await self._loc_ok(h)),
                            control_epoch=self.processor.control_epoch, now_ms=self._now(),
                            task=self.processor.task_summary())
        wire = st.to_wire()
        key = {k: v for k, v in wire.items() if k != "last_seen"}
        now = self._now()
        due = self._next_status_ms is not None and now >= self._next_status_ms
        if not force and not due and key == self._last_status_wire:
            return
        self._last_status_wire = key
        self._next_status_ms = now + self.status_period_ms
        await self.transport.publish(self.topics.status, _dumps(wire), qos=1, retain=True)

    async def _refresh_devices(self) -> None:
        try:
            # 一样都没有(没装上装、没配 RTK 的仿真狗)就不带:单狗视图里是 None,不是空清单
            self._devices_ready = bool(await self.devices.refresh())
        except asyncio.CancelledError:
            raise
        except Exception:                               # 下一轮再收
            log.exception("设备健康没收成")

    async def _maybe_pose_log(self, now: int) -> None:
        """日志设计(用户 11-10):任务进行中每 :data:`POSE_LOG_MS` 记一行位置 —— 不管连没连着站点。
        出事时断了网,站点那段没有轨迹;这些行先留在机器人上,联网后随日志补传,导出时补上那一段。"""
        cur = self.processor.current
        if cur is None or cur.done or now < self._next_pose_log_ms:
            return
        self._next_pose_log_ms = now + POSE_LOG_MS
        try:
            odom, health = await self.hal.odometry(), await self.hal.health()
            anchor = self.parts.nav.anchor if self.parts is not None else None
            if anchor is not None:
                odom_ok = health.loc_quality > 0.0 and odom.valid
                est = anchor.estimate((odom.x, odom.y, odom.yaw)) if odom.valid else None
                ok = est is not None and anchor.ok(odom_ok)
                q = anchor.quality(odom_ok)
            else:
                est = (odom if odom.valid else None)
                ok, q = est is not None, health.loc_quality
            m = self.loaded_map
            if est is None:
                log.info("位置 未知 task=%s 定位=不可信 质量=%.2f", cur.task_id, q)
            else:
                log.info("位置 (%.2f, %.2f, %.2f) map=%s task=%s 定位=%s 质量=%.2f",
                         est.x, est.y, est.yaw, f"{m[0]}:{m[1]}" if m else "-", cur.task_id,
                         "可信" if ok else "不可信", q)
        except Exception:                               # 记位置不能挡住任务
            log.debug("记位置失败", exc_info=True)

    async def _maybe_telemetry(self) -> None:
        now = self._now()
        await self._maybe_pose_log(now)
        if self._next_telemetry_ms is None:
            self._next_telemetry_ms = now + self._telemetry_period
            return
        if now < self._next_telemetry_ms or not self.transport.connected:
            return
        self._next_telemetry_ms = now + self._telemetry_period
        cur = self.processor.current
        storage = None
        if self._storage is not None and now >= self._next_storage_ms:
            storage = self._storage()
            if storage is not None:
                self._next_storage_ms = now + STORAGE_EVERY_MS
                n = self._unsealed_now()
                if n is not None:
                    storage = dataclasses.replace(storage, unsealed=n)
        dv = self.devices
        if dv is not None and dv.wanted() and now >= self._next_devices_ms:
            self._next_devices_ms = now + DEVICES_EVERY_MS
            if self._devices_task is None or self._devices_task.done():
                self._devices_task = asyncio.get_running_loop().create_task(
                    self._refresh_devices())
        tele = compose_telemetry(
            now_ms=now, odom=await self.hal.odometry(), battery=await self.hal.battery(),
            health=await self.hal.health(), loaded_map=self.loaded_map,
            task_state=cur.state if cur is not None else None, online=self.online,
            storage=storage, anchor=self.parts.nav.anchor if self.parts is not None else None)
        if self.rtk is not None:
            tele = dataclasses.replace(tele, rtk=self.rtk.latest())
        if self._devices_ready and dv is not None and dv.last is not None:
            self._devices_ready = False                 # 收好的那一份带一次
            tele = dataclasses.replace(tele, devices=dv.last)
        nav_path = getattr(self.parts.nav, "current_path", None) if self.parts is not None else None
        nav = self._nav_report.wire(nav_path() if nav_path is not None else None, now)
        if nav is not None:
            tele = dataclasses.replace(tele, nav=nav)
        if self.bind is not None:
            bn = await asyncio.to_thread(self.bind.net)
            if bn:
                tele = dataclasses.replace(tele, net={**tele.net, **bn})   # W42:WiFi 状态
        await self.transport.publish(self.topics.telemetry, _dumps(tele.to_wire()), qos=0)
