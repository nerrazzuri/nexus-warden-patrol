"""站点从狗报的事实里认出告警(W00c5a;原先住在狗上的老服务里,§5.2 那张表的左半边)。

**狗只报事实,判定在站点**(总设计 §3.3)。事实来自 MQTT:状态(在线、就绪四项、当前任务)、
事件(任务终态、巡检点位、``robot_fault``)、遥测(时间戳),外加站点自己看得见的两件事:
状态过期(掉线)、排程这一拍没办成。

**认事实,不判级。** 哪个 ``kind`` 是几级只在 ``alerts.LEVEL_OF`` 里说一次。

**状态是状态,不是事件。** 同一份状态会反复来(定时重发、重连补发),``raise_alert`` 喂一次
``count`` 就加一 —— 所以每台狗记着「上次是什么」,只在**变了**的那一刻报一次。记忆按狗分开:
两台狗同时急停是两件事。

**认不出来的就不报。** 跌倒按故障文字认(词表原样搬来,**待真机**:按故障码认);形状不对的
``robot_fault`` 记日志、不报。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.binding import wifi_view
from nexwar_contract.errors import ContractError
from nexwar_contract.messages import (
    Event,
    Status,
    TaskState,
    Telemetry,
    parse_fault_event_data,
)
from nexwar_contract.navcodes import FAIL_CODES, fail_code
from nexwar_contract.storage import WARN_RATIO
from nexwar_site.alert_store import AlertDesk
from nexwar_site.clockskew import ALARM_S as SKEW_ALARM_S
from nexwar_site.clockskew import CLEAR_S as SKEW_CLEAR_S
from nexwar_site.clockskew import ClockSkew
from nexwar_site.priorities import STANDBY_PREFIX

log = logging.getLogger(__name__)

#: 故障文本里出现这些词就认作跌倒。**这是个假设,真机清单里要量**:厂商故障帧只有自由文本,
#: 没有结构化的「跌倒」标记。不收单独一个 ``fall``:它会命中 ``fallback``,误报一条 P1 的代价
#: 是有人半夜开车出门。
FALLEN_WORDS: tuple[str, ...] = ("跌倒", "摔倒", "倒地", "fallen", "fall down", "falldown",
                                 "tipped over")
#: 上装接在继电器上的几路(W21):``payload_<哪一路>`` 故障 → 同名告警。
PAYLOAD_OUTPUTS = {"strobe": "警灯", "siren": "警笛", "spotlight": "聚光灯", "amp": "功放"}

#: 失败理由里出现这些词才认作「没电中止」。代理引擎那条理由原文是「电量 22% 低于中止线 25%」。
BATTERY_WORDS: tuple[str, ...] = ("电量", "电池", "battery")

#: 站点自己那一行告警的 ``robot``。
SITE = "site"

#: 排程这一轮的去向 → (告警 kind, 人话)(W00c6c)。P1 ``schedule_missed``:本该有狗去巡逻而没去;
#: P2 ``schedule_skipped``:排程自己写了错过就算了,但错过本身要知道;P2 ``schedule_blocked``:狗要人
#: 监护、排程派不了(过渡期,W00c6i —— 人要做的是改配置,不是立刻动身)。``started``、``displaced``、
#: ``busy`` 不在表里。
_SCHEDULE_ALERTS: dict[str, tuple[str, str]] = {
    "no_robot": ("schedule_missed", "到点没有能派的机器人"),
    "ambiguous": ("schedule_missed", "能派的机器人不止一台,排程未写派哪台"),
    "skew": ("schedule_missed", "站点的钟不可信,不起"),
    "dispatch_failed": ("schedule_missed", "派了,机器人未接收"),
    "alarm": ("schedule_missed", "错过了(排程要求报警)"),
    "lost": ("schedule_missed", "派出去了,回执超时,机器人一直未接收"),
    "skip": ("schedule_skipped", "错过了,按排程跳过本轮"),
    "supervised": ("schedule_blocked", "机器人要人现场监护,排程无法派单"),
    # W14:被事件派遣、手动派单、遥控打断了,不续(W00c2b 决定 D2A,用户 2026-10-02 维持)
    "preempted": ("schedule_interrupted", "跑到一半被更优先的任务打断了,本轮未巡完、不续"),
    # 第 9 轮 W9-02:选了「迟到也跑」的,到点没就绪先说在等(P2),补跑起来了自己关;等到下一轮都没跑成
    # 才报错过(P1)
    "late_waiting": ("schedule_waiting", "到点机器人还没就绪,就绪了会补跑"),
    "late_gave_up": ("schedule_missed", "等到下一轮机器人都一直没就绪,这一轮没跑"),
}
_SCHEDULE_TITLE = {"schedule_missed": "本轮未执行", "schedule_skipped": "跳过了一轮",
                   "schedule_waiting": "在等机器人",
                   "schedule_blocked": "无法派单", "schedule_interrupted": "本轮未巡完"}

#: 站点主循环多久调一次 :meth:`SiteAlertSources.step`(秒)。升级时限是分钟级,5 s 够细。
STEP_S = 5.0

#: 发件箱最老一条待传的等了这么久(秒)还没传上来,出 ``upload_backlog``;降到下面那个数以下才重新武装。
BACKLOG_ALARM_S = 1800
BACKLOG_CLEAR_S = 600
#: 盘水位回落到这以下,``disk_80`` 才重新武装(迟滞:不在 80% 上下抖出一串告警)。
DISK_CLEAR_RATIO = 0.75

#: 掉线告警的迟滞:回来之后要连着在线这么久(毫秒),再掉线才另起一条。4G 抖一下就一条新 P1,
#: 人很快就不看 P1 了;这段时间里又掉的,算同一次。
OFFLINE_REARM_MS = 60_000
#: W72(用户 11-03):遗言报的掉线(WiFi 闪断)等这么久(秒)还没回来才报;这之前回来了只记一笔已解决的
#: 记录、不推送。状态过期才发现的掉线(已经静默了一分半)不等,马上报。
OFFLINE_ALERT_S = 30
#: W72:点位没到只记录;同一个点连着这么多趟没到,才报 P1 要人处理(路多半被堵死了)。
WAYPOINT_MISS_RUNS = 3


_OFFLINE_KINDS = ("robot_offline", "robot_offline_idle")


def _hit(text: str, words: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(w in low for w in words)


#: 狗上起飞前检查拒单时的理由开头(``engine/machine.py`` 的 ``_preflight_reason``)。
PREFLIGHT_PREFIX = "起飞前检查未通过"
#: 起飞前检查的各项 → (人话, 该做什么)。按顺序取第一个失败的:没标原点时电量项也会失败(算不出出发线),
#: 原点排在电量前面。
_PREFLIGHT_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("home", "地图还未标原点",
     "让机器人在这张地图上定好位,在手机或网页的定位页点「在这儿标原点」"),
    ("localized", "定位还未稳定", "到定位页帮它重新定位,定好后再派"),
    ("device_ready", "机器人还未就绪(控制权或急停)", "看急停是否按下、控制权是否在站点手里"),
    ("nav_ready", "导航还未就绪", "等一分钟再派;一直不好就在诊断页看导航"),
    ("battery", "电量不够出发", "先去充电或换电池"),
    ("storage", "机器人存储空间不足", "到诊断页清理空间"),
    ("removable", "机器人存储设备有问题", "到诊断页看存储"),
)


def _preflight(reason: str) -> tuple[str, str, str] | None:
    """起飞前检查拒单 → (哪一项, 标题后半, 该做什么);不是这种失败 → ``None``。"""
    if not reason.startswith(PREFLIGHT_PREFIX):
        return None
    failed = re.findall(r"([a-z_]+)\(", reason)
    for name, title, act in _PREFLIGHT_ITEMS:
        if name in failed:
            return name, title, act
    return "other", "原因见详情", "看详情里的原文"


#: 定位变差、打滑(W29):先报 P2,这么多秒还没恢复再报 P1。
LOC_P1_S = 30
#: 空闲的狗定位不可信(对账 S6):连着这么多秒报 P2 ``loc_lost_idle``「派不了单」,好了自己解决。两分钟:
#: 定位器自己能好的都比这短(2026-10-13 雷达挡了又恢复约 45 s;MOLA 重启后按最后的位置重定位,σ 降回
#: 可信约 20 s;换先验几十秒);再长,就要等到排程派不出去(P1 漏跑)、出了入侵派不了才知道。
LOC_IDLE_P2_S = 120
#: 狗刚起来(第一次见、换了 boot_id)或者刚换完图:定位器要人到场给初始位置(真定位器重开过、新图上都是
#: 这样),人多半正在弄 —— 从那一刻起宽限到这么多秒才报,不在人设位置的时候吵。
LOC_IDLE_BOOT_S = 300


#: 站点派的回原点那一趟的任务号开头(standby.py ``return_home``)。
HOME_TASK_PREFIX = STANDBY_PREFIX + "home-"


def _rtk_heals(a: Any) -> bool:
    """用户 11-27:这条 RTK 告警随定位好了关吗。「基站挪了」不关(要人改基站坐标或重新配准);
    老站点报的没记 ``event``,按标题认。"""
    ev = (a.context or {}).get("event")
    if ev:
        return ev != "rtk_base_moved"
    return not str(a.title).startswith("基站坐标")


def _teleop(task_id: object) -> bool:
    from nexwar_site.dispatcher import TELEOP_TASK_PREFIX
    return str(task_id or "").startswith(TELEOP_TASK_PREFIX)


@dataclass
class _Mem:
    """一台狗的「上次是什么」。"""

    estop: bool = False
    loc_lost_running: bool = False
    #: 跑着任务、定位不行从哪一刻起(站点的钟;W29:先报 P2,30 秒还没好再报 P1)。
    loc_since: int | None = None
    loc_p1: bool = False
    #: 空闲的狗定位不可信(对账 S6):最近一份在线状态里定位不行没有、空闲着不行从哪一刻起(站点的钟)、
    #: 这一回报过没有、起来 / 换图的宽限到哪一刻、狗最近一条遥测里说的原因。
    loc_bad: bool = False
    loc_idle_since: int | None = None
    loc_idle_p2: bool = False
    loc_quiet_until: int = 0
    loc_reason: str = ""
    fallen: bool = False
    skew: bool = False
    skew_ok_since: int | None = None    # 钟差落回「慢一点也算对上」那一段的起点(W70)
    skew_bad_since: int | None = None   # 钟差超过报警线那一段的起点(1.1-15 第 3 条:连着超才报)
    #: W42:上次报过的 WiFi 改动(编号;空 = 没有挂着的)。
    wifi_change: str = ""
    disk80: bool = False
    backlog: bool = False
    offline: bool = False
    running: bool = False
    started: str = ""
    boot_id: str = ""
    #: 由掉线变回在线的时刻(站点的钟);``None`` = 还没掉过线。掉线告警的迟滞用它。
    online_since: int | None = None
    #: 这一段连着在线从哪一刻起(站点的钟;站点起来后第一次见它在线也算);掉线清掉。连着在线过了
    #: :data:`OFFLINE_REARM_MS` 就把挂着的「已离线」解决(W70,用户 11-03 现场)。
    up_since: int | None = None
    #: 最后一次遥测里的地图位姿(``MapPose`` 的报文)与收到的时刻(站点的钟),告警带现场用(W17)。
    pose: dict | None = None
    pose_ms: int = 0
    #: 报过「狗在禁行区里」的 P1、还没自己解决(W41);狗离开禁行区够远从哪一刻起(站点的钟)。
    nogo: bool = False
    nogo_clear_since: int | None = None
    #: W72:这一次掉线从哪一刻起(站点的钟;遗言或过期)、掉的时候在不在跑任务、报过没有。
    offline_since: int | None = None
    offline_running: bool = False
    offline_told: bool = False
    #: W72:掉过线、急停要按回来第一份状态重新认(还按着再报一次,松开了解决)。
    estop_recheck: bool = False
    #: W72:报过定位变差 / 定位丢失暂停、还没解决(定位好了一起解决)。
    loc_alerted: bool = False
    #: 用户 11-27:挂着会随定位好了关的 RTK 告警(``rtk_disagree`` / ``rtk_gave_up``)
    rtk_alerted: bool = False
    #: W72:录像断着的那几路相机(都录回来了才解决「录像中断」)。
    rec_failed: set = field(default_factory=set)
    #: W72:点位名 → 连着没到的那几趟(任务号);到过一次清掉。
    wp_miss: dict = field(default_factory=dict)
    #: 易用性 37 复测:起点被挡(start_blocked)记过一笔的任务 —— 同一趟每个点都秒失败,只记一笔
    start_blocked: set = field(default_factory=set)


#: W41(2026-10-26 现场:禁行区删了、狗也不在里面了,P1 还挂着、也不提示能关):狗报的位置离每一个
#: 在生效的禁行区(禁行、抹掉)都至少这么远、连着这么久,「狗在禁行区里」就自己解决。定位不可信时
#: 遥测没有位姿,不解决。
NOGO_CLEAR_M = 0.5
NOGO_CLEAR_S = 5
#: 机器人的钟慢、但在报警线以内,稳住这么久(秒)也算对上了(W70:慢的那边估计里含在途)。
#: 1.1-15 第 3 条(11-26 场景测试:16 分钟开关 8 次):30 → 60。
SKEW_SLOW_OK_S = 60
#: 钟差连着超过报警线这么久(秒)才报(1.1-15 第 3 条,用户 11-29「问题不大」):估计在 1–2 s 之间晃时
#: 偶尔冒过 2 s 的那几拍不报。真坏了的钟晚 1 分钟知道。
SKEW_RAISE_AFTER_S = 60


class SiteAlertSources:
    def __init__(self, desk: AlertDesk, *, now_ms: Callable[[], int],
                 is_stale: Callable[[str], bool] | None = None,
                 skew_of: Callable[[str], float | None] | None = None) -> None:
        #: 天气(W29,``weather.WeatherDesk``):雷暴中出动的入侵告警写明。站点主程序接上。
        self.weather: Any = None
        self.desk = desk
        self._now = now_ms
        #: 这台狗的状态是不是过期了(派遣器按站点的钟算)。``None`` = 不看过期。
        self._is_stale = is_stale
        self._mem: dict[str, _Mem] = {}
        #: 狗的钟差从哪来(W09d):主程序接派遣器的(站点只有一份);没接就自己按遥测算。
        self._skew = ClockSkew(now_ms=now_ms)
        self._skew_of = skew_of
        self._site_errors: dict[str, str] = {}
        #: POC 11-06:上装急停按钮按下了,站点叫停这台(``attach`` 时接上派遣器)。
        self._disp: Any = None
        #: 排程告警合并进来的排程 id(按告警的键),拼标题用(W00c6c 内审)。
        self._sched_entries: dict[str, list[str]] = {}
        #: 入侵告警合并进来的防区(按告警的键),拼标题用(W16)。
        self._incident_zones: dict[str, list[str]] = {}
        #: 每条狗的告警都带上狗最后在哪、在跑哪一趟(W17)。
        #: W44 第四期:地图位姿 → 在哪(站点主程序接上:命名区域,没命名用防区名)。
        self.where_of: Callable[[dict], str | None] | None = None
        desk.context_for = self.here
        #: 每台狗最近一次报的上装故障(W21 复查,``payload_*`` 的集合)。告警按它**每拍对账**:
        #: 报、解决失败了下一拍再来;站点起来时从事件库读回每台狗最近一条 ``robot_fault``。
        self._payload: dict[str, frozenset[str]] = {}
        self._payload_loaded = False
        #: 每台狗每一路上装故障机器人说的原文(POC 11-05:竞品转接报「竞品主控连不上」,不是继电器板)
        self._payload_text: dict[str, dict[str, str]] = {}
        #: 某一版图上在生效的禁行区、限速区(``NavZones.effective``,W41)。主程序接上;``None`` =
        #: 「狗在禁行区里」不自己解决。
        self.nav_zones: Callable[[str, str], Any] | None = None

    def here(self, robot: str) -> dict:
        """这台狗的现场(W17):最后一次报的地图位姿(带站点收到的时刻)、正在跑的那一趟。站点那一行、
        没见过的狗:空的。"""
        m = self._mem.get(robot)
        if m is None:
            return {}
        out: dict = {}
        if m.pose is not None:
            out["pose"] = dict(m.pose) | {"at_ms": m.pose_ms}
            if self.where_of is not None:
                # W44 第四期:在哪(命名的区域,没命名用防区名),报警、报表上写「在A区」
                try:
                    w = self.where_of(m.pose)
                except Exception:                    # 现场拿不到不许挡住告警
                    log.exception("%s 在哪算不出来", robot)
                    w = None
                if w:
                    out["where"] = w
        if m.running and m.started:
            out["task_id"] = m.started
        return out

    def attach(self, dispatcher) -> None:
        """挂到派遣器的三条上行回调上。挂之前先用库里**最后见过**的状态给每台狗的记忆做种:
        站点重启后记忆是空的,不做种的话,重启前已经确认过、还按着的急停会另起一条没确认的 P1,
        停机期间跑着任务掉线的狗会被报成空闲掉线(P2)(W00c5a 内部评审)。"""
        import json

        from nexwar_contract.errors import ContractError as _CE
        for row in dispatcher.db.query("SELECT robot_id, status FROM robot_state "
                                       "WHERE status IS NOT NULL"):
            try:
                self.seed(row["robot_id"], Status.from_wire(json.loads(row["status"])))
            except (_CE, ValueError, TypeError):
                log.warning("%s 库里的状态读不懂,不做种", row["robot_id"])
        self._disp = dispatcher
        dispatcher.on_status(self.on_status)
        dispatcher.on_event(self.on_event)
        dispatcher.on_telemetry(self.on_telemetry)
        # 站点自己推的「没回待命点」(W00c6b):以前只进 SSE 事件流,告警簿不收、值守屏看不见。
        dispatcher.feed.listen(self.on_feed)
        self._is_stale = self._is_stale or dispatcher.is_stale

    def _payload_button(self, rid: str, button: str) -> None:
        """POC 11-06:竞品上装的按钮。求助 → P1 要人处理(不自己消失);急停 → P1 + 站点叫停这台
        (跟手机上点「叫停」一样:停住、不再派,要人点恢复)。急停只是辅助:机器人那头已经先停了。"""
        if button == "sos":
            self.desk.raise_alert(kind="payload_sos", robot=rid, title="现场有人按了求助按钮",
                                  detail="上装的求助按钮被按下,请马上派人到机器人所在位置")
        elif button == "estop":
            self.desk.raise_alert(kind="payload_estop", robot=rid, title="上装急停按钮被按下",
                                  detail="机器人已停住,站点已叫停这台;确认现场安全后在机器人页点恢复")
            disp = self._disp
            if disp is None:
                return
            import asyncio
            try:
                asyncio.get_running_loop().create_task(
                    disp.halt(rid, issued_by="上装急停按钮", reason="payload_estop"))
            except RuntimeError:
                log.error("%s 上装急停按钮:没在事件循环里,站点没叫停", rid)

    def _m(self, rid: str) -> _Mem:
        m = self._mem.get(rid)
        if m is None:
            m = self._mem[rid] = _Mem()
            self._restore(rid, m)
        return m

    def _restore(self, rid: str, m: _Mem) -> None:
        """用户 11-27:这台头一回见(站点刚起来,没读回状态做种)—— 库里挂着的、条件恢复就该关的告警
        记上,第一份好的状态就关(以前「空闲时定位不可信」只在内存记着坏过才关,重启后永远挂着)。"""
        try:
            m.loc_bad = self.desk.has_open(rid, "loc_lost_idle")
            m.loc_alerted = any(self.desk.has_open(rid, k)
                                for k in ("loc_degraded", "loc_lost_paused"))
            m.rtk_alerted = self.desk.has_open(rid, "rtk")
        except Exception:
            log.exception("%s 库里挂着的告警没查成", rid)

    def seed(self, rid: str, s: Status) -> None:
        """用一份**已经知道**的状态给记忆做种,不报任何告警。"""
        m = self._m(rid)
        m.boot_id = s.boot_id
        m.offline = not s.online
        if s.online:
            m.running = s.task is not None and s.task.state is TaskState.RUNNING
            m.estop = not s.ready.estop_clear
            m.loc_lost_running = m.running and not s.ready.loc_ok
            if m.loc_lost_running:
                # W29 外审 3:站点重启前就在丢定位 —— 从现在起重新计 30 秒(之前的时长不知道,
                # 宁可晚一点报 P1,不能不报)
                m.loc_since, m.loc_p1 = self._now(), False
            # 对账 S6:空闲着丢定位的同样从现在起计;库里挂着的那条,好了照样解决
            m.loc_bad = not s.ready.loc_ok
            if m.loc_bad and not m.running:
                m.loc_idle_since, m.loc_idle_p2 = self._now(), False
            if m.running:
                m.started = s.task.task_id
        # 外审 R8:库里还挂着禁行区 P1(站点重启前报的):照样盯着它离开、够久自动解决(计时从现在的
        # 新位置重新数)
        try:
            m.nogo = bool(self.desk.has_open(rid, "nogo"))
            # W72:库里挂着的定位告警(站点重启前报的),定位好了照样解决
            m.loc_alerted = any(self.desk.has_open(rid, k)
                                for k in ("loc_degraded", "loc_lost_paused"))
            m.rtk_alerted = self.desk.has_open(rid, "rtk")
            if self.desk.has_open(rid, "loc_lost_idle"):
                # 用户 11-27:库里挂着「空闲时定位不可信」(站点重启前报的)—— 照样等定位好了关
                m.loc_bad = True
        except Exception:
            log.exception("%s 查有没有挂着的禁行区 P1 没成", rid)
        m.nogo_clear_since = None

    # ------------------------------------------------------------ 状态

    def on_status(self, rid: str, s: Status) -> None:
        m = self._m(rid)
        if not s.online:
            # 遗言:ready 全是假,那不是急停、不是丢定位 —— 是掉线。
            self._offline(rid, m)
            return
        if s.boot_id != m.boot_id:
            # 狗重启过:它上一辈子的故障(跌倒)不再算数,起来第一拍它会报全集。
            m.boot_id = s.boot_id
            m.fallen = False
            m.loc_quiet_until = self._now() + LOC_IDLE_BOOT_S * 1000   # 对账 S6:刚起来,宽限
            m.nogo_clear_since = None                  # 复查 N2:重启过,离开禁行区从头数
        if m.offline:
            m.online_since = self._now()
            m.nogo_clear_since = None                  # 复查 N2:刚回来,从新的可信位置数
            self._blip_back(rid, m)
        if m.up_since is None:
            m.up_since = self._now()
        m.offline = False
        running = s.task is not None and s.task.state is TaskState.RUNNING
        m.running = running
        estop = not s.ready.estop_clear
        if estop and (not m.estop or m.estop_recheck):
            # 掉线回来还按着:站点这一刻才知道的事,再报一次(合进挂着的那条)
            self.desk.raise_alert(kind="estop_pressed", robot=rid, title="急停被按下",
                                  detail="机器人报急停未解除;松开后自动解除")
        elif m.estop and not estop:
            self.desk.resolve_all(rid, "estop_pressed", who="site:estop_released")   # W72
        m.estop, m.estop_recheck = estop, False
        # 代理的引擎丢定位就暂停(W29,决策 41):「跑着任务 + 定位不行」= 定位变差或打滑(跟里程对不上),
        # 狗原地停、等恢复。先报 P2;**30 秒还没好**再报 P1「定位丢失后暂停」叫人(``tick`` 里看)。
        loc = running and not s.ready.loc_ok
        if loc and not m.loc_lost_running:
            m.loc_since, m.loc_p1 = self._now(), False
            self.desk.raise_alert(kind="loc_degraded", robot=rid,
                                  title="定位变差或打滑:原地停下等恢复",
                                  detail=f"任务 {s.task.task_id} 正在运行,机器人报定位不行;"
                                         f"{LOC_P1_S} 秒内恢复就继续执行;恢复后自动解除")
            m.loc_alerted = True
        if s.ready.loc_ok and m.loc_alerted:
            # W72:定位好了,「定位变差」「定位丢失暂停」一起解决(只留记录)
            for k in ("loc_degraded", "loc_lost_paused"):
                self.desk.resolve_all(rid, k, who="site:loc_ok")
            m.loc_alerted = False
        if s.ready.loc_ok and m.rtk_alerted:
            # 用户 11-27:RTK 对不上时机器人报定位不可信(bridge_localizer),定位好了 = 重定位成了、
            # RTK 跟定位器对上了 ——「在按 RTK 重定位」「请了几次还不匹配」自己关;
            # 「基站挪了」要人改配置,不关
            self.desk.resolve_all(rid, "rtk", who="site:rtk_agree", only=_rtk_heals)
            m.rtk_alerted = False
        if not loc:
            m.loc_since = None
        elif m.loc_since is None:
            m.loc_since, m.loc_p1 = self._now(), False   # 丢着定位、没在计(W29 外审 3)
        m.loc_lost_running = loc
        self._loc_idle(rid, m, idle_bad=not running and not s.ready.loc_ok, ok=s.ready.loc_ok)
        if running and s.task.task_id != m.started:
            m.started = s.task.task_id
            if _teleop(s.task.task_id):                  # 第 11 轮 W10-04:遥控不是巡逻,不报开跑
                return
            self.desk.raise_alert(kind="run_start", robot=rid,
                                  title=f"开跑:{s.task.kind} {s.task.task_id}")
            # 用户 11-27:这台下一趟正常出发了,上次的「出发前检查未通过」自己关
            self.desk.resolve_all(rid, "preflight_refused", who="site:departed")

    def _loc_idle(self, rid: str, m: _Mem, *, idle_bad: bool, ok: bool) -> None:
        """空闲的狗定位不可信(对账 S6):开表 / 停表;定位好了把挂着的那条解决(解决不成下一份状态
        再来)。报在 ``tick`` 里(到点才报)。"""
        if idle_bad and m.loc_idle_since is None:
            m.loc_idle_since, m.loc_idle_p2 = self._now(), False
        elif not idle_bad:
            m.loc_idle_since = None
        if ok and m.loc_bad:
            try:
                self.desk.resolve_all(rid, "loc_lost_idle", who="site:loc_ok")
            except Exception:
                log.exception("%s 定位好了,空闲丢定位那条解决不了,下一份状态再来", rid)
                return
            m.loc_idle_p2 = False
        if not ok:
            m.nogo_clear_since = None                  # 外审 R5:不可信的那段不算「连着离开」
        m.loc_bad = not ok

    def _loc_idle_due(self, rid: str, m: _Mem) -> None:
        """到点(连着 :data:`LOC_IDLE_P2_S`,起来、换图后不早于宽限)还不好:报 P2,这一回只报一次;
        簿子里还挂着(站点重启前报过)不重复报;写不进去下一拍再报。"""
        if m.offline or m.loc_idle_since is None or m.loc_idle_p2:
            return
        now = self._now()
        if now < max(m.loc_idle_since + LOC_IDLE_P2_S * 1000, m.loc_quiet_until):
            return
        try:
            if not self.desk.has_open(rid, "loc_lost_idle"):
                detail = (f"已 {(now - m.loc_idle_since) // 60_000} 分钟多;"
                          f"机器人说:{m.loc_reason or '没说为什么'}。"
                          "到场设位置(手机单机器人页「设位置」),"
                          "或者查定位器;完成此条自动解除")
                self.desk.raise_alert(kind="loc_lost_idle", robot=rid,
                                      title="空闲的机器人定位不可信:无法派单", detail=detail[:300])
        except Exception:
            log.exception("%s 空闲丢定位 P2 报不出去,下一拍再报", rid)
            return
        m.loc_idle_p2 = True

    def step(self) -> None:
        """站点主循环每 ``STEP_S`` 秒调一次:看掉线,对账上装告警,再让 P1 未确认的升档,再修剪内存。"""
        self.tick()
        self.reconcile_payload()
        self.desk.escalate()
        self.desk.trim()

    def tick(self) -> None:
        """站点主循环每几秒调一次:状态过期 = 掉线(遗言也许没到)。"""
        if self._is_stale is None:
            return
        for rid, m in list(self._mem.items()):
            if not m.offline and self._is_stale(rid):
                self._offline(rid, m, silent_long=True)
            elif m.offline and not m.offline_told and m.offline_since is not None \
                    and self._now() - m.offline_since >= OFFLINE_ALERT_S * 1000:
                self._offline_alert(rid, m)               # W72:闪断 30 秒还没回来,报
            elif not m.offline and m.up_since is not None \
                    and self._now() - m.up_since >= OFFLINE_REARM_MS \
                    and any(self.desk.has_open(rid, k) for k in _OFFLINE_KINDS):
                try:                                      # W70/W72:连着在线过了迟滞,离线那条解决
                    for k in _OFFLINE_KINDS:
                        self.desk.resolve_all(rid, k, who="site:online")
                except Exception:
                    log.exception("%s 回来了,离线那条解决不了,下一拍再来", rid)
            elif m.loc_since is not None and not m.loc_p1 \
                    and self._now() - m.loc_since >= LOC_P1_S * 1000:
                try:                                      # 30 秒还没恢复:叫人(W29)
                    self.desk.raise_alert(kind="loc_lost_paused", robot=rid,
                                          title="定位丢失后暂停,30 秒未恢复:要人到场",
                                          detail="机器人原地停着,不靠不准的定位自己走;到场重新给位置,"
                                                 "或者遥控挪到看得清的地方;定位恢复后自动解除")
                    m.loc_alerted = True
                except Exception:                         # 写不进去:不标报过,下一拍再报(外审 3)
                    log.exception("%s 定位丢失 P1 报不出去,下一拍再报", rid)
                    continue
                m.loc_p1 = True
            self._loc_idle_due(rid, m)

    def _offline(self, rid: str, m: _Mem, *, silent_long: bool = False) -> None:
        """掉线了。遗言报的(``silent_long`` 假)先不报,等 :data:`OFFLINE_ALERT_S` 秒(W72:WiFi 闪断
        不叫人);状态过期才发现的已经静默很久了,马上报。"""
        if m.offline:
            return
        m.offline = True
        m.up_since = None
        m.offline_since, m.offline_running, m.offline_told = self._now(), m.running, False
        # 掉线期间的事看不见:回来之后重新从它报的状态认起。跌倒的记忆也清掉(狗可能被扶起、重启)。
        # 急停的记忆留着(W72):回来那一份松开了,挂着的那条在那一份上解决;还按着再报一次。
        m.estop_recheck = m.estop
        m.loc_lost_running = m.fallen = False
        m.loc_since = m.loc_idle_since = None              # 掉线不计(loc_bad 留着:回来好了照样解决)
        m.nogo_clear_since = None                          # 外审 R5:掉线那段不算「连着离开」
        if silent_long:
            self._offline_alert(rid, m)

    def _offline_alert(self, rid: str, m: _Mem) -> None:
        kind = "robot_offline" if m.offline_running else "robot_offline_idle"
        since = m.offline_since if m.offline_since is not None else self._now()
        try:
            if m.online_since is not None and since - m.online_since < OFFLINE_REARM_MS \
                    and self.desk.has_open(rid, kind):
                log.info("%s 回来不到 %d s 又掉线:算同一次,不另起告警", rid,
                         OFFLINE_REARM_MS // 1000)
            elif kind == "robot_offline":
                self.desk.raise_alert(kind=kind, robot=rid, title="机器人已离线(跑着任务)",
                                      detail=f"最后正在运行 {m.started};连回来稳定在线后自动解除")
            else:
                self.desk.raise_alert(kind=kind, robot=rid, title="机器人已离线",
                                      detail="连回来稳定在线后自动解除")
        except Exception:
            log.exception("%s 掉线报不出去,下一拍再报", rid)
            return
        m.offline_told = True

    def _blip_back(self, rid: str, m: _Mem) -> None:
        """W72:掉线没到报警的时候就回来了 —— 只记一笔已解决的记录(不推送、不要人处理)。已经挂着
        一条离线告警(闪来闪去)就不另记,那条照常等稳定在线后解决。"""
        if m.offline_told or m.offline_since is None:
            m.offline_since = None
            return
        kind = "robot_offline" if m.offline_running else "robot_offline_idle"
        secs = max(0, (self._now() - m.offline_since) // 1000)
        m.offline_since = None
        try:
            if self.desk.has_open(rid, kind):
                return
            self.desk.raise_alert(kind=kind, robot=rid,
                                  title=f"断联 {secs} 秒后恢复"
                                        + ("(跑着任务)" if m.offline_running else ""),
                                  detail="短暂断联,已自动恢复,只做记录", record="site:back_soon")
        except Exception:
            log.exception("%s 短暂断联记不下来", rid)

    # ------------------------------------------------------------ 点位没到(W72)

    def _waypoint_missed(self, rid: str, d: dict) -> None:
        """点位没到:机器人跳过它接着巡,只记一笔;同一个点连着 :data:`WAYPOINT_MISS_RUNS` 趟没到
        才报 P1
        (用户 11-03:恢复了的不要人处理;一直到不了多半是路被堵死了)。同一趟里重复报只算一趟。
        站点重启从头数。"""
        name = str(d.get("name", "?"))
        note = str(d.get("note", ""))
        # 导航 V1 第 5 节:代理给了认得的原因码 → 先写「怎么回事」,建议按码写
        code = fail_code(d.get("code"))
        info = FAIL_CODES[code] if code else None
        head = f"{info.zh}:{note}" if info and note else info.zh if info else note
        ctx = {"code": code} if code else None
        if code == "start_blocked" or "start_blocked" in note:
            # 易用性 37 复测第五轮:机器人自己站的地方被挡,这一趟后面的点全都秒失败 —— 不是点的问题,
            # 不按点数趟(不然每个点各升一条 P1);同一趟只记一笔(回待命点失败另有 run_abort)
            task = str(d.get("task_id") or "")
            seen = self._m(rid).start_blocked
            if task and task in seen:
                log.info("%s 起点被挡,点位 %s 也没到(这一趟已记过)", rid, name)
                return
            if task:
                if len(seen) > 64:
                    seen.clear()
                seen.add(task)
            self.desk.raise_alert(kind="waypoint_skipped", robot=rid,
                                  title=f"点位 {name} 未到达,已跳过",
                                  detail=(head + ";" if head else "") + "巡逻继续,只做记录",
                                  context=ctx, record="site:skipped")
            return
        runs = self._m(rid).wp_miss.setdefault(name, set())
        runs.add(str(d.get("task_id") or f"?{self._now()}"))
        if len(runs) >= WAYPOINT_MISS_RUNS:
            act = info.action_zh if info else "到场看看,或者改路线"
            self.desk.raise_alert(kind="stuck", robot=rid,
                                  title=f"点位 {name} 连续 {len(runs)} 趟未到达:路可能被堵住了",
                                  detail=(head + ";" if head else "") + act + ";到达一次后自动解除",
                                  context=ctx)
        else:
            self.desk.raise_alert(kind="waypoint_skipped", robot=rid,
                                  title=f"点位 {name} 未到达,已跳过",
                                  detail=(head + ";" if head else "") + "巡逻继续,只做记录",
                                  context=ctx, record="site:skipped")

    def _waypoint_reached(self, rid: str, name: str) -> None:
        m = self._m(rid)
        if m.wp_miss.pop(name, None) is None:
            return
        if not any(len(r) >= WAYPOINT_MISS_RUNS for r in m.wp_miss.values()):
            self.desk.resolve_all(rid, "stuck", who="site:reached")

    # ------------------------------------------------------------ 事件

    def on_event(self, rid: str, e: Event) -> None:
        d = e.data if isinstance(e.data, dict) else {}
        tid = d.get("task_id", "")
        if e.kind == "task_done":
            if not _teleop(tid):                         # 第 11 轮 W10-04:遥控结束不报「已完成」
                self.desk.raise_alert(kind="run_done", robot=rid, title=f"已完成:{tid}")
            if str(tid).startswith(STANDBY_PREFIX):
                # 用户 11-27:后来回到待命点(原点)了,「未返回待命点」自己关
                self.desk.resolve_all(rid, "standby_failed", who="site:standby_reached")
            elif not _teleop(tid):
                # 易用性 37 用户 11-27 轮 P2-3:后来又跑完了别的任务(值守的一圈、临时巡逻)—— 已经不是
                # 「停在原地等」了,也关(以前一直挂着,机器人页的卡片也一直在)
                self.desk.resolve_all(rid, "standby_failed", who="site:moved_on")
        elif e.kind == "payload_button":
            self._payload_button(rid, str(d.get("button", "")))
        elif e.kind == "task_failed":
            reason = str(d.get("reason", ""))
            # 站点自己派的回待命点那一趟(回程巡检)失败,狗停在半路;标题别说「整趟中止」
            # (W00c6b 内审)。
            back = str(tid).startswith(STANDBY_PREFIX)
            pre = _preflight(reason)
            if pre is not None:
                # 网页易用性第 1 轮 P0-01:出发前就被拒,狗没动。没标原点时电量那一项也跟着失败
                # (算不出出发线),只认「电量」二字会报成 P1「电量不足」,把人往错的方向支。
                item, title, act = pre
                self.desk.raise_alert(kind="preflight_refused", robot=rid,
                                      title=f"出发前检查未通过:{title}",
                                      detail=f"{act};原文:{reason}"[:400],
                                      context={"check": item})
            elif str(tid).startswith(HOME_TASK_PREFIX):
                # 第十六轮 P2:回原点那一趟(撤防收队、手动叫回)没成 —— 机器人在原地等,不是巡逻中止:
                # P2「回原点失败」(以前 P1「回待命点失败,停在半路」还升级推送,
                # 其实一步没动、去的是原点)
                blocked = "goal_blocked" in reason or "终点在障碍" in reason
                # 用户 11-27(新人易用性报告 A):写出口 —— 先回待命点,再重标原点(原点是机器人站着标的,
                # 布置页挪不了)
                why = ("原点离墙、障碍或禁行区太近,机器人规划不出到那里的路:现在先点「回待命点」;"
                       "再把机器人开到开阔处(离墙 1 m 左右),重新标原点"
                       if blocked else "看详情里的原因;机器人停在原地等")
                self.desk.raise_alert(kind="standby_failed", robot=rid, title="回原点失败",
                                      detail=f"{why};原文:{reason}"[:400],
                                      context={"after": str(tid)})
            elif _hit(reason, BATTERY_WORDS):
                self.desk.raise_alert(kind="battery_abort", robot=rid,
                                      title="电量不足,回待命点停在半路" if back
                                      else "电量不足,整趟中止", detail=reason)
            else:
                # 人点的中止是 task_aborted,不报;失败(引擎自己收的尾)一律报,认不出原因也报。
                # 导航 V1 第 5 节:带了认得的原因码,附上处理建议
                code = fail_code(d.get("code"))
                if code:
                    reason = f"{reason};{FAIL_CODES[code].action_zh}" if reason \
                        else f"{FAIL_CODES[code].zh};{FAIL_CODES[code].action_zh}"
                self.desk.raise_alert(kind="run_abort", robot=rid,
                                      title="回待命点失败,停在半路" if back else "整趟中止了",
                                      detail=reason, context={"code": code} if code else None)
        elif e.kind in ("release_install_failed", "release_activate_failed",
                        "release_rollback_failed"):
            what = {"release_install_failed": "装版本", "release_activate_failed": "切版本",
                    "release_rollback_failed": "退版本"}[e.kind]
            self.desk.raise_alert(kind="release_failed", robot=rid,
                                  title=f"{what}失败:{d.get('name', '')}",
                                  detail=str(d.get("reason", ""))[:300])
        elif e.kind == "release_committed":
            # 用户 11-27:这台后来装好、切好新版本(开机守卫坐实了),之前那条「装 / 切版本失败」自己关
            self.desk.resolve_all(rid, "release_failed", who="site:release_committed")
        elif e.kind == "release_rolled_back" and d.get("no_fallback"):
            # 上一版是老服务那一代,退不回去,开机守卫把狗留在了新版(W00c5e 内部评审)。
            self.desk.raise_alert(kind="release_failed", robot=rid,
                                  title=f"新版 {d.get('from', '?')} 一直未坐实,上一版无法回退,"
                                        "机器人留在新版",
                                  detail=f"开机守卫数了 {d.get('attempts', '?')} 次;"
                                         "看机器人到站点的"
                                         "网络、证书、站点地址")
        elif e.kind == "release_rolled_back":
            # 新版起不来,狗上的开机守卫退回了上一版(W00c5d 第三部分内部评审)。
            self.desk.raise_alert(kind="release_failed", robot=rid,
                                  title=f"新版 {d.get('from', '?')} 起不来,机器人自己退回了 "
                                        f"{d.get('to', '?')}",
                                  detail=f"开机守卫数了 {d.get('attempts', '?')} 次")
        elif e.kind in ("rtk_disagree", "rtk_gave_up", "rtk_base_moved"):
            # W09e:RTK 核对定位器
            gap = d.get("gap_m")
            title = {"rtk_disagree": f"RTK 说定位差 {gap} m:定位器不可信,在按 RTK 重定位",
                     "rtk_gave_up": f"按 RTK 请了 {d.get('relocs', '?')} 次还不匹配:交给人看"
                                    "(RTK 假固定,还是定位器错了)",
                     "rtk_base_moved": f"基站坐标跟建图时差 {d.get('moved_m')} m:不再拿 RTK 核对"
                                       ",基站要用固定坐标、或者重新建图配准"}[e.kind]
            self.desk.raise_alert(kind="rtk", robot=rid, title=title,
                                  detail=f"图 {d.get('map_id', '?')}:{d.get('map_version', '?')}",
                                  context={"event": e.kind})
            if e.kind != "rtk_base_moved":
                self._m(rid).rtk_alerted = True
        elif e.kind == "inside_nogo":
            # W10:狗在禁行区里 —— 原地停了,不自己往外走
            m = self._m(rid)
            m.nogo, m.nogo_clear_since = True, None
            zone = d.get("label") or d.get("zone", "?")
            self.desk.raise_alert(kind="nogo", robot=rid,
                                  title=f"机器人在禁行区「{zone}」里,原地停着等人",
                                  detail=f"位置 ({d.get('x', '?')}, {d.get('y', '?')}),图 "
                                         f"{d.get('map_id', '?')}:{d.get('map_version', '?')};"
                                         "人到场把它挪出来(遥控),或者核对区域、定位;"
                                         "机器人离开禁行区、或者区域删了生效以后,此条自动解除")
        elif e.kind == "loc_not_found":
            # W68(用户 11-02):机器人开机自己找位置没找到(不在图上 / 几处像)—— 马上报,不等
            # 空闲丢定位的两分钟、开机宽限;同一条(定位好了照样自己解决),同一回不重复报。
            m = self._m(rid)
            if not self.desk.has_open(rid, "loc_lost_idle"):
                what = ("位置偏差过大,可能不在地图上" if d.get("cause") == "off_map"
                        else "几处相似,无法确定位置")
                self.desk.raise_alert(
                    kind="loc_lost_idle", robot=rid, title=f"机器人未找到自身位置:{what}",
                    detail=f"{str(d.get('reason', ''))[:200]}。到场设位置(手机单机器人页"
                           "「设位置」);定位恢复后此条自动解除")
            m.loc_idle_p2 = m.loc_bad = True
        elif e.kind == "map_integrity_failed":
            # W09g:狗起来时正在用的图校验不过 —— 没载、不宣告能自主(不退回命令行的图)。
            which = f"{d.get('map_id', '?')}:{d.get('version', '?')}"
            reason = str(d.get("reason", ""))
            if "需要重建" in reason:                     # W68 之前建的图(W70:图没坏,不说「已损坏」)
                title = f"机器人上正在用的图需要重建:{which},不能自主"
                fix = "用当前版本重新建图,或者下发一张新建的图"
            else:
                title = f"机器人上正在用的图已损坏:{which},不能自主"
                fix = "重新下发此版本(同一版也会重新下载、逐个核对)"
            self.desk.raise_alert(kind="map_integrity", robot=rid, title=title,
                                  detail=f"{reason[:240]};{fix}")
        elif e.kind == "map_activated":
            # W70(用户 11-03 现场):换图成功了,之前的换图失败、图坏了/要重建那两条解决
            for kind in ("map_failed", "map_integrity"):
                try:
                    self.desk.resolve_all(rid, kind, who="site:map_activated")
                except Exception:
                    log.exception("%s 换图成功了,%s 那条解决不了", rid, kind)
            # 对账 S6:换了图,定位器要人在新图上给初始位置 —— 空闲丢定位宽限一阵
            m = self._m(rid)
            m.loc_quiet_until = max(m.loc_quiet_until, self._now() + LOC_IDLE_BOOT_S * 1000)
        elif e.kind in ("map_activate_failed", "map_build_failed"):
            what = "换图" if e.kind == "map_activate_failed" else "重建"
            which = f"{d.get('map_id', '?')}:{d.get('version', '?')}"
            self.desk.raise_alert(kind="map_failed", robot=rid, title=f"{what}失败:{which}",
                                  detail=str(d.get("reason", ""))[:300])
        elif e.kind == "agent_args_skipped":
            # W32(决策 47):/etc/nexwar/env 的 NEXWAR_AGENT_ARGS 里有这一版不认识的参数(多半是
            # 退回了老版、参数是新版加的):代理跳过照起,但那几项设置没生效
            args = "、".join(str(a) for a in d.get("args", [])[:10])
            self.desk.raise_alert(kind="agent_args_skipped", robot=rid,
                                  title="机器人上的代理有几个启动参数此版本不认识,跳过了",
                                  detail=f"代理 {d.get('version', '?')} 跳过:{args}"[:300]
                                         + ";多半是退回了老版本,这几项设置未生效")
        elif e.kind == "force_bump":
            # W26(决策 52):狗被撞、被推、被踢了一下(没倒);任务照跑。翻倒、抱起来按能力对账(force.py)
            g = d.get("shock_g", "?")
            self.desk.raise_alert(kind="force_bump", robot=rid, title=f"机器人受到撞击({g} g)",
                                  detail="受力异常但未倒,任务照常执行;位置看告警现场,录像看此时刻前后"
                                         "(门槛未在真机器人上标定前误报会多)")
        elif e.kind == "force_config_bad":
            self.desk.raise_alert(kind="force_config_bad", robot=rid,
                                  title="机器人上的受力门槛文件读不懂,用的是缺省门槛",
                                  detail=f"/etc/nexwar/force.json:{str(d.get('reason', ''))[:250]}")
        elif e.kind == "board_thermal" and d.get("level") in ("warn", "shed", "critical"):
            # W46(决策 74):上装主控板过热。警戒、降负载给管理员(P2);
            # 危急机器人自己结束这一趟回原点,出 P1
            stopped = "、".join(str(f) for f in d.get("fans_stopped", [])[:5])
            detail = str(d.get("reason", ""))[:200] + (f";停转的风扇:{stopped}" if stopped else "")
            lvl = d.get("level")
            if lvl == "critical":
                self.desk.raise_alert(kind="board_overheat", robot=rid,
                                      title="机器人上装严重过热,结束本次任务、回去了",
                                      detail=detail + ";看风扇、进风口,凉下来之前不接新的巡逻")
            else:
                self.desk.raise_alert(
                    kind="board_hot", robot=rid,
                    title="机器人上装过热,已降负载(停热像录像、暂停上传)" if lvl == "shed"
                    else "机器人上装温度偏高",
                    detail=detail + ";巡逻照常进行,今天之内检查风扇、进风口")
        elif e.kind == "board_thermal" and d.get("level") == "ok":
            # W72:凉下来了,「温度偏高 / 降负载」只留记录;「严重过热」(机器人结束了任务回去)
            # 多半是风扇坏了、进风口堵了,人去看过再关
            self.desk.resolve_all(rid, "board_hot", who="site:board_ok")
        elif e.kind == "thermal_hot":
            # 1.1-6:热像量到起火线 → P1(保安的「起火、过热」);高温线 → P2。人看过画面再关
            c, lvl = d.get("max_c", "?"), d.get("level")
            if lvl == "fire":
                self.desk.raise_alert(
                    kind="thermal_fire", robot=rid, title=f"热像发现疑似起火({c} °C)",
                    detail=f"热像最高温度 {c} °C,过了起火线 {d.get('fire_c', '?')} °C;"
                           "马上看热像画面,真起火按消防流程报警、叫人,不要等机器人",
                    context={"max_c": c, "fire_c": d.get("fire_c")})
            else:
                self.desk.raise_alert(
                    kind="thermal_overheat", robot=rid, title=f"热像发现高温点({c} °C)",
                    detail=f"热像最高温度 {c} °C,过了高温线 {d.get('hot_c', '?')} °C;看热像画面,"
                           "派人去看是什么在发热(电箱、机器、明火)",
                    context={"max_c": c, "hot_c": d.get("hot_c")})
        elif e.kind == "thermal_normal":
            # 1.1-6:温度降回去了 —— 不自己关(起火、过热要人看过),现场记一笔
            for kind in ("thermal_fire", "thermal_overheat"):
                self.desk.amend_open(rid, kind, context={"cooled_c": d.get("max_c"),
                                                         "peak_c": d.get("peak_c"),
                                                         "cooled_ms": self._now()})
        elif e.kind == "thermometry_failed":
            self.desk.raise_alert(kind="thermometry_failed", robot=rid,
                                  title="热像量不了温度,看不出起火、过热",
                                  detail=f"{str(d.get('reason', ''))[:200]};"
                                         "看热像网页上的全画面测温规则、账号口令(跟录像那一路同一套)")
        elif e.kind == "thermometry_ok":
            self.desk.resolve_all(rid, "thermometry_failed", who="site:thermometry_ok")
        elif e.kind == "thermal_lens_clear":
            self.desk.resolve_all(rid, "lens_blocked", who="site:lens_clear")      # W72
        elif e.kind == "recording_ok":
            # W72:这一路录回来了;几路都录回来了「录像中断」才解决
            m = self._m(rid)
            m.rec_failed.discard(str(d.get("camera", "?")))
            if not m.rec_failed:
                self.desk.resolve_all(rid, "recording_failed", who="site:recording_ok")
        elif e.kind == "thermal_lens_blocked":
            # W46:热像镜头被雨水、脏东西挡住,夜里找人、看起火就瞎了一半
            self.desk.raise_alert(kind="lens_blocked", robot=rid,
                                  title="热像镜头可能被挡住了(雨水、脏东西)",
                                  detail="热像画面糊成一片好几分钟了;雨停了会自己好,不好就去擦镜头"
                                         f"(细节 {d.get('detail', '?')},"
                                         f"平时 {d.get('baseline', '?')})")
        elif e.kind == "recording_failed":
            # W18:这一路录像断了(相机不通、盘写不进),狗每 10 s 重试;录回来报 recording_ok
            self._m(rid).rec_failed.add(str(d.get("camera", "?")))
            self.desk.raise_alert(kind="recording_failed", robot=rid,
                                  title=f"{d.get('camera', '?')} 录像中断",
                                  detail=str(d.get("reason", ""))[:300])
        elif e.kind == "recording_dropped":
            why = "机器人的盘紧" if d.get("reason") == "disk" else "攒满配额"
            # W18:断网太久,狗上攒的录像超了配额(或盘紧),删了最旧的几段 —— 那几段站点上没有
            self.desk.raise_alert(kind="recording_dropped", robot=rid,
                                  title=f"机器人上的录像未上传到站点,删了 {d.get('count', '?')} 段",
                                  detail=f"从 {d.get('oldest', '?')} 起;"
                                         f"{why}:WiFi 已断开太久,或者站点无法接收")
        elif e.kind == "archive_write_failed":
            # 盘满、只读重挂(W00c6a):那一趟照跑,但照片、记录没存下 —— 证据缺了,多半是盘满或盘坏了。
            self.desk.raise_alert(kind="archive_failed", robot=rid,
                                  title=f"机器人上本次任务的记录无法写入:{tid}",
                                  detail=str(d.get("reason", ""))[:300])
        elif e.kind == "patrol_waypoint" and d.get("ok") is False \
                and str(d.get("note", "")).startswith("照片无法保存"):
            # 到了、只是照片存不下(W00c6a 内审):不是「没到」;跟「记录写不进去」并成一类,
            # 不每个点刷一条。
            self.desk.raise_alert(kind="archive_failed", robot=rid,
                                  title=f"点位 {d.get('name', '?')} 的照片无法保存",
                                  detail=str(d.get("note", "")))
        elif e.kind == "patrol_waypoint" and d.get("ok") is False:
            self._waypoint_missed(rid, d)
        elif e.kind == "patrol_waypoint" and d.get("ok") is True:
            self._waypoint_reached(rid, str(d.get("name", "?")))
        elif e.kind == "deter" and d.get("ended") in ("failed", "done"):
            # POC 11-05:话术没放出来(竞品主控连不上、ssh 失败)保安要知道;下一段放完了就解决
            if d["ended"] == "failed":
                self.desk.raise_alert(kind="deter_failed", robot=rid, title="喊话没放出来",
                                      detail=str(d.get("reason") or "")[:200])
            elif self.desk.has_open(rid, "deter_failed"):
                self.desk.resolve_all(rid, "deter_failed", who="site:deter_ok")
        elif e.kind == "robot_fault":
            try:
                faults = parse_fault_event_data(d)
            except ContractError as exc:
                log.warning("%s 的 robot_fault 形状不对,不判: %s", rid, exc)
                return
            m = self._m(rid)
            text = "; ".join(f"[{f.code}] {f.text}" for f in faults)
            fallen = _hit(text, FALLEN_WORDS)
            if fallen and not m.fallen:
                self.desk.raise_alert(kind="fallen", robot=rid, title="机器人跌倒", detail=text)
            m.fallen = fallen
            # 先记下全集(事件已经落库,重投会被去重跳过:告警这一下没成,只能靠每拍对账补)
            self._payload[rid] = frozenset(f.code for f in faults if f.code.startswith("payload_"))
            self._payload_text[rid] = {f.code: f.text for f in faults
                                       if f.code.startswith("payload_")}
            try:
                self._payload_faults(rid, self._payload[rid])
            except Exception:
                log.exception("%s 的上装告警这一下没办成,下一拍对账再来", rid)

    def _load_payload(self) -> None:
        """站点起来:每台狗最近一条 ``robot_fault``(按站点收到的时刻)里的上装故障。"""
        db = getattr(self.desk, "db", None)
        if db is None:
            self._payload_loaded = True
            return
        rows = db.query(
            "SELECT e.robot_id, e.data FROM events e WHERE e.kind='robot_fault' AND e.rowid = ("
            "SELECT x.rowid FROM events x WHERE x.kind='robot_fault' AND x.robot_id=e.robot_id "
            "ORDER BY x.received_at DESC, x.rowid DESC LIMIT 1)")
        for r in rows:
            if r["robot_id"] in self._payload:
                continue                    # 起来之后已经收到更新的了
            try:
                faults = parse_fault_event_data(json.loads(r["data"]))
            except (ContractError, ValueError):
                continue
            self._payload[r["robot_id"]] = frozenset(
                f.code for f in faults if f.code.startswith("payload_"))
            self._payload_text[r["robot_id"]] = {f.code: f.text for f in faults
                                                 if f.code.startswith("payload_")}
        self._payload_loaded = True

    def reconcile_payload(self) -> None:
        """按每台狗最近的上装故障全集对账告警(W21 复查)。一台没成不挡别的台,下一拍再来。"""
        if not self._payload_loaded:
            try:
                self._load_payload()
            except Exception:
                log.exception("读不回各机器人最近的上装故障,下一拍再读")
                return
        for rid, codes in list(self._payload.items()):
            try:
                self._payload_faults(rid, codes)
            except Exception:
                log.exception("%s 的上装告警对账没成,下一拍再来", rid)

    def _payload_faults(self, rid: str, present: frozenset[str]) -> None:
        """上装关不上、状态不明(W21 复查,狗报 ``payload_<哪一路>``)。
        **告警簿说了算**(同 W19 摄像头):
        这一路在故障里、簿子里还没挂着就报;不在了就解决 —— 重复上报不重复报,站点重启后也对得上。
        ``robot_fault`` 是整个集合(变了才发、代理起来先发一次全集),所以没出现就是好了。"""
        texts = self._payload_text.get(rid, {})
        for out, name in PAYLOAD_OUTPUTS.items():
            kind = f"payload_{out}"
            said = texts.get(kind, "")
            if kind in present:
                if not self.desk.has_open(rid, kind):
                    self.desk.raise_alert(
                        kind=kind, robot=rid, title=f"上装{name}无法关闭或状态不明",
                        detail=f"{said[:160]}(查网线、竞品主控开着没有)" if "竞品主控" in said
                        else ("继电器板未确认(串口、板子供电?);机器人上在接着关。"
                              "去现场看是不是还开着")
                        if out != "siren" else
                        "继电器板未确认,或者喇叭警笛无法播放(声卡、警笛声文件?);去现场看")
            else:
                self.desk.resolve_all(rid, kind, who="site:payload_ok")

    # ------------------------------------------------------------ 遥测

    def on_telemetry(self, rid: str, t: Telemetry) -> None:
        # W09d:按最近一段遥测估(在途不拉偏),2 s 报、1 s 以内重新武装
        if self._skew_of is None:
            self._skew.note(rid, t.stamp, self._now())
            skew = self._skew.skew_s(rid)
        else:
            skew = self._skew_of(rid)
        skew = skew or 0.0
        m = self._m(rid)
        if t.pose is not None:
            m.pose, m.pose_ms = t.pose.to_wire(), self._now()
            if m.nogo:
                self._nogo_check(rid, m, t.pose)
        else:
            m.nogo_clear_since = None                  # 外审 R5:位置断了,从下一个可信位置重新数
        if isinstance(t.loc, dict):
            m.loc_reason = str(t.loc.get("reason") or "")[:200]   # 对账 S6:空闲丢定位的告警带上
        if abs(skew) > SKEW_ALARM_S and not m.skew:
            now = self._now()
            if m.skew_bad_since is None:
                m.skew_bad_since = now
            elif now - m.skew_bad_since >= SKEW_RAISE_AFTER_S * 1000:
                m.skew, m.skew_bad_since = True, None
                # 自己关了还不到 10 分钟又超:重开原来那一条(次数加一),不另起一条
                self.desk.revive(rid, "clock_skew", who="site:clock_ok")
                self.desk.raise_alert(
                    kind="clock_skew", robot=rid, title="机器人的钟不准",
                    detail=f"跟站点差 {skew:+.1f} 秒(机器人该向站点主机对时,见 W09d)")
        elif abs(skew) <= SKEW_CLEAR_S:
            m.skew, m.skew_ok_since, m.skew_bad_since = False, None, None
            if self.desk.has_open(rid, "clock_skew"):         # W70:钟对回来了,那条自己解决
                self.desk.resolve_all(rid, "clock_skew", who="site:clock_ok")
        elif -SKEW_ALARM_S <= skew < 0 and m.skew:
            # W70(11-03 C40221,热点 + 隧道):对时以后估出来一直慢 1–2 s —— 狗慢的估计里含着在途
            # (对时命令路上那段 + 遥测路上那段),到不了 1 s 以内。在报警线以内稳住
            # :data:`SKEW_SLOW_OK_S` 也算对上了。
            now = self._now()
            if m.skew_ok_since is None:
                m.skew_ok_since = now
            elif now - m.skew_ok_since >= SKEW_SLOW_OK_S * 1000:
                m.skew, m.skew_ok_since = False, None
                self.desk.resolve_all(rid, "clock_skew", who="site:clock_ok")
        else:
            m.skew_ok_since = None
            if not m.skew:
                m.skew_bad_since = None            # 在 1–2 s 之间:不算连着超
        if t.storage is not None:
            self._storage(rid, m, t.storage)
        self._wifi_change(rid, m, t)

    def _wifi_change(self, rid: str, m: _Mem, t: Telemetry) -> None:
        """W42 §6:机器人上有人提了换 WiFi(报一次,等有 manage 权限的人确认);改动没了就收掉。"""
        w = wifi_view(t.net)
        ch = w["change"] if w is not None else None
        cid = ch["id"] if ch is not None else ""
        if cid and cid != m.wifi_change:
            note = ("机器人现在无法连接站点,正在试新 WiFi;30 分钟内无人确认就退回"
                    if ch["mode"] == "trial" else "确认了才换")
            self.desk.raise_alert(kind="wifi_change", robot=rid, title="机器人要换 WiFi,等确认",
                                  detail=f"换成「{ch['ssid']}」:{note}")
        elif not cid and m.wifi_change:
            self.desk.resolve_all(rid, "wifi_change", who="system")
        m.wifi_change = cid

    def _nogo_check(self, rid: str, m: _Mem, pose: Any) -> None:
        """「狗在禁行区里」的 P1:狗离开在生效的禁行区够远、连着够久就自己解决(W41)。定位不可信
        (状态里 ``loc_ok`` 假)时报的位置不作数,重新计 —— 推算的位置可能离真位置很远。"""
        if self.nav_zones is None:
            return
        if m.loc_bad or m.offline:
            m.nogo_clear_since = None                  # 复查 N2:掉线期间(迟到的遥测)不计
            return
        from nexwar_contract.zones import distance_to_polygon, point_in_polygon
        try:
            zs = self.nav_zones(pose.map_id, pose.map_version)
            near = min((0.0 if point_in_polygon(pose.x, pose.y, z.polygon)
                        else distance_to_polygon(pose.x, pose.y, z.polygon)
                        for z in zs.nogo()), default=float("inf"))
        except Exception:
            log.exception("%s 查禁行区没成", rid)
            m.nogo_clear_since = None                  # 外审 R5:核不了连续性,重新数
            return
        now = self._now()
        if near < NOGO_CLEAR_M:
            m.nogo_clear_since = None
            return
        if m.nogo_clear_since is None:
            m.nogo_clear_since = now
        if now - m.nogo_clear_since < NOGO_CLEAR_S * 1000:
            return
        try:
            self.desk.resolve_all(rid, "nogo", who="site:left_nogo")
        except Exception:
            log.exception("%s 出了禁行区,P1 解决不了,下一拍再来", rid)
            return
        m.nogo, m.nogo_clear_since = False, None

    def _storage(self, rid: str, m: _Mem, f) -> None:
        """狗的发件箱(W00c5d,决策 8):盘到 80%、证据积压半小时,各报一次;回落之后才重新武装。"""
        if f.disk_used_ratio >= WARN_RATIO and not m.disk80:
            m.disk80 = True
            # W6-09:跟诊断页(机器人设备「存储盘」)、首页提醒同一个说法、同一条线
            title = "机器人存储空间不足"
            detail = (f"存录像和巡逻记录的盘已用 {f.disk_used_ratio:.0%};"
                      "到 90% 机器人就不接新的巡逻(没传完的不删)")
            # 第 9 轮 W9-09:站点重启后又报一条,旧说法那条(「发件箱所在的盘即将写满」)还开着 ——
            # 还开着的就改成新说法接着用,多出来的旧条关掉
            olds = sorted((a for a in self.desk.book.open()
                           if a.robot == rid and a.kind == "disk_80"), key=lambda a: a.first_ms)
            if olds:
                self.desk.amend(olds[-1].key, title=title, detail=detail)
                for a in olds[:-1]:
                    self.desk.resolve(a.key, who="site:storage_merged")
            else:
                self.desk.raise_alert(kind="disk_80", robot=rid, title=title, detail=detail)
        elif f.disk_used_ratio < DISK_CLEAR_RATIO:
            if m.disk80 or any(a.robot == rid and a.kind == "disk_80"
                               for a in self.desk.book.open()):
                # 第 9 轮 W9-09:清出空间了,报警自己关掉(以前一直挂着要人手动关)
                self.desk.resolve_all(rid, "disk_80", who="site:storage_ok")
            m.disk80 = False
        oldest = f.oldest_backlog_s or 0
        if oldest >= BACKLOG_ALARM_S and not m.backlog:
            m.backlog = True
            self.desk.raise_alert(
                kind="upload_backlog", robot=rid, title="机器人上的证据半小时未上传",
                detail=f"积压 {f.backlog_files} 个文件、{f.backlog_bytes // 1024} KB,"
                       f"最老的等了 {oldest // 60} 分钟")
        elif oldest < BACKLOG_CLEAR_S:
            if m.backlog or self.desk.has_open(rid, "upload_backlog"):
                # 用户 11-27:积压传上来了,那条自己关(站点重启后库里挂着的也关)
                self.desk.resolve_all(rid, "upload_backlog", who="site:upload_caught_up")
            m.backlog = False

    # ------------------------------------------------------------ 站点自己

    def on_schedule_outcome(self, entry_id: str, robot_id: str | None, outcome: str,
                            note: str) -> None:
        """排程这一轮没按时跑(W00c6c)。执行器一轮只说一次,这里按去向定告警。

        同一只狗(或站点)同一个 kind 的告警会合成一条(告警簿的规矩):标题把合进来的**每一条排程**
        都列上(内审:以前标题只剩最后那条,前面没跑的那条从告警里消失);详情是最近那条的原因。"""
        if outcome in ("late_started", "late_gave_up"):
            # 第 11 轮 W11-05:按实际写一种(以前「补跑了 / 已改报错过」)
            self._stop_waiting(entry_id, f"{robot_id} 补跑了" if outcome == "late_started"
                               and robot_id else "补跑了" if outcome == "late_started"
                               else "等不到机器人，改报错过")
        hit = _SCHEDULE_ALERTS.get(outcome)
        if hit is None:
            return
        kind, what = hit
        robot = robot_id or SITE
        prev = self.desk.absorbing(robot, kind)
        ids = list(self._sched_entries.get(prev.key, ())) if prev is not None else []
        if entry_id not in ids:
            ids.append(entry_id)
        # 第 10 轮 W9-02:名字带「」,后面不加空格(以前「排程「补跑测试」 在等机器人」)
        title = f"排程{self._sched_names(ids)}{_SCHEDULE_TITLE[kind]}:{what}"
        if kind == "schedule_blocked":
            # 第 12 轮 W12-03:写真原因(只许手动派 / 要人现场监护),「无法派单」不说两遍;
            # 同一原因一星期内报过就不再每晚报一条(人要做的是改设置,不是每晚再看一遍)
            why = "只许手动派" if "只许手动派" in note else "要人现场监护"
            title = f"排程{self._sched_names(ids)}派不了：{robot_id + ' ' if robot_id else ''}{why}"
            week = self._now() - 7 * 86_400_000
            if any(a.kind == kind and a.robot == robot and a.title == title
                   and a.last_ms >= week for a in self.desk.book.all()):
                return
        a = self.desk.raise_alert(kind=kind, robot=robot, title=title,
                                  # 第 10 轮 W9-10:「demo-night：A 站点设成…」用全角冒号
                                  detail=f"{self._sched_name(entry_id)}：{note}"[:300])
        self._sched_entries[a.key] = ids
        while len(self._sched_entries) > 200:            # 只为合并标题记着,老的放掉
            self._sched_entries.pop(next(iter(self._sched_entries)))

    def _sched_name(self, entry_id: str) -> str:
        from nexwar_site.names import schedule_name
        return schedule_name(getattr(self.desk, "db", None), entry_id)

    def _sched_names(self, ids: list[str]) -> str:
        """「夜巡」、「补跑测试」(第 9 轮 W9-01:写显示名,没起名写编号)。"""
        return "、".join(f"「{self._sched_name(i)}」" for i in ids[:5]) + (
            f" 等 {len(ids)} 条" if len(ids) > 5 else "")

    def _stop_waiting(self, entry_id: str, note: str) -> None:
        """第 9 轮 W9-02:这条排程补跑起来了(或放弃了),「在等机器人」那条里去掉它;没别的了就关掉。"""
        for a in self.desk.book.open():
            if a.kind != "schedule_waiting":
                continue
            ids = self._sched_entries.get(a.key)
            if ids is None:                               # 站点重启过:按标题认
                if f"「{self._sched_name(entry_id)}」" not in a.title:
                    continue
                ids = [entry_id]
            if entry_id not in ids:
                continue
            ids = [i for i in ids if i != entry_id]
            if ids:
                self._sched_entries[a.key] = ids
                self.desk.amend(a.key, title=(
                    f"排程{self._sched_names(ids)}{_SCHEDULE_TITLE['schedule_waiting']}:"
                    f"{_SCHEDULE_ALERTS['late_waiting'][1]}"))
            else:
                self._sched_entries.pop(a.key, None)
                self.desk.resolve(a.key, who="site:schedule", note=note)

    def on_incident(self, row: dict) -> str | None:
        """一条入侵有了去向(W16):派出去了、并进已出动的,说「有入侵、谁去了」(记在那只狗名下);没狗、
        防区没映射、派失败,说「有入侵、没狗去」(记在站点名下)。都是 P1:要人动身。同一只狗(或站点)
        同一个 kind 合成一条,标题列上合进来的每个防区(同排程)。"""
        zone = str(row.get("zone") or "?")
        outcome = row.get("outcome")
        if outcome in ("dispatched", "merged") and row.get("robot_id") and row.get("verify"):
            # 1.1-3:报警器报的、设备勾了「先核实」:先报 P2「去核实」,机器人看见人才是 P1
            kind, robot = "intrusion_verifying", str(row["robot_id"])
            what = f"{robot} 去核实"
        elif outcome in ("dispatched", "merged") and row.get("robot_id"):
            kind, robot = "intrusion", str(row["robot_id"])
            what = f"{robot} 已出动去 {row.get('intercept') or '拦截点'}"
            if self.weather is not None and self.weather.storm():
                what += "(雷暴中出动)"                     # W29:雷暴照派,写明
        elif outcome in ("no_robot", "unmapped", "dispatch_failed", "merged"):
            kind, robot = "intrusion_unanswered", SITE
            what = {"no_robot": "没有能派的机器人", "unmapped": "此防区未设置机器人去的拦截点",
                    "dispatch_failed": "派了,机器人未接收"}.get(str(outcome), "无机器人去")
        else:
            return
        prev = self.desk.absorbing(robot, kind)
        zones = list(self._incident_zones.get(prev.key, ())) if prev is not None else []
        if zone not in zones:
            zones.append(zone)
        names = "、".join(zones[:5]) + (f" 等 {len(zones)} 个防区" if len(zones) > 5 else "")
        title = (f"防区 {names} 有入侵:{what}" if kind == "intrusion"
                 else f"防区 {names} 报警器报警:{what}" if kind == "intrusion_verifying"
                 else f"防区 {names} 有入侵,无机器人去:{what}")
        # 给保安看的说明(演示站点实测记下):谁报的、怎么回事,不写事件源编号、事件类型这些技术用语
        src = str(row.get("source") or "?")
        who = f"摄像头 {src[5:]}" if src.startswith("cctv-") else src
        detail = f"{who} 报的;{what}"
        ctx: dict = {"zone": zone}
        if row.get("intercept_pose"):
            ctx["intercept"] = row["intercept_pose"]
        if kind in ("intrusion", "intrusion_verifying") and row.get("task_id"):
            ctx["task_id"] = row["task_id"]                # 到了拍的照片在这一趟的记录里
        a = self.desk.raise_alert(kind=kind, robot=robot, title=title[:200], detail=detail[:300],
                                  context=ctx)
        self._incident_zones[a.key] = zones
        while len(self._incident_zones) > 200:
            self._incident_zones.pop(next(iter(self._incident_zones)))
        # 外审 1.1 第 2、3 轮 #3 #5:「去核实」合进了哪条告警,报警派遣那头记在这条报警上
        return a.key if kind == "intrusion_verifying" else None

    def on_verdict(self, row: dict) -> None:
        """1.1-3:「去核实」那条有了结论 —— 看见人了(P1 已经由「机器人看见人」报了)、
        到了没看见人,关掉 P2 并写明;没到现场(没核实成)另报 P1「有入侵,无机器人去」叫人。"""
        robot, verdict = str(row.get("robot_id") or ""), row.get("verdict")
        zone = str(row.get("zone") or "?")
        note = {"person": "核实:机器人看见人了,已报 P1「机器人看见人」",
                "clear": "核实:机器人到了现场,没看见人(照片在这一趟的记录里)",
                "unverified": "没核实成:机器人没到现场,已报 P1 叫人"}.get(str(verdict), "")
        why = str(row.get("why") or "")
        if verdict == "unverified" and why:
            note = f"没核实成:{why},已报 P1 叫人"
        if verdict == "unverified":
            self.desk.raise_alert(kind="intrusion_unanswered", robot=SITE,
                                  title=f"防区 {zone} 报警器报警,无机器人去:"
                                        + (f"{why},没核实成" if why else "机器人没到现场,没核实成"),
                                  detail=(f"{robot}:{why}" if why else
                                          f"{robot} 没到 {row.get('intercept') or '查看点'}")[:300],
                                  context={"zone": zone})
        this = int(row.get("id") or 0)
        for a in self.desk.book.open():
            if a.kind != "intrusion_verifying" or a.robot != robot:
                continue
            members = self._members(a.key)
            if members and this not in members:
                continue                                 # 不是这条告警合进来的报警
            # 外审 1.1 #9:这台机器人的「去核实」可能合了好几条报警(同一机器人同一种并成一条)。
            # 还有别的没下结论:先不关,只记一笔;都下了才关;其中有看见人、没核实成的不算误报
            pending, bad = self._verify_group(robot, a.first_ms, this, members)
            if pending:
                self.desk.amend(a.key, context={"verify_note": note})
                continue
            clear = verdict == "clear" and not bad
            self.desk.resolve(a.key, who="site:verify",
                              verdict="false_alarm" if clear else "", note=note)

    def on_verify_moved(self, keys: list[str]) -> None:
        """外审 1.1 第 4 轮 #2:首条派失败,并进来的报警改派别的机器人(或不派了):原来那台的「去核实」
        告警没有报警挂着了就关掉(改派的按新机器人另报一条)。"""
        for k in keys:
            if self._members(k):
                continue
            a = self.desk.book.get(k)
            if a is not None and a.resolved_ms is None:
                self.desk.resolve(k, who="site:verify",
                                  note="这台机器人没接单:报警已改派或不再派,这条作废")

    def _members(self, key: str) -> list[int]:
        """合进这条「去核实」告警的报警(老告警没记的回空)。"""
        db = getattr(self.desk, "db", None)
        if db is None:
            return []
        return [int(r["id"]) for r in db.query("SELECT id FROM incidents WHERE verify_alert=?",
                                                (key,))]

    def _verify_group(self, robot: str, since: int, this: int,
                      members: list[int] | None = None) -> tuple[int, int]:
        """这条告警合进来的「先核实」报警(``members``;老告警没记,按这台机器人从 ``since`` 起的算):
        还没下结论的几条、结论是有人 / 没核实成的几条(不算 ``this`` 这条)。
        站点没有报警事件表(测试)回 (0, 0)。"""
        db = getattr(self.desk, "db", None)
        if db is None:
            return 0, 0
        if not db.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='incidents'"):
            return 0, 0                              # 没有报警事件表(测试):按没有别的算
        if members:
            others = [i for i in members if i != this]
            if not others:
                return 0, 0
            rows = db.query(f"SELECT verdict FROM incidents WHERE id IN "
                            f"({','.join('?' * len(others))})", tuple(others))
            return (sum(1 for r in rows if not r["verdict"]),
                    sum(1 for r in rows if r["verdict"] in ("person", "unverified")))
        q = ("SELECT i.verdict FROM incidents i LEFT JOIN incidents l ON l.id=i.merged_into "
             "WHERE i.verify=1 AND i.id<>? AND i.received_at>=? "
             "AND i.outcome IN ('dispatched', 'merged') AND COALESCE(l.robot_id, i.robot_id)=?")
        rows = db.query(q, (this, since, robot))
        return (sum(1 for r in rows if not r["verdict"]),
                sum(1 for r in rows if r["verdict"] in ("person", "unverified")))

    def on_incident_throttled(self, source: str) -> None:
        """事件源一分钟超了上限被限流(W16):摄像头抽风,或者密钥漏了被人刷。"""
        self.desk.raise_alert(kind="incident_flood", robot=SITE,
                              title=f"事件源 {source} 一分钟内报得太多,超出的不收",
                              detail="看看是摄像头误报成串,还是密钥漏了(nexwar_site source-rotate)")

    def on_feed(self, item: dict) -> None:
        """站点推送流里的一条。只管 ``standby_failed``(自动回待命点没派成,狗停在原地)。"""
        if item.get("kind") != "standby_failed":
            return
        # 第 10 轮 W10-01:说人话(以前「teleop-1 结束后:…」露任务编号);编号放进 context 给工程师查
        after = str(item.get("after", ""))
        what = ("遥控" if after.startswith("teleop-")
                else "巡逻" if after.startswith(("sched-", "adhoc-")) else "上一趟任务")
        self.desk.raise_alert(kind="standby_failed", robot=str(item.get("robot_id", SITE)),
                              title="未返回待命点",
                              detail=f"{what}结束后没能回待命点:{item.get('reason', '')}"[:300],
                              context={"task_id": after} if after else None)

    def on_site_error(self, what: str, error: str) -> None:
        """站点自己的一条协程这一拍没办成(``error`` 非空)。只在由好变坏的那一刻报。"""
        before = self._site_errors.get(what, "")
        self._site_errors[what] = error
        if error and not before and what == "schedule":
            self.desk.raise_alert(kind="schedule_died", robot=SITE, title="排程未完成",
                                  detail=f"到点可能无人起跑:{error}")
