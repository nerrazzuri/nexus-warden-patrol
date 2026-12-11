"""定位来源:本机桥上的定位器(W09a,W08 决定 3、4)。接口跟
:class:`~nexwar_agent.localization.OdomAnchor` 一样(导航桥、设位置、标原点、遥测都按这一套用),另加
异步的 :meth:`BridgeLocalizer.relocalize` 与 :meth:`BridgeLocalizer.reset`。

**不做 I/O**:定位器的报文由本机桥(``locbridge.py``)喂进来(``on_connect``、``on_pose``、
``on_state``、``on_disconnect``),里程由导航桥每拍喂(``update``);要问定位器的(换先验、重定位)
经 ``link.request``。

能不能信(按下面的顺序,第一条不满足的就是原因):

1. 定位器连着(握过手);
2. 当前这张图的先验它换好了(``set_prior`` 回了 ok);
3. 它自己没说 ``initializing``/``lost``;没在重定位(收下了、还没出那一帧);
4. 最近一帧在当前这张图上;
5. 没在跳变之后的稳定期里(跳变:它自己报 ``jump``、重定位完、连上或换图后的第一帧,或者跟里程对
   不上;要连着 :data:`SETTLE_FIXES` 帧对得上才恢复,恢复时把修正量交给引擎 —— 来路、出发点按它挪);
6. 新鲜:这一帧的位置是多久以前的 = 代理收到到现在 + 比平常晚到的 + 定位器自己推算的
   (``meas_age_ms``);:data:`FRESH_S` 内正常;再往后到 :data:`DR_MAX_S`、推算的路不超过
   :data:`DR_MAX_M` 照用(来源 ``dead_reckoning``);里程不新鲜、一拍跳了都不推;
7. σ_xy 不过 :data:`SIGMA_LOST_M`(推算时按走过的路涨)。

**跟里程对不上**(交叉校验):这一帧跟上次跳变以来、:data:`XCHECK_WINDOW_S` 内收到的每一帧比,定位器
的相对位移跟里程的相对位移差超过 :data:`XCHECK_M` + :data:`XCHECK_FRAC` × 这期间里程走过的路 +
:data:`XCHECK_TURN_M_PER_RAD` × 这期间转过的角度(最多 :data:`XCHECK_TURN_MAX_M`),或者朝向差
超过 :data:`XCHECK_YAW_RAD`。按窗口比(不只比相邻两帧):定位器冻住(一直报同一个位置)、慢慢漂走
都抓得住。

**位姿配里程**:定位器的时间戳跟代理的钟不是一个钟,但差是定的 —— 「收到时刻 − 时间戳」比近
:data:`LAG_WINDOW_S` 里最小的那个大多少,这一帧就比平常晚到了多少;配那一刻的里程(代理留着近几秒的
里程)。卡了一下之后一批一起到的,各配各的,不会被当成跳、也不会算错修正量。

两次定位之间的地图位姿 = 最近一帧 ∘(配上的里程)⁻¹ ∘ 此刻的里程。

**稳下来的地方跟锚对不对得上**(W35):交叉校验只看最近几秒 —— 定位器来回跳一阵(每跳一次窗口就清),
最后在错的地方稳住几帧,窗口里全是错的,照样过(2026-10-13 C40221 3d.9:人给偏 2 m 的初值,稳在错
8 m、朝向差 160° 的地方还报 σ 0.1,代理认了;狗一直没动)。所以跳变之后要认之前,拿「锚」按里程推到
现在,再比:锚 = 最近一帧可信的,或者刚收下的那次重定位给的位置(人给的、RTK 给的都算)。离推出来的
位置超过 :data:`ANCHOR_M`(重定位时是 max(它, 3σ);给的朝向不准,这时只比离给的位置多远、里程挪了
多远放宽多远)+ :data:`XCHECK_FRAC` × 这期间走过的路,或者朝向
差超过 :data:`ANCHOR_YAW_RAD`(加里程朝向漂的量)→ 不认,一直说「请重新设位置」,直到它自己回到
对得上的地方、或者有人(或 RTK)再给一次位置。

**没有能核的锚**(对账 S1,2026-10-14):原来「没有锚 / 锚跟这一帧不在同一段里程 / 锚没配上里程」就照旧
认 —— 代理刚重启、里程断过之后定位器再跳一下,稳在哪都认。现在:

- 稳下来那一帧**自己**没配上里程、锚是好的:不认,等下一帧配上了再核(一会儿就好);
- 别的没法比的情况,只有一种照旧认:代理手里**根本没有锚**,而且代理连上定位器以后它**一帧都没跳过**
  (没报 ``jump``、没重定位、没跟里程对不上)—— 这是「定位器一直连续在跟」,代理只是刚起来(W34:代理
  重启不用人重给位置;仿真定位器一连上就有位置)。跳过的记着,断开重连也不清(不然断一下就洗白了),
  到换图或者按锚核过一次才清;
- 其余(跳过 / 重定位过而没有锚、里程断过、锚当时没配上里程)一律「请重新设位置」,跟锚对不上一样卡着,
  等人(或 RTK)给位置。

**严重异常锁存**(详细设计 V0.2.1 §3「FATAL」,nav-localization-impl Phase 1):每一帧先过三条 ——
明确越出地图范围(图的范围 + :attr:`Kinematics.map_margin_m`);同一次连接里、最近
:attr:`Kinematics.window_s` 秒内超出能力上限的位移或转角(不是重定位提交的那一帧:人设位置、自动
重定位把位置挪很远是合法的;收敛期改比离给的位置多远);数值本身坏(契约层拒收,本机桥、定位器
报上来走 :meth:`BridgeLocalizer.on_fatal`)。
任何一条成立 → **锁存**:这一帧和之后的帧都不采用(不当位置、不进交叉校验),一直不可信 —— 后面的帧
再连续、σ 再小、断开重连、代理重启(同一次开机、同一张图)都不解;只有**一次新的重定位**(人给的、
丢定位后自动按最后可信位置请的)收下、按锚核过、稳下来,才由新的这一轮取代(锁存属于旧的那一轮,不是
「清掉」);换图也作废旧的。门槛是**暂定、未标定**的(:data:`PROVISIONAL`),只会让系统更保守
(多拒,不会多信);生产许可按标定状态另拦(Phase 3)。

**定位会话**(V0.2.1 §4,Phase 2):可信只属于一个**已提交的会话**(编号单调、记盘、永不重用;写不进盘
就不开新会话)。代理起来、定位器断开重连、定位器报初始化或丢了(引擎重启)、人或自动重新设位置、换图、
严重异常锁存 —— 当前会话一律作废,之后的帧当**候选**从头稳、按锚核,核过才提交新会话;作废到提交之间
一律不可信(普通导航不许走)。已作废的重定位请求迟到的那一帧(带旧请求号)直接丢掉,不进任何状态。
候选提交(§5 的一部分,:class:`CandidateRules`):帧数和时间一起卡;还要**绝对位置证据** —— 按锚、
带里程核过(锚是同一段里程里可信过的位置 = 接着已验证的会话;锚是给的位置 = 先验,Phase 4 换成有界
搜索 + 独立验证)。只有里程一致(相对运动)不算(T01):代理手里没有锚就不提交,要人给位置。代理重启前
有未解决的严重异常 → 只有人给的位置能开新一轮(§4.4)。

**锚记在盘上**(给了 ``keep``):代理重启以后锚还在 —— 重启前最后可信的位置(或人刚给的)连同那一刻的
里程(运控自己的里程,代理重启不归零)。只拿来**核**,从不当成可信的位置用;同一次开机(``boot_id``)、
同一张图才读回,换图就删。这样「代理重启、这期间定位器跳到了别处」也抓得住,而定位器一直在跟的照样不用人。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nexwar_agent.cycle_log import tick as _cycle_tick
from nexwar_agent.localization import (
    DRIFT_XY_PER_M,
    DRIFT_YAW_PER_M,
    JUMP_M,
    JUMP_YAW_RAD,
    LocEstimate,
    _wrap,
    compose,
    inverse,
)
from nexwar_contract.locbridge import HUMAN_PRIOR_M, Pose, Relocalize, SetPrior, State

log = logging.getLogger(__name__)

#: 这一帧的位置是多久以前的:这么久以内算新鲜(秒)。
FRESH_S = 0.5
#: 拿里程推算多久才算「变差」、自动走限速(W70,11-03 C40221:Super-LIO 的位置偶尔晚到 0.5–0.6 s,
#: 一趟反 U 型限速 4 次、每次 3–6 s)。里程推 1 s 内差不到几厘米。
DEGRADED_DR_S = 1.0
#: 不新鲜之后还能拿里程往前推多久、多远(先到先停,W08 决定 3;定位器自己推算的也算在里面)。
DR_MAX_S = 2.0
DR_MAX_M = 1.0
#: σ_xy 过这条线就不可信(点云匹配正常在 0.3 m 以内;标原点还要 ≤ 0.5 m)。W34:原来是 1.0 —— 2026-10-08
#: C40221 3d.8,杀掉 MOLA 自己重定位时 σ 从 1.5 往下降,还在 1.0 时代理就认了,对导航太松;收到 0.5。
SIGMA_LOST_M = 0.5
#: 可信、但变差了(对账 S6):σ 过这条线,自动走要限速(导航桥 ``hal_nav._vlim``)。正常点云匹配给
#: 0.1 m(ICP 质量 ≥ 0.8);过 0.25 m = 质量掉到 0.77 以下、或刚重定位完还在收敛(定位器的 σ 从给的
#: 初值 30 s 降下来,人给的 0.5 头 15 s 在线上)、或代理拿里程推了 0.7 m 以上。离不可信的线(0.5 m)
#: 还差一半 —— 变差了还能走,只是走慢点,不至于一路快跑到丢了才急停。
SIGMA_DEGRADED_M = 0.25
#: 变差过之后这么久照样算变差(秒):σ 在线上下抖、推算一阵一阵的,速度不跟着一快一慢。
DEGRADED_HOLD_S = 3.0
#: 跳变之后要连着这么多帧前后对得上才恢复。
SETTLE_FIXES = 5
#: 交叉校验(见模块说明)。
XCHECK_M = 0.3
XCHECK_FRAC = 0.2
XCHECK_YAW_RAD = 0.3
XCHECK_WINDOW_S = 5.0
#: 原地转身放宽(2026-10-28 C40221):厂家里程原地转时平移一直报零,机身其实挪了 0.1–0.3 m(转轴不在
#: 机身中心)—— 每转 1 弧度多允许这么多,最多多 :data:`XCHECK_TURN_MAX_M`(转身时真滑 0.6 m 以上
#: 照样抓)。
XCHECK_TURN_M_PER_RAD = 0.1
XCHECK_TURN_MAX_M = 0.5
#: 跳变之后稳下来的地方离「锚按里程推到现在」最多差这么多(见模块说明,W35)。3 m:人在地图上点位置
#: 偏 2 m、朝向偏 45° 要能收敛回来(3d.9 的做法);点云重新匹配上的正常修正在 1 m 以内
#: (2026-10-08 转圈那次 0.66 m、2026-10-13 雷达半挡 0.5 m)。
ANCHOR_M = 3.0
ANCHOR_YAW_RAD = math.pi / 2
#: 工单 27(2026-10-28 C40221 背对玻璃):锚是**最后可信的位置**(按里程推过来,很准)时的线 —— 正常的
#: 重新匹配修正在 1 m 以内(见上);原来也按 3 m、90° 核,狗站着不动、定位器跳到 2 m 外、朝向错 60°
#: 稳住也认了。人给的位置照旧 3 m、90°(人点得偏)。
ANCHOR_TRUSTED_M = 1.0
ANCHOR_TRUSTED_YAW_RAD = 0.5
#: 里程朝向站着也在漂(2026-10-08 C40221:约 0.002 rad/s);锚放久了朝向那条线按这个放宽。
ANCHOR_YAW_DRIFT_RPS = 0.005
#: 锚是重定位给的位置(不是定位器出的一帧)时,它的 ``source``。
GIVEN = "given"
#: 锚是从最后可信的位置按里程推过来的(引擎重置时的自动重定位):朝向也准,
#: 按 :data:`ANCHOR_TRUSTED_M` 核。
TRUSTED = "trusted"
#: 锚的来源:自动找位置(全图套墙那一层,W41/W68)找到、跟定位器此刻给的一致、图上没有另一处也很像
#: (Phase 2b:算绝对位置证据「搜索」;Phase 4 换成有界候选搜索 + 独立验证)。
FOUND = "found"
#: 「比平常晚到多少」按近这么久里最小的「收到时刻 − 时间戳」算(秒)。
LAG_WINDOW_S = 10.0
#: 配里程:离那一刻最近的里程样本差过这么多就配不上(秒)。
PAIR_TOL_S = 0.25
#: 第 4 轮 A5:里程时间戳这么久不走 = 冻结(影子用;不是生产阈值)
ODOM_FROZEN_S = 1.0
#: 代理留多久的里程(秒):配得上的最晚到 + 定位器自己推算的,超过 DR_MAX_S 本来也不能用了。
ODOM_KEEP_S = DR_MAX_S + 1.0
#: 时间戳往回跳超过这么多(秒):当定位器的钟被拨过(对时),从头算;往回不到这么多的当重发、乱序丢掉。
STAMP_STEP_S = 1.0
#: 人给位置时告诉定位器的初值不确定度(米)。
RELOC_SIGMA_M = 0.5
#: 丢定位后引擎要重置时,按最后可信的位置请定位器重定位,初值不确定度(米)。
AUTO_RELOC_SIGMA_M = 1.0
#: 丢定位重置时定位器自己还说在跟踪(只是分低、σ 过线):先等这么久,回来了就不请重定位(W70,
#: 2026-11-03 C40221:原地转身分掉到 0.61,按最后位置重定位 = Super-LIO 整个重启,停 7–20 s,
#: 修正量只有 2–9 cm)。过了还不可信再请。
RESET_GRACE_S = 8.0
RESET_POLL_S = 0.2
#: 重定位只等「收下没有」(收敛看之后的帧);设位置是在命令锁里等的,不能久。
RELOC_TIMEOUT_S = 1.0
#: 换先验等回复(回复只说收下没有;载入进度走 ``status initializing``);没回就再发。
PRIOR_TIMEOUT_S = 10.0
#: 锚记在盘上(对账 S1):可信的帧一直在换锚(一秒十帧),盘上那份挪了这么远、转了这么多、或者隔了
#: 这么久才再写一次,两次之间最少隔 :data:`KEEP_MIN_S`。记的是「地图位姿 + 那一刻的里程」一对,哪一刻
#: 的都能按里程推到现在,所以不用写得很勤;勤一点只是让重启后推的那段路短一些(里程走得越远偏得越多)。
#: 换了种类(人给的 / 可信的帧)、换了里程段马上写。
KEEP_MOVE_M = 0.5
KEEP_TURN_RAD = 0.2
KEEP_EVERY_S = 30.0
KEEP_MIN_S = 1.0
KEEP_VERSION = 1
#: 这一次开机的号(Linux):记下的锚只在同一次开机里用(重开机之后里程、定位器都从头来)。
BOOT_ID_FILE = Path("/proc/sys/kernel/random/boot_id")


@dataclass(frozen=True)
class Kinematics:
    """判「不可解释的物理跳变」、越界用的能力档案。``calibrated`` 为假 = 暂定(开发 / 合成测试)。"""
    max_speed_mps: float          # 机器人能走多快
    max_yaw_rate: float           # 能转多快(rad/s)
    margin: float                 # 上限再乘这么多
    allow_m: float                # 再加这么多:点云重新匹配上时的正常修正(实测 0.5–0.66 m)
    allow_rad: float
    map_margin_m: float           # 图的范围再往外放这么多才算越界
    #: 跟这么久之内的每一帧都比(只比相邻两帧的话,每帧都在余量里的匀速发散看不出:现场 12-03)
    window_s: float = 2.0
    calibrated: bool = False


@dataclass(frozen=True)
class CandidateRules:
    """候选提交的规矩(V0.2.1 §5)。``calibrated`` 为假 = 暂定(开发 / 合成测试)。"""
    confirm_s: float              # 候选从头稳起,至少过这么久(帧数另按 SETTLE_FIXES)
    absolute: bool = True         # 要绝对位置证据;**只有分层的单元测试**关掉(只测锚那一层)
    calibrated: bool = False


#: Phase 5(V0.2.1 §2.3、设计 C1,S06)**绝对锚预算**:从上次有绝对位置证据(提交时独立核过 / 机器
#: 给的位置 / 首次连上就信,或者运行时停下来点云核过 :meth:`BridgeLocalizer.renew_absolute`)起,估此刻
#: 可能偏了多少:定位器的位移跟里程的位移差了多少 + 里程自己可能漂的
#: (走过的路 × :data:`ODOM_DRIFT_FRAC`);超过 :data:`ABS_BUDGET_M` 就不信,等重新核对。定位器自己
#: 缓慢漂移(分数一直高、跟里程的短窗口比看不出)只有这样按上次绝对证据累计才看得出。
#: **都是暂定**,未标定(诊断值,不是标定过的误差界)。
#:
#: Phase 6(评审 P5-I3):位置、朝向**分开**传播;绝对证据本身的误差当起始值(不清零):
#:
#: - 位置:锚的误差 + 锚的朝向误差 × 离锚的直线距离 + 定位器跟里程差的 + 走过的路 × 3%;
#: - 朝向:锚的朝向误差 + 定位器跟里程转角差的 + 转过的角 × :data:`ODOM_YAW_DRIFT_PER_RAD` +
#:   走过的路 × :data:`ODOM_YAW_DRIFT_PER_M`。
#:
#: 任一超上限就不信。没有里程、这一帧配不上里程、没有有效的锚 —— 都不当「预算正常」(不信)。
ODOM_DRIFT_FRAC = 0.03
ODOM_YAW_DRIFT_PER_RAD = 0.02
ODOM_YAW_DRIFT_PER_M = 0.002
ABS_BUDGET_M = 0.3
ABS_BUDGET_RAD = 0.1


@dataclass(frozen=True)
class EvidenceError:
    """一种绝对位置证据本身可能差多少(预算的起始值)。``calibrated`` 为假 = 暂定。"""
    position_m: float
    yaw_rad: float
    calibrated: bool = False


#: 各种绝对证据的误差(**暂定**,H1 / 标定定):点云套图核对(在线停下核、提交前核)、离线核对、
#: 机器给的位置(RTK、全图找到)。没列的按最大的那一份。
PROVISIONAL_EVIDENCE_ERR: dict[str, EvidenceError] = {
    "verified": EvidenceError(0.10, 0.03),
    "rtk": EvidenceError(0.10, 0.05),
    "renew": EvidenceError(0.10, 0.03),
    "offline": EvidenceError(0.10, 0.03),
    "prior": EvidenceError(0.10, 0.05),
    "search": EvidenceError(0.15, 0.05),
}


#: 机器给的位置能直接当绝对证据的种类(评审 P5-I4,按证据类型审):``rtk`` = RTK 固定解(独立传感器;
#: 适用域由 ``rtk_check`` 管:只有固定解才给位置);``search`` = 全图找位置、点云套图(**跟 3D 共用雷达,
#: 不是独立传感器证据**;角色等 H1 A01/A02 实测再定,这里只按类记误差)。别的(丢定位后按最后可信位置
#: 重置但里程接不上、没写种类的)**不是证据**,跟人给的一样要独立核对才提交。
MACHINE_EVIDENCE = ("rtk", "search")


def evidence_err(kind: str) -> EvidenceError:
    e = PROVISIONAL_EVIDENCE_ERR.get(kind)
    if e is not None:
        return e
    return EvidenceError(max(v.position_m for v in PROVISIONAL_EVIDENCE_ERR.values()),
                         max(v.yaw_rad for v in PROVISIONAL_EVIDENCE_ERR.values()))


#: Phase 6(设计 §6.3,评审 P5-I6)**降级预算**:可信期里定位变差(在拿里程推算、σ 过线)累计的时长、
#: 路程(按里程走过的路,不是净位移)。任一超上限 = 预算用完,跟绝对锚预算一样停下重新核对。
#: 属于「这一段可信期」(上次绝对证据起),在可信与变差之间来回、分数回升、代理重启、任务重发都不补满;
#: 跟锚一起记盘。**暂定**。变差时速度另按许可的 ``degraded_mps`` 压。
DEGRADED_MAX_S = 20.0
DEGRADED_MAX_M = 3.0
#: 运行时停下核对的结果:核完那一刻定位器给的位置跟请核的那一帧差过这么多(机器人停着)就不算
#: (定位输出在核的时候变了;评审 P5-I2)。
RENEW_STILL_M = 0.05
RENEW_STILL_RAD = 0.02


@dataclass(frozen=True)
class RenewTicket:
    """请运行时重新核对的那一帧(评审 P5-I2):核对结论只对这一帧、这个会话、这张图、这个位姿世代
    有效;迟到的、中间变过的都不能拿来刷新锚。"""
    session: int
    map_ref: tuple[str, str] | None
    gen: int
    fix: Any

    @property
    def pose(self) -> tuple[float, float, float]:
        return self.fix.pose

#: Phase 4:离线的候选独立核对(见 :class:`BridgeLocalizer` 的 ``verify``)。**生产是 None**,生产代码里
#: 没有地方设它;只有测试替身会换(``tests/conftest.py``)。
OFFLINE_VERIFY: Callable[[tuple[float, float, float]], tuple[bool, str]] | None = None

#: 暂定(**未标定**):2 s。现场 12-03 的发散 1.1–1.5 s 锁存,在这之前提交不了。
PROVISIONAL_CANDIDATE = CandidateRules(confirm_s=2.0)


#: 暂定能力档案(**未标定**,不能当生产门槛;评审 12-03)。0.1 s 内允许 0.95 m:实测正常的重新匹配
#: 修正(0.5–0.67 m,定位器自己报 ``jump``)不算,1 m 的瞬间跳变(10 m/s)算 FATAL。
PROVISIONAL = Kinematics(max_speed_mps=1.5, max_yaw_rate=2.0, margin=1.0, allow_m=0.8,
                         allow_rad=0.5, map_margin_m=5.0)


def map_bounds(dir: str) -> tuple[float, float, float, float] | None:
    """站点地图目录里 ``floor.yaml`` + ``floor.pgm`` 的范围 (xmin, ymin, xmax, ymax)。
    读不了回 None(越界就不判)。"""
    if not dir:
        return None
    from nexwar_contract.planning.costmap import floor_bounds
    b = floor_bounds(dir)
    if b is None:
        log.warning("读不了图的范围(%s):越界检查不做", dir)
    return b


class SessionCounter:
    """定位会话编号(V0.2.1 §4.3):单调、永不重用;给了 ``path`` 就记盘(先写盘、再用)。盘上的读不懂、
    写不进 → :meth:`allocate` 抛 ``OSError``,调用方不开新会话(fail-closed)。
    没文件 = 头一回,从 1 起。"""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._last = 0
        self._broken = ""
        if path is not None and path.exists():
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                last = d["last"]
                if isinstance(last, bool) or not isinstance(last, int) or last < 0:
                    raise ValueError(f"last={last!r}")
                self._last = last
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self._broken = f"会话编号文件读不懂({exc})"
                log.error("%s:不开新会话,要人处理 %s", self._broken, path)

    @property
    def broken(self) -> str:
        return self._broken

    def allocate(self) -> int:
        if self._broken:
            raise OSError(self._broken)
        n = self._last + 1
        if self.path is not None:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"version": 1, "last": n}) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        self._last = n
        return n


class LocalizerUnavailable(RuntimeError):
    """定位器没连上(``link.request`` 抛)。"""


def _read_boot_id() -> str:
    try:
        return BOOT_ID_FILE.read_text().strip()
    except OSError:
        return ""


def _finite(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"不是有限数:{v!r}")
    return float(v)


def _num3(v: Any) -> tuple[float, float, float]:
    if not isinstance(v, list) or len(v) != 3:
        raise ValueError(f"要三个数:{v!r}")
    return (_finite(v[0]), _finite(v[1]), _finite(v[2]))


@dataclass(frozen=True)
class _Odo:
    at: float                                        # 单调钟
    pose: tuple[float, float, float]
    epoch: int                                       # 里程段(断过、跳过就换一段)
    path: float                                      # 到这一刻里程累计走过的路(不算跳的那一下)
    turned: float = 0.0                              # 到这一刻里程累计转过的角度(弧度,不分左右)
    #: 第 4 轮 A5:影子用的里程连续段(段号断 / 冻结 / 时间戳倒退 / 身份变都换段;不影响生产)
    seg: int = 0


@dataclass(frozen=True)
class _Fix:
    pose: tuple[float, float, float]
    sigma_xy: float
    sigma_yaw: float
    source: str
    at: float                                        # 代理收到时的单调钟
    born: float                                      # 定位器最后一次真匹配上的时刻(代理的钟)
    odom: tuple[float, float, float] | None          # 配上的里程(配不上是 None)
    epoch: int                                       # 配上的那一段里程
    path: float                                      # 配上那一刻里程累计走过的路
    dr0: float                                       # 真匹配上之后到配上那一刻走过的路(它推算的)
    turned: float = 0.0                              # 配上那一刻里程累计转过的角度
    #: 机器给的位置是哪类证据(评审 P5-I4:``rtk`` 独立传感器、``search`` 跟 3D 同一个雷达);
    #: 空 = 不是证据(要独立核对)
    kind: str = ""
    #: 第 4 轮 A6:配上的那一刻影子用的里程连续段(-1 = 没配上)
    seg: int = -1

    @property
    def T(self) -> tuple[float, float, float] | None:
        """地图系 ← 里程系。"""
        return None if self.odom is None else compose(self.pose, inverse(self.odom))


class BridgeLocalizer:
    identity = False
    #: 丢了能自己找回来(雷达定位;W29:引擎只等 30 秒,等不回来叫人)。
    AUTO_RECOVERS = True

    def __init__(self, *, monotonic: Callable[[], float], keep: Path | str | None = None,
                 boot_id: str | None = None, odometry: bool = True,
                 kinematics: Kinematics = PROVISIONAL,
                 candidate: CandidateRules | None = None,
                 verify: Callable[[tuple[float, float, float]], tuple[bool, str]] | None = None,
                 budget: bool = True) -> None:
        """``verify``(Phase 4):**离线**的候选独立核对(回放工具、基线运行器按它们的模型核;测试替身),
        同步回 (核过没有, 说明)。不给 = 用 :data:`OFFLINE_VERIFY`(生产是 ``None``:由运行时在后台拿
        点云套图核,见 :mod:`nexwar_agent.prior_verify`)。
        ``keep``:锚记在这个文件里(重启读回,只拿来核;``None`` = 不记)。``monotonic`` 要是整台机器
        同一个钟(``time.monotonic``:开机以来,代理重启不归零)—— 记下的锚按它算放了多久。``boot_id``:
        这一次开机的号(默认读 :data:`BOOT_ID_FILE`;读不到就不记)。``odometry`` 为假 = 根本没有里程
        (**只有离线回放**这么用,``replay.agent_view`` 没给里程时):核不了锚,稳下来就认(跟 W35 之前
        一样);真狗、仿真都有里程,不许这么用。Phase 6(评审 P5-I3):没有里程时绝对锚预算算不了,
        **一律不信**(离线回放不接里程那一路按 ``budget=False`` 起,报告写明预算未模拟)。
        ``budget`` 为假 = 不查绝对锚 / 降级预算:**只有分层的单元测试**关掉(测锁存、会话那一层时,
        不让「没接里程」挡在前面;同 :attr:`CandidateRules.absolute`)。生产代码里没有地方关它
        (测试守着)。"""
        self._now = monotonic
        self._odometry = odometry
        self._budget_on = budget
        self._verify_sync = verify
        #: 本机桥(``request(make, timeout_s) -> Reply``,没连上抛 :class:`LocalizerUnavailable`)。
        self.link: Any = None
        #: 跳变稳下来、重定位完:``on_corrected(修正量, 人给的)``。修正量 = 新 ``T`` ∘ 旧 ``T``⁻¹
        #: (给不出是 ``None``);``人给的`` 为真 = 人设位置触发的(引擎据此把丢定位的次数从头算)。
        self.on_corrected: Callable[[tuple[float, float, float] | None, bool], None] | None = None
        #: Phase 3:会话作废(断开、丢、重新设位置、换图、锁存)→ ``on_void(原因)``,
        #: 运动许可**直接撤销**、不等过期(§6.3a)。
        self.on_void: Callable[[str], None] | None = None
        #: Phase 3 提交事务(§4.2a):新会话号定下来、对外宣布可信**之前**调 ``on_commit(会话号)`` ——
        #: 导航取消旧路径和指令、仲裁器切到新会话。抛错 = 提交没做完:不开这个会话、照旧不可信。
        self.on_commit: Callable[[int], None] | None = None
        self.prior_task: asyncio.Task | None = None
        self._connected = False
        self._map: tuple[str, str] | None = None
        self._dir = ""
        self._prior_ok: tuple[str, str] | None = None
        self._prior_err = ""
        self._prior_rejected = False
        self._state = ""
        self._state_reason = ""
        self._fix: _Fix | None = None
        #: 修正量的参照:不在稳定期时最近那一帧(稳下来那一帧也算)。断开不清(连回来按它算修正量),
        #: 换图清。
        self._ref: _Fix | None = None
        #: 最近一帧可信的(σ 在线内、定位器没说丢):丢定位后自动重定位的初值。断开不清,换图清。
        self._good: _Fix | None = None
        #: 锚(W35):跳变之后稳下来的地方拿它按里程推到现在来比。最近一帧可信的,或者刚收下的那次
        #: 重定位给的位置;``_anchor_m`` 是位置那条线,``_anchor_what`` 是给人看的叫法。
        self._anchor: _Fix | None = None
        self._anchor_m = ANCHOR_M
        self._anchor_yaw = ANCHOR_YAW_RAD
        self._anchor_what = "最后可信的位置"
        #: 锚是哪一次重定位请求给的、还没有哪一帧按它稳下来过(请求号;没有是 ``None``)。这期间普通的
        #: 可信帧**不许**把锚盖掉(W35 外审 I1)。
        self._anchor_hold: int | None = None
        #: 稳住了、可是跟锚对不上(非空 = 卡在这儿,每来一帧再比一次)。
        self._off_why = ""
        #: 代理连上定位器以后它跳过(报 ``jump``、重定位、跟里程对不上),还没按锚核过一回(对账 S1):
        #: 没有能核的锚时,这种稳下来的不认。断开重连不清,换图、核过一回才清。
        self._unverified = False
        #: 锚记在盘上(对账 S1):文件、开机号、上次写的那一份和时刻;``_kept`` 是起来时读回的、还没
        #: 用上的(头一回 ``on_map`` 到同一张图才用)。
        self._keep = Path(keep) if keep is not None else None
        self._boot = (boot_id if boot_id is not None
                      else _read_boot_id() if self._keep is not None else "")
        if not self._boot:
            self._keep = None                        # 分不出重开过机没有:不记
        self._kept_fix: _Fix | None = None
        self._kept_at = -math.inf
        self._kept: tuple[tuple[str, str], _Fix, float, float, str,
                          dict[str, float] | None] | None = self._load_keep()
        self._wrong_map = False
        self._icp: float | None = None
        #: 外审 R4:位置代次 —— 每发一次重定位请求、换一次图加一。后台点云核对开始时记下,算完要动手
        #: 之前核一遍,变了(人这期间设过位置)就作废,不许拿旧点云的结论盖掉新位置。
        self.pose_gen = 0
        #: RTK 核对说定位器不对(W09e,``RtkCheck``;代理每拍写):非空就不可信。
        self.rtk_disagree = ""
        #: 点云套图说定位器锁错了(W41,``globalloc.judge``;代理写):非空就不可信。下一次请重定位、
        #: 换图时清掉。
        self.scan_disagree = ""
        #: 开机自动找位置(W68)没找到的结论(写给人看,代理写):不可信的时候放在原因前面;下一次请
        #: 重定位、换图时清掉,可信了代理清掉。不单独决定信不信。
        self.find_note = ""
        #: 用户 11-27(C40221 11-26 中止回原点停错地方):自动找到的位置图上另有一处离得远、又差不多像
        #: (:func:`globalloc.rival`)—— 位置照用(定位、遥控、看画面都照常),但人确认之前不收会自己走的
        #: 任务(代理写、代理看)。人设位置、人确认、换图时清掉;自动的重定位不清。
        self.unconfirmed = ""
        #: 那另一处(``Candidate.to_wire()``),给人看:说不准是哪一处。
        self.rival: dict[str, float] | None = None
        #: 最近一次「变差了」(对账 S6):(时刻, 原因)。
        self._degraded: tuple[float, str] | None = None
        self._settle = 0
        self._settle_why = ""
        self._settle_human = False
        self._reset_task: asyncio.Task | None = None
        #: 交叉校验的窗口:上次跳变以来、配上了里程的帧。
        self._win: deque[_Fix] = deque()
        #: 在等的重定位:(请求号, 人给的);收下之前就登记(回复跟那一帧挨着到也不漏)。
        self._reloc: tuple[int, bool] | None = None
        self._stamp: float | None = None
        self._lags: deque[tuple[float, float]] = deque()
        self._odom: tuple[float, float, float] | None = None
        self._odos: deque[_Odo] = deque()
        self._epoch = 0
        self._path = 0.0
        self._turned = 0.0
        #: 第 4 轮 A5:**影子用的**里程连续性契约(不改生产的 ``_epoch`` 语义):身份(frame_id)、
        #: 时间戳有没有在走(冻结检测)、有效性。段号 ``_odom_seg`` 在生产断段之外,遇到冻结 /
        #: 时间戳倒退 / 身份变也换段;判不了(没有时间戳)→ 健康 UNKNOWN,影子不做里程预测。
        self._odom_seg = 0
        self._odom_stamp: int | None = None
        self._odom_stamp_at: float | None = None
        self._odom_id: str | None = None
        self._odom_frozen = False
        self._odom_epoch_seen = 0
        self._odom_seg_invalid = False
        #: 第 4 轮 C3:定位器源端会话(后端代次)换了 → ``on_src_epoch(旧, 新)``(运行时接影子作废)
        self.on_src_epoch: Callable[[str | None, str], None] | None = None
        #: 第 4 轮 A2:最近一次会话作废的**种类**(``lost`` / ``initializing`` / ``disconnect`` /
        #: ``map_switch`` / ``reset_pose`` / ``moved`` / ``fatal``),给影子决定历史锚点留不留
        self.void_kind = ""
        #: 第 4 轮 A6:候选等独立核对时那一帧(带配上的里程);核对通过后影子按它记可信锚点
        self.verify_fix: _Fix | None = None
        #: 严重异常锁存(见模块说明):非空 = 锁着(给人看的原因)。``_candidate`` = 锁着时收下的那次
        #: 重定位(请求号),它稳下来才取代;``_hist`` 见下。
        self.kin = kinematics
        self._fatal = ""
        self._candidate: int | None = None
        #: 这次连接里最近 :attr:`Kinematics.window_s` 秒的帧 (时间戳, 收到的时刻, 位姿),判跳变用
        self._hist: deque[tuple[float, float, tuple[float, float, float]]] = deque()
        #: 重定位收敛期(提交那一帧到稳下来):(给的位置, 半径, 提交那一帧的时间戳)。这期间相邻两帧
        #: 挪得多是正常的收敛,改成比「离给的位置多远」。
        #: ``_reloc_area`` 是发请求时记的 (请求号, 位置, 半径)。
        self._conv: tuple[tuple[float, float, float], float, float, float] | None = None
        #: Phase 4:收敛期里已经到了先验范围外的那几帧(按能力上限互相比,判发散)
        self._conv_out: deque[tuple[float, float, tuple[float, float, float]]] = deque()
        self._reloc_area: tuple[int, tuple[float, float, float], float] | None = None
        self._bounds: tuple[float, float, float, float] | None = None
        self._fatal_file = (self._keep.with_name(self._keep.name + ".fatal")
                            if self._keep is not None else None)
        self._fatal_kept: tuple[tuple[str, str], str] | None = self._load_fatal()
        #: 已提交的定位会话编号(``None`` = 没有:只有候选在核,一律不可信)与作废的原因。
        self.rules = candidate if candidate is not None else PROVISIONAL_CANDIDATE
        self._cand_at = 0.0                              # 这一轮候选从哪一刻稳起
        self._alloc_err = ""                             # 上次会话编号写盘没成的原因
        self._fatal_restart = False                      # 锁存是代理重启前留下的(只认人给的位置)
        self._session: int | None = None
        self._void_why = "代理刚起来,定位会话还未核过"
        self._sessions = SessionCounter(self._keep.with_name(self._keep.name + ".session")
                                        if self._keep is not None else None)
        #: Phase 4(V0.2.1 §2.1、§5 第 4 条、§7.1):**人给的位置只是先验,不是证据**。这一轮候选的锚是
        #: 人给的(或工单 10 按点云比出来的)→ ``_need_verify``:提交前要独立核对(运行时拿点云套图:
        #: 候选处够贴合、全图没有别处同样像)。``verify_want`` = (位姿世代, 候选位姿) 请运行时核;
        #: 核过记在 ``_verified``(同一世代、候选没挪开才算);``verify_note`` 没核过的原因(给人看)。
        self._need_verify = False
        self._verified: tuple[int, tuple[float, float, float]] | None = None
        self.verify_want: tuple[int, tuple[float, float, float]] | None = None
        self.verify_note = ""
        #: Phase 5 绝对锚预算:上次绝对证据那一帧、说明、它本身的误差(位置, 朝向)。
        #: ``None`` = 还没有。
        self._abs: tuple[_Fix, str, tuple[float, float]] | None = None
        #: 自那以后估过的最大偏差(**只增不减**:请定位器回到最后可信的位置重定位、它又跟里程对上了,
        #: 不确定度也不会因此变小 —— 只有新的绝对证据才重算)。位置(米)、朝向(弧度)分开。
        self._abs_used = 0.0
        self._abs_yaw_used = 0.0
        self._abs_note = ""
        #: 这一帧配不上里程(预算算不了;下一帧配上就照算)
        self._abs_unpaired = False
        #: 降级预算:这一段可信期里变差累计的时长、路程,上一帧(时刻、路程)
        self._deg_s = 0.0
        self._deg_m = 0.0
        self._deg_prev: tuple[float, float] | None = None
        #: 代理重启前记下的预算(读回的锚带着;接续提交时接着用)
        self._kept_budget: dict[str, float] | None = None
        #: 发出去的最后一个重定位请求号:带不大于它、又不是在等的那次的 ``reloc_id`` 的帧
        #: = 迟到的旧报文
        self._reloc_last = 0
        #: 丢掉的迟到旧报文数(诊断)
        self.stale_dropped = 0
        #: D53 源端采样身份:当前源端会话、它最后一帧雷达序号、换掉的旧会话(迟到帧丢掉)、
        #: 因重复 / 乱序 / 源冻结丢掉的帧数、最近一帧的「没证明」原因
        from collections import deque as _dq
        self._src_epoch: str | None = None
        self._src_last = 0
        self._src_retired: Any = _dq(maxlen=32)
        self.src_dup_dropped = 0
        self._src_proof = "还没收到带源端身份的定位帧"

    # ------------------------------------------------------------ 本机桥喂进来的

    def on_connect(self) -> None:
        self._connected = True
        self._reset_fix()
        self._send_prior()

    def on_disconnect(self) -> None:
        self._void("定位器断开过(重启或掉线),定位会话作废:要重新核", "disconnect")
        self._connected = False
        self._prior_ok = None
        self._prior_rejected = False
        self._state = ""
        self._reset_fix()

    def on_state(self, s: State) -> None:
        self._state, self._state_reason = s.state, s.reason
        if s.state in ("initializing", "lost"):
            what = "在初始化" if s.state == "initializing" else "说丢了"
            self._void(f"定位器{what}过({s.reason or '未说原因'}),定位会话作废:要重新核",
                       s.state)
        if s.fatal:
            self.on_fatal(f"定位器报:{s.fatal}")

    @property
    def latched(self) -> str:
        """锁着的严重异常(给人看的原因);没锁、或新一轮已经在核了,空串。"""
        return self._fatal if self._candidate is None else ""

    def on_fatal(self, why: str) -> None:
        """定位器那边(或本机桥)查到的严重异常:锁存(没载图就没有可锁的一轮,不管)。"""
        if self._map is not None:
            self._latch(why)

    def lidar_blocked(self) -> bool:
        """定位器说雷达被挡住了(W34 判据;W74 四期判被遮挡用)。"""
        from nexwar_contract.locbridge import LIDAR_BLOCKED_REASON
        return self._state == "lost" and self._state_reason.startswith(LIDAR_BLOCKED_REASON)

    def _src_drop(self, p: Pose) -> bool:
        """D53 源端采样身份(T12 / T21)。要丢回 True。

        - 没带(老定位器、MOLA、对不上雷达帧):照收,但记下「新鲜度没有源端证明」
          (:meth:`freshness_why`);
        - 带了:已经换掉的旧源端会话(引擎重启、定位器换进程以前的)迟到的帧 → 丢;
          同一会话里对上的雷达帧不比上一帧新(重复、乱序、缓存重发、时间戳是新的但对上的是
          旧雷达帧)→ 丢。
          雷达帧不再往前走而位姿还在来(源冻结)→ 都被这一条丢掉,新鲜度按 :data:`FRESH_S` 过期。

        **限制**:身份是定位器按时间把位姿对到它自己收到的雷达帧上推出来的,不是 Super-LIO 给的;
        引擎把旧内容盖上一帧新雷达帧的时间,这里看不出来(靠 3D 打分:动起来时对不上新点云)。"""
        if p.src_epoch is None or p.src_seq is None:
            self._src_proof = "定位器这一帧没带源端身份(老定位器 / 对不上雷达帧):新鲜度没有源端证明"
            return False
        if p.src_epoch in self._src_retired:
            self.stale_dropped += 1
            log.warning("丢掉已换掉的源端会话 %s 的迟到帧(雷达帧 %d)", p.src_epoch, p.src_seq)
            return True
        if p.src_epoch != self._src_epoch:
            old = self._src_epoch
            if self._src_epoch is not None:
                self._src_retired.append(self._src_epoch)
                log.warning("定位源端会话换了:%s → %s", self._src_epoch, p.src_epoch)
            self._src_epoch, self._src_last = p.src_epoch, 0
            if self.on_src_epoch is not None:
                try:
                    self.on_src_epoch(old, p.src_epoch)
                except Exception:                    # 影子那头坏了不许带坏生产
                    log.exception("后端代次变化通知出错(不影响生产)")
        if p.src_seq <= self._src_last:
            self.src_dup_dropped += 1
            return True
        self._src_last = p.src_seq
        self._src_proof = ""
        return False

    def freshness_why(self) -> str:
        """D53:最近收下的那一帧有没有源端身份证明;有回空串。生产标定后的许可要它为空。"""
        return self._src_proof

    def on_pose(self, p: Pose) -> None:
        if (p.map_id, p.map_version) != self._map:
            self._wrong_map = True
            return
        now = self._now()
        stamp = p.stamp_ns / 1e9
        if self._stamp is not None and stamp <= self._stamp:
            if self._stamp - stamp <= STAMP_STEP_S:
                return                               # 重发的、乱序的
            log.warning("定位器的时间戳往回跳了 %.1f s:当它的钟被拨过,从头算", self._stamp - stamp)
            self._lags.clear()
        commit = (self._reloc is not None and p.reloc_id is not None
                  and p.reloc_id >= self._reloc[0])
        if p.reloc_id is not None and not commit and p.reloc_id <= self._reloc_last:
            # 已经不等的那次重定位(没成、被新的请求换掉)迟到的那一帧:旧报文,不进任何状态(T03)
            self.stale_dropped += 1
            log.warning("丢掉迟到的旧重定位帧(请求号 %d,现在最后一次是 %d)", p.reloc_id,
                        self._reloc_last)
            return
        if self._src_drop(p):
            return
        self._stamp = stamp
        _cycle_tick("loc_backend", stamp)            # 第 4 轮 F:定位后端周期(后端报文头时间)
        self._wrong_map = False
        self._icp = p.icp_quality                        # 工单 11:原始 ICP 质量照实往上报
        if commit:
            ra = self._reloc_area
            self._conv = ((ra[1], ra[2], stamp, self._path) if ra is not None
                          and p.reloc_id is not None and ra[0] <= p.reloc_id else None)
            self._conv_out.clear()
        bad = self._fatal_check(p, stamp, now, commit)
        if commit:
            self._hist.clear()                       # 重定位提交:从这一帧重新比
        self._hist.append((stamp, now, (p.x, p.y, p.yaw)))
        while self._hist and now - self._hist[0][1] > self.kin.window_s:
            self._hist.popleft()
        if bad:
            self._latch(bad)
            return
        if self._fatal and not commit and self._candidate is None:
            return                                   # 锁着:这一轮的帧一律不采用
        new = self._pair(p, now, stamp)
        prev, self._fix = self._fix, new
        self._budget_note(new)
        if commit:
            assert self._reloc is not None
            human = self._reloc[1]
            if self._fatal:
                if self._fatal_restart and not human:
                    # 代理重启前留下的锁存:只认人给的位置(§4.4),自动的这次不开新一轮
                    log.warning("锁存是代理重启前留下的:自动重定位不算新一轮,等人给位置")
                    self._reloc = None
                    return
                self._candidate = self._reloc[0]     # 锁着时的新一轮:稳下来才取代
            self._reloc = None
            self._jumped(new, "定位器按人给的位置重定位了,等它稳下来" if human
                         else "定位器重定位了,等它稳下来", human=human)
            return
        if p.jump:
            self._jumped(new, "定位器刚跳过(重定位或匹配跳变),等它稳下来")
            return
        if prev is None:
            # 刚连上不算跳:定位器那边可能一直连续在跟(代理重启),核法见 ``_off_anchor``
            self._jumped(new, "定位器刚连上(或刚换图),等它稳下来", seen=False)
            return
        bad = self._mismatch(new)
        if bad:
            self._jumped(new, f"定位器与里程不匹配({bad}),等它稳下来")
            return
        if self._session is None and self._settle == 0:
            self._jumped(new, self._void_why, seen=False)   # 会话作废了:这一帧起当候选重新核
            return
        self._win.append(new)
        if self._settle > 0:
            if self._session is None and not self._quality_ok(new):
                self._cand_at = new.at               # 候选:质量不够的帧打断「持续」,时间从头算
            if self._settle == 1:
                was, self._off_why = self._off_why, self._off_anchor(new)
                if self._off_why:
                    if not was:
                        log.warning("%s", self._off_why)
                    return                           # 稳住了但对不上:不认,下一帧再比
                wait = self._commit_wait(new)
                if wait:
                    self._settle_why = wait
                    return                           # 候选还不能提交:下一帧再看
            self._settle -= 1
            if self._settle == 0:
                self._settled(new)
            return
        self._ref = new
        self._offline_renew(new)
        if self._trusted(new):
            self._set_good(new)

    def _offline_renew(self, new: _Fix) -> None:
        """绝对锚预算用完、有离线核对(回放、基线、单测按给的模型核)→ 核这一帧;生产没有,由运行时
        停下来点云核(:meth:`renew_absolute`)。"""
        t = self.budget_pose()
        if t is None:
            return
        fn = self._verify_sync if self._verify_sync is not None else OFFLINE_VERIFY
        if fn is not None:
            ok, why = fn(new.pose)
            if ok:
                self.renew_absolute(t, f"离线核对:{why}")

    # ------------------------------------------------------------ 代理这边

    @property
    def source(self) -> str:
        f = self._fix
        if f is None:
            return "localizer"
        return "dead_reckoning" if self._now() - f.born > FRESH_S else f.source

    @property
    def anchored(self) -> bool:
        return self._fix is not None and self._prior_ok == self._map and self._map is not None

    def prior_status(self, ref: tuple[str, str]) -> tuple[str, str]:
        """定位器对 ``ref`` 这张图先验的态度(R5,换图要等它):``("ok", "")`` 收下了;``("rejected",
        原因)`` 明说不收;``("pending", 原因)`` 还没回(没连上、在载、超时重发中;原因是最近一次的
        说明)。当前的图不是 ``ref`` 一律 pending(又换了图)。"""
        if self._map != ref:
            return "pending", "当前的图已不是这一张"
        if self._prior_ok == ref:
            return "ok", ""
        if self._prior_rejected:
            return "rejected", self._prior_err
        if not self._connected:
            return "pending", "定位器未连接"
        return "pending", self._prior_err

    @property
    def map_ref(self) -> tuple[str, str] | None:
        return self._map

    def on_map(self, map_ref: tuple[str, str] | None, dir: str = "") -> None:
        """狗换了(或刚载入)一张图:以前的位置作废,请定位器换先验。"""
        if map_ref == self._map and dir == self._dir and self._prior_ok == map_ref:
            return
        if map_ref != self._map:
            self.pose_gen += 1                           # 外审 R4
            self._ref = self._good = self._anchor = None   # 别的图:旧位置不能当参照
            self._anchor_m, self._anchor_what = ANCHOR_M, "最后可信的位置"
            self._anchor_yaw = ANCHOR_YAW_RAD
            self._anchor_hold = None
            self._unverified = False
            self.rtk_disagree = ""
            self.scan_disagree = ""
            self.find_note = ""
            self.unconfirmed, self.rival = "", None
            self._need_verify = False
            self._verified, self.verify_want, self.verify_note = None, None, ""
            self._fatal, self._candidate = "", None      # 换图:旧的那一轮作废
            self._fatal_restart = False
            self._void("换了图,定位会话作废", "map_switch")
            fk, self._fatal_kept = self._fatal_kept, None
            if fk is not None and map_ref is not None and fk[0] == map_ref:
                self._fatal = f"代理重启前{fk[1]}"
                self._fatal_restart = True
                log.error("读回代理重启前未解决的定位严重异常:%s", fk[1])
            else:
                self._save_fatal()
            kept, self._kept = self._kept, None
            if kept is not None and map_ref is not None and kept[0] == map_ref:
                # 代理重启前记下的锚(同一次开机、同一张图):只拿来核(对账 S1)
                # 外审 R2:朝向线也照旧
                _, fix, self._anchor_m, self._anchor_yaw, what, budget = kept
                self._kept_budget = budget               # 评审 P5-I6:预算跟锚一起读回
                self._anchor = replace(fix, epoch=self._epoch, path=self._path)
                self._anchor_what = f"代理重启前{what}"
                self._kept_fix, self._kept_at = self._anchor, self._now()
                log.info("读回代理重启前记下的锚:%s (%.2f, %.2f, %.2f),放了 %.0f 秒", what,
                         *fix.pose, self._now() - fix.at)
            else:
                self._save_keep()                    # 别的图(或没有图):记下的那份作废
        if dir != self._dir or map_ref != self._map:
            self._bounds = map_bounds(dir)
        self._map, self._dir = map_ref, dir
        self._prior_ok = None
        self._prior_err = ""
        self._prior_rejected = False
        self._reset_fix()
        self._send_prior()

    def update(self, odom: tuple[float, float, float], odom_ok: bool = True, *,
               stamp_ns: int | None = None, frame_id: str | None = None) -> None:
        """每拍一帧里程:配位姿、推算用。断了、一拍跳了都换一段(推算、交叉校验、修正量都不跨段)。

        第 4 轮 A5:``stamp_ns`` / ``frame_id`` 是里程报文自己的时间戳和坐标系(运控给的);只喂影子用的
        连续性契约(:meth:`odom_health`),不改生产推算。"""
        _cycle_tick("agent_loc")           # 代理自己的定位环(不是定位后端的周期)
        if not odom_ok:
            if self._odom is not None:
                self._epoch += 1
            self._odom = None
            self._odom_contract(False, stamp_ns, frame_id)
            return
        last, self._odom = self._odom, odom
        if last is not None:
            d = math.hypot(odom[0] - last[0], odom[1] - last[1])
            if d > JUMP_M or abs(_wrap(odom[2] - last[2])) > JUMP_YAW_RAD:
                self._epoch += 1
            else:
                self._path += d
                self._turned += abs(_wrap(odom[2] - last[2]))
        self._odom_contract(True, stamp_ns, frame_id)
        now = self._now()
        self._odos.append(_Odo(at=now, pose=odom, epoch=self._epoch, path=self._path,
                               turned=self._turned, seg=self._odom_seg))
        while self._odos and now - self._odos[0].at > ODOM_KEEP_S:
            self._odos.popleft()
        a = self._anchor
        if a is not None and a.odom is None and a.source == GIVEN and self._anchor_hold is not None:
            # 人给位置那一刻代理手里还没有里程(运控刚连上):狗是停着给的,头一个里程就当那一刻的,
            # 不然这个位置永远核不了(对账 S1)
            self._anchor = replace(a, odom=odom, epoch=self._epoch, path=self._path)
            self._save_keep()

    # ------------------------------------------------ 第 4 轮 A5:影子用的里程连续性契约
    def _odom_contract(self, ok: bool, stamp_ns: int | None, frame_id: str | None) -> None:
        """在生产 ``update`` 改完 ``_epoch`` / ``_odom`` 之后调:只改影子用的连续段,不碰生产。"""
        now = self._now()
        brk = ""
        if self._epoch != self._odom_epoch_seen:
            brk, self._odom_epoch_seen = "生产里程断段", self._epoch
        if not ok:
            brk = brk or "里程无效"
        if frame_id is not None and self._odom_id is not None and frame_id != self._odom_id:
            brk = "里程坐标系(身份)变了"
        if frame_id is not None:
            self._odom_id = frame_id
        if stamp_ns is None:
            self._odom_stamp = self._odom_stamp_at = None
        elif self._odom_stamp is not None and stamp_ns < self._odom_stamp:
            brk = "里程时间戳倒退"
            self._odom_stamp, self._odom_stamp_at = stamp_ns, now
        elif self._odom_stamp is None or stamp_ns > self._odom_stamp:
            if self._odom_frozen:
                brk = brk or "里程从冻结恢复"
            self._odom_stamp, self._odom_stamp_at, self._odom_frozen = stamp_ns, now, False
        elif self._odom_stamp_at is not None and now - self._odom_stamp_at > ODOM_FROZEN_S \
                and not self._odom_frozen:
            self._odom_frozen = True
            brk = "里程冻结(时间戳不走)"
        if brk and not (brk == "里程无效" and self._odom_seg_invalid):
            self._odom_seg += 1
            log.debug("影子里程连续段换段(%s):%d", brk, self._odom_seg)
        self._odom_seg_invalid = not ok

    def odom_health(self) -> dict[str, Any]:
        """影子用的里程连续性:``status`` VALID / UNKNOWN / INVALID + 身份、新鲜、有效、冻结、段号。
        判不了(没有时间戳 / 没有身份)→ UNKNOWN —— 不假定连续。"""
        now = self._now()
        age = None if self._odom_stamp_at is None else round(now - self._odom_stamp_at, 3)
        v = {"seg": self._odom_seg, "identity": self._odom_id, "stamp_age_s": age,
             "valid": self._odom is not None, "frozen": self._odom_frozen}
        if self._odom is None:
            return {"status": "INVALID", "why": "里程无效 / 没有", **v}
        if self._odom_frozen or (age is not None and age > ODOM_FROZEN_S):
            return {"status": "INVALID", "why": "里程冻结 / 不新鲜(时间戳不走)", **v}
        if age is None:
            return {"status": "UNKNOWN", "why": "里程没有报文时间戳:判不了新鲜 / 冻结", **v}
        if not self._odom_id:
            return {"status": "UNKNOWN", "why": "里程没有身份(frame_id):判不了是不是同一路里程",
                    **v}
        return {"status": "VALID", "why": "", **v}

    def _dr(self) -> float:
        """最近一帧真匹配上之后里程走过的路(定位器自己推算的 + 代理推算的)。"""
        f = self._fix
        return 0.0 if f is None else max(0.0, self._path - f.path) + f.dr0

    @property
    def sigma_xy(self) -> float:
        f = self._fix
        return SIGMA_LOST_M if f is None else f.sigma_xy + self._dr() * DRIFT_XY_PER_M

    @property
    def sigma_yaw(self) -> float:
        f = self._fix
        return math.pi if f is None else f.sigma_yaw + self._dr() * DRIFT_YAW_PER_M

    def _pushable(self) -> bool:
        """最近一帧能不能拿此刻的里程往前推(配上了里程、同一段、推算没超上限)。"""
        f = self._fix
        return (f is not None and f.odom is not None and self._odom is not None
                and f.epoch == self._epoch and self._dr() <= DR_MAX_M)

    def estimate(self, odom: tuple[float, float, float]) -> LocEstimate | None:
        f, m = self._fix, self._map
        if f is None or m is None:
            return None
        if self._pushable():
            x, y, yaw = compose(f.T, odom)
        else:
            x, y, yaw = f.pose
        return LocEstimate(map_id=m[0], map_version=m[1], x=x, y=y, yaw=yaw,
                           sigma_xy_m=self.sigma_xy, sigma_yaw_rad=self.sigma_yaw,
                           source=self.source)

    def why_not(self, odom_ok: bool) -> str:
        why = self._why_not(odom_ok)
        if why and self.find_note:
            return f"{self.find_note}({why})"
        return why

    def agrees(self, odom: tuple[float, float, float], pose: tuple[float, float, float], *,
               near_m: float = 1.0, near_rad: float = math.radians(25.0)) -> bool:
        """定位器此刻在出位置(信不信都算,:data:`FRESH_S` 内收到过)、按里程推到现在跟 ``pose`` 差不到
        ``near_m``、``near_rad``(W68:自动找到的跟它一致就不打扰它重启)。"""
        f = self._fix
        if f is None or self._now() - f.at > FRESH_S:
            return False
        est = self.estimate(odom)
        return (est is not None and math.hypot(est.x - pose[0], est.y - pose[1]) <= near_m
                and abs(math.remainder(est.yaw - pose[2], 2 * math.pi)) <= near_rad)

    def _why_not(self, odom_ok: bool) -> str:
        if not self._connected:
            return "定位器未连接"
        if self._map is None:
            return "没有加载地图"
        if self._prior_ok != self._map:
            return f"定位器无法切换此地图的先验:{self._prior_err}" if self._prior_err \
                else "定位器在换图"
        if self._fatal and self._candidate is None:
            return f"定位严重异常(已锁存):{self._fatal};请重新设位置"
        if self._state in ("initializing", "lost"):
            what = "还在初始化" if self._state == "initializing" else "说定位丢了"
            return f"定位器{what}" + (f":{self._state_reason}" if self._state_reason else "")
        if self._reloc is not None:
            return "定位器在按人给的位置重定位" if self._reloc[1] else "定位器在重定位"
        if self._wrong_map:
            return "定位器在别的图上"
        if self.rtk_disagree:
            return self.rtk_disagree
        if self.scan_disagree:
            return self.scan_disagree
        f = self._fix
        if f is None:
            return "定位器还未提供出位置"
        if self._off_why:
            return self._off_why
        if self._settle > 0:
            return self._settle_why
        if self._session is None:
            return self._void_why
        now = self._now()
        age = now - f.born
        if age > FRESH_S and not (odom_ok and age <= DR_MAX_S and self._pushable()):
            if now - f.at > FRESH_S:
                return f"定位器 {now - f.at:.1f} 秒未发送位姿"
            return f"定位器给的位置是 {age:.1f} 秒前的(晚到或它自己在推算)"
        if self.sigma_xy > SIGMA_LOST_M:
            return f"定位偏差可能到 {self.sigma_xy:.1f} m"
        return self.budget_why()

    def ok(self, odom_ok: bool) -> bool:
        return not self.why_not(odom_ok)

    def _budget_note(self, f: _Fix) -> None:
        """每一帧:按上次绝对证据估此刻可能偏多少(位置、朝向分开),记最大的(只增不减);降级预算
        累计变差的时长、路程。"""
        a = self._abs
        self._abs_unpaired = False
        if a is None:
            return
        if f.odom is None:
            self._abs_unpaired = True                    # 这一帧算不了:不当正常
            return
        g, (e_pos, e_yaw) = a[0], a[2]
        if g.odom is None or f.epoch != g.epoch:
            self._abs_used = self._abs_yaw_used = math.inf
            self._abs_note = "里程断过,上次绝对核对推不过来了"
            return
        walked = max(0.0, f.path - g.path)
        turned = max(0.0, f.turned - g.turned)
        rl = compose(inverse(g.pose), f.pose)
        ro = compose(inverse(g.odom), f.odom)
        gap = math.hypot(rl[0] - ro[0], rl[1] - ro[1])
        gap_yaw = abs(_wrap(rl[2] - ro[2]))
        disp = math.hypot(ro[0], ro[1])
        used = e_pos + e_yaw * disp + gap + ODOM_DRIFT_FRAC * walked
        used_yaw = (e_yaw + gap_yaw + ODOM_YAW_DRIFT_PER_RAD * turned
                    + ODOM_YAW_DRIFT_PER_M * walked)
        if used > self._abs_used or used_yaw > self._abs_yaw_used:
            self._abs_used = max(self._abs_used, used)
            self._abs_yaw_used = max(self._abs_yaw_used, used_yaw)
            self._abs_note = (f"上次绝对核对({a[1]})之后走了 {walked:.1f} m、转了 "
                              f"{math.degrees(turned):.0f}°,定位器跟里程差 {gap:.2f} m / "
                              f"{math.degrees(gap_yaw):.1f}°")
        # 降级预算(设计 §6.3):这一帧在推算、或 σ 过线 → 累计
        prev, self._deg_prev = self._deg_prev, (f.at, f.path)
        if prev is not None and (f.at - f.born > DEGRADED_DR_S
                                 or f.sigma_xy > SIGMA_DEGRADED_M):
            self._deg_s += min(1.0, max(0.0, f.at - prev[0]))
            self._deg_m += max(0.0, f.path - prev[1])

    def _abs_reset(self, f: _Fix, why: str, kind: str, *,
                   base: dict[str, float] | None = None) -> None:
        """新的绝对证据(``kind`` 见 :data:`PROVISIONAL_EVIDENCE_ERR`):预算从这一帧重算,起始值是证据
        本身的误差(``base`` = 代理重启前接着用的那份)。"""
        e = evidence_err(kind)
        self._abs = (f, why[:60], (e.position_m, e.yaw_rad))
        self._abs_used, self._abs_yaw_used = e.position_m, e.yaw_rad
        self._deg_s = self._deg_m = 0.0
        self._deg_prev = None
        self._abs_unpaired = False
        if base is not None:
            self._abs = (f, why[:60], (base["pos"], base["yaw"]))
            self._abs_used, self._abs_yaw_used = base["pos"], base["yaw"]
            self._deg_s, self._deg_m = base["deg_s"], base["deg_m"]

    def budget_state(self) -> dict[str, float]:
        """此刻的预算消耗(记盘、诊断用)。"""
        return {"pos": self._abs_used, "yaw": self._abs_yaw_used, "deg_s": self._deg_s,
                "deg_m": self._deg_m}

    def budget_why(self) -> str:
        """预算不正常的说明(用完了、算不了、没有锚);正常回空串。没有会话时不归这里管。"""
        if self._session is None or not self._budget_on:
            return ""
        if not self._odometry:
            return "没有接里程:绝对锚预算算不了(不信)"
        if self._abs is None:
            return "没有有效的绝对锚(预算无从算起):停下重新核对"
        if self._abs_unpaired:
            return "这一帧配不上里程:绝对锚预算算不了"
        if self._abs_used > ABS_BUDGET_M:
            return (f"绝对锚预算用完:{self._abs_note},位置可能偏 {self._abs_used:.2f} m"
                    f"(上限 {ABS_BUDGET_M:g} m,暂定):停下重新核对")
        if self._abs_yaw_used > ABS_BUDGET_RAD:
            return (f"绝对锚朝向预算用完:{self._abs_note},朝向可能偏 "
                    f"{math.degrees(self._abs_yaw_used):.1f}°"
                    f"(上限 {math.degrees(ABS_BUDGET_RAD):.1f}°,暂定):停下重新核对")
        if self._deg_s > DEGRADED_MAX_S or self._deg_m > DEGRADED_MAX_M:
            return (f"降级预算用完:这一段可信期里定位变差累计 {self._deg_s:.0f} s、"
                    f"{self._deg_m:.1f} m(上限 {DEGRADED_MAX_S:g} s、{DEGRADED_MAX_M:g} m,暂定):"
                    "停下重新核对")
        return ""

    def budget_pose(self) -> RenewTicket | None:
        """预算不正常、等运行时重新核对的那一帧(核对结论只对它有效);没在等回 ``None``。配不上
        里程的那一帧不请(下一帧配上再说)。"""
        f = self._fix
        if (f is None or self._session is None or not self.budget_why() or f.odom is None
                or not self._odometry):
            return None
        return RenewTicket(self._session, self._map, self.pose_gen, f)

    def renew_absolute(self, ticket: RenewTicket, why: str) -> bool:
        """运行时停下来点云核过 ``ticket`` 那一帧(评审 P5-I2):会话、图、位姿世代都没变,定位器
        此刻给的位置跟那一帧差不出 :data:`RENEW_STILL_M` / :data:`RENEW_STILL_RAD`,才拿**那一帧**
        当新锚(之后定位器再挪,照样算进预算)。否则不算,回假。"""
        f, t = self._fix, ticket
        if (f is None or self._session is None or t.session != self._session
                or t.map_ref != self._map or t.gen != self.pose_gen or self._fatal
                or t.fix.odom is None or f.odom is None or f.epoch != t.fix.epoch):
            log.warning("重新核对的结论作废(会话、图或位姿世代变了):%s", why)
            return False
        if (math.hypot(f.pose[0] - t.fix.pose[0], f.pose[1] - t.fix.pose[1]) > RENEW_STILL_M
                or abs(_wrap(f.pose[2] - t.fix.pose[2])) > RENEW_STILL_RAD):
            log.warning("重新核对的结论作废(核的时候定位器给的位置变了):%s", why)
            return False
        was = self.budget_why()
        self._abs_reset(t.fix, why, "renew")
        self._budget_note(f)
        if was:
            log.warning("绝对锚预算重算:%s", why)
        self._save_keep()
        return True

    def degraded(self, odom_ok: bool) -> str:
        """可信、但变差了(对账 S6):在拿里程推算(这一帧的位置过了 :data:`FRESH_S`:晚到,或定位器自己
        在推),或者 σ 过 :data:`SIGMA_DEGRADED_M`。回原因;没变差、不可信(导航本来就停)回空串。变差过
        的 :data:`DEGRADED_HOLD_S` 内照样算(说法后面带「刚变差过」)。"""
        if not self.ok(odom_ok):
            return ""
        now, f = self._now(), self._fix
        why = ""
        if f is not None and now - f.born > DEGRADED_DR_S:
            why = f"在拿里程推算(定位器的位置是 {now - f.born:.1f} 秒前的)"
        elif self.sigma_xy > SIGMA_DEGRADED_M:
            why = f"定位偏差可能到 {self.sigma_xy:.2f} m"
        if why:
            self._degraded = (now, why)
            return why
        if self._degraded is not None and now - self._degraded[0] < DEGRADED_HOLD_S:
            return f"{self._degraded[1]}(刚变差过)"
        return ""

    def quality(self, odom_ok: bool) -> float:
        if not self.ok(odom_ok):
            return 0.0
        return max(0.0, 1.0 - self.sigma_xy / SIGMA_LOST_M)

    def to_wire(self, odom_ok: bool) -> dict[str, Any]:
        out = {"source": self.source, "anchored": self.anchored,
               "sigma_m": round(self.sigma_xy, 2), "reason": self.why_not(odom_ok),
               "localizer": "bridge"}
        if self._session is not None:
            out["session"] = self._session               # V0.2.1 §4(老站点不认,不碍事)
        if self._icp is not None:
            out["icp_quality"] = round(self._icp, 2)     # 工单 11(老定位器不报就不带)
        degraded = self.degraded(odom_ok)
        if degraded:
            out["degraded"] = degraded                   # 对账 S6:自动走限着速(老站点不认,不碍事)
        if self.unconfirmed:
            # 用户 11-27:位置可疑、等人确认(老站点不认,不碍事)
            out["unconfirmed"] = self.unconfirmed
            if self.rival is not None:
                out["rival"] = self.rival
        return out

    def health(self) -> Any:
        """升级前检查的一项(W00c6d):连着、新鲜、没丢定位。"""
        from nexwar_agent.release_precheck import SourceCheck
        why = self.why_not(self._odom is not None)
        return SourceCheck("定位器", not why, why or "连着、定位可信")

    async def relocalize(self, map_ref: tuple[str, str], pose: tuple[float, float, float],
                         sigma_xy: float = RELOC_SIGMA_M, *, human: bool = True,
                         trusted: bool = False, evidence: str = "") -> str:
        """请定位器按给的位姿(初值)重定位。收下回空串;否则回拒绝原因。收敛看之后的帧(带这次的
        ``reloc_id`` 那一帧按跳变稳下来)。

        请求号**发出去之前**就登记:回复跟那一帧挨着到的时候,那一帧可能先被读进来。

        **锚也在发出去之前就换成给的这个位置**(W35 外审 I1):原来等回执回来才换,回执之前到的那一帧
        和后面几帧稳定帧是按旧锚(或者没有锚)核的 —— 错解已经认下了、通知了引擎,回执回来再换锚也不会
        重新核;下一帧可信的还会把刚换的锚盖成那个错解。没成(拒了、没回、没连上)就退回原来的锚;
        等回复的时候换了图,新图上不留这个锚。"""
        mine: list[int] = []
        kind = evidence if (not human and not trusted and evidence in MACHINE_EVIDENCE) else ""
        # 评审 P5-I4:人给的、没写证据种类的机器位置(包括里程接不上时按最后可信位置的重置)都只是先验
        unverified = not trusted and (human or not kind)
        before = (self._anchor, self._anchor_m, self._anchor_what, self._anchor_hold,
                  self._anchor_yaw)
        # T16:要重新设位置 = 当前位置不可信了 —— 发不发得出去都先作废当前会话(先撤销,再开候选)
        self._void("重新设位置,当前定位会话作废:等新位置核过", "reset_pose")

        def make(req: int) -> Relocalize:
            mine.append(req)
            self._reloc = (req, human)
            self._reloc_last = max(self._reloc_last, req)
            self.pose_gen += 1                           # 外审 R4:后台还没算完的核对作废
            now = self._now()
            self._anchor = _Fix(pose=(float(pose[0]), float(pose[1]), float(pose[2])),
                                sigma_xy=sigma_xy, sigma_yaw=0.0,
                                source=TRUSTED if trusted else GIVEN, at=now, born=now,
                                odom=self._odom, epoch=self._epoch, path=self._path, dr0=0.0,
                                kind=kind)
            if trusted:
                # 工单 27:从最后可信的位置按里程推过来的,位置、朝向都准:按紧的线核
                self._anchor_m, self._anchor_yaw = ANCHOR_TRUSTED_M, ANCHOR_TRUSTED_YAW_RAD
                self._anchor_what = "最后可信的位置(按里程推到现在)"
            else:
                # Phase 4:人给的位置是**先验范围**(V0.2.1 §7.1 R_HUMAN),不是证据;机器给的
                # (RTK、自动找位置)照旧 3 m
                self._anchor_m = max(HUMAN_PRIOR_M if human else ANCHOR_M, 3 * sigma_xy)
                self._anchor_yaw = ANCHOR_YAW_RAD
                self._anchor_what = "人给的位置" if human else "重定位给的位置"
            self._anchor_hold = req
            self._reloc_area = (req, self._anchor.pose, self._anchor_m)
            self._need_verify = unverified
            self._verified, self.verify_want, self.verify_note = None, None, ""
            self._off_why = ""
            self.scan_disagree = ""                  # 新请了一次:点云套图的结论等它稳下来再核
            self.find_note = ""
            if human:
                self.unconfirmed, self.rival = "", None   # 用户 11-27:人给了位置就不再可疑
            self._save_keep()
            return Relocalize(req=req, map_id=map_ref[0], map_version=map_ref[1], x=pose[0],
                              y=pose[1], yaw=pose[2], sigma_xy=sigma_xy, human=human,
                              radius_m=0.0 if trusted else self._anchor_m)
        def undo() -> None:
            """这次没成:请求不等了;锚还是这次给的那个(没被换图清掉、没被更新的请求换掉)就退回去。"""
            self._forget_reloc(mine)
            if mine and self._anchor_hold == mine[0]:
                (self._anchor, self._anchor_m, self._anchor_what, self._anchor_hold,
                 self._anchor_yaw) = before
                self._off_why = ""
                self._save_keep()
        try:
            r = await self._ask(make, RELOC_TIMEOUT_S)
        except LocalizerUnavailable as exc:
            undo()
            return f"localizer_unavailable: {exc}"
        except asyncio.TimeoutError:
            undo()
            return f"localizer_unavailable: 定位器 {RELOC_TIMEOUT_S:g} 秒未返回"
        if self._map != map_ref:
            undo()
            return "busy: 等定位器回复的时候换了图"
        if not r.ok:
            undo()
            return f"localizer_refused: {r.reason}"[:200]
        return ""

    async def reset(self) -> None:
        """丢定位后引擎要重置(W08 决定 4:``reset_localization`` 的真实现):请定位器在最后可信的
        位置附近重定位。没有可信过的位置、不在线、拒了都只记日志 —— 引擎接着等定位回来。"""
        g, m = self._good, self._map
        if self.rtk_disagree:
            # RTK 说它不对:按 RTK 的位置重定位归代理的 RTK 核对那一路,这里不按(可能是错的)最后可信
            # 位置再请一次、盖掉那一路(W09e 内审应修 2)
            log.info("丢定位后的重置:RTK 说定位器不对,按 RTK 那一路重定位,这里不请")
            return
        if self.scan_disagree:
            # 点云套图说它锁错了(W41):最后可信的位置可能就是错解,不按它请;等人给位置
            log.info("丢定位后的重置:点云套图说定位器锁错了,不按最后可信的位置请")
            return
        if g is None or m is None:
            log.info("丢定位后的重置:没有可信过的位置,等定位器自己找回来")
            return
        lost_why = self.why_not(self._odom is not None)
        if self._state == "tracking" and self._reloc is None:
            log.info("丢定位后的重置(%s):定位器自己还在跟踪,先等 %g 秒,回来了就不重定位",
                     lost_why or "?", RESET_GRACE_S)
            if self._reset_task is None or self._reset_task.done():
                self._reset_task = asyncio.get_running_loop().create_task(
                    self._reset_later(m, self._now()))
            return
        await self._reset_now(m, lost_why)

    async def _reset_later(self, m: tuple[str, str], start: float) -> None:
        while True:
            await asyncio.sleep(RESET_POLL_S)
            if self._map != m or self._reloc is not None:
                return
            if self.ok(self._odom is not None):
                log.info("丢定位后的重置:等了 %.1f 秒定位回来了,不重定位", self._now() - start)
                return
            if self._now() - start >= RESET_GRACE_S:
                break
        await self._reset_now(m, self.why_not(self._odom is not None))

    async def _reset_now(self, m: tuple[str, str], lost_why: str) -> None:
        g = self._good
        if g is None or self._map != m:
            return
        if g.odom is not None and self._odom is not None and g.epoch == self._epoch:
            pose, trusted = compose(g.T, self._odom), True
        else:
            pose, trusted = g.pose, False
        log.info("丢定位后的重置(%s):请定位器在最后可信的位置 (%.2f, %.2f) 附近重定位",
                 lost_why or "?", pose[0], pose[1])
        why = await self.relocalize(m, pose, AUTO_RELOC_SIGMA_M, human=False, trusted=trusted)
        if why:
            log.warning("丢定位后请定位器在 (%.2f, %.2f) 附近重定位,没成:%s", pose[0], pose[1], why)

    # ------------------------------------------------------------ 内部

    async def _ask(self, make: Callable[[int], Any], timeout_s: float) -> Any:
        if self.link is None:
            raise LocalizerUnavailable("没有本机桥")
        return await self.link.request(make, timeout_s)

    def _forget_reloc(self, mine: list[int]) -> None:
        if mine and self._reloc is not None and self._reloc[0] == mine[0]:
            self._reloc = None

    def _reset_fix(self) -> None:
        self._hist.clear()                               # 新的连接 / 图:跟前面的帧没法比(锁存不清)
        self._candidate = None
        self._conv = None
        self._fix = None
        self._wrong_map = False
        self._settle = 0
        self._settle_human = False
        self._off_why = ""
        self._win.clear()
        self._reloc = None
        self._stamp = None
        self._lags.clear()

    def _odo_at(self, t: float, tol: float | None) -> _Odo | None:
        """离 ``t`` 最近的里程样本(一样近取后来的);``tol`` 给了就要在这么近以内。"""
        best = None
        for s in self._odos:
            if best is None or abs(s.at - t) <= abs(best.at - t):
                best = s
        if best is None or (tol is not None and abs(best.at - t) > tol):
            return None
        return best

    def _pair(self, p: Pose, now: float, stamp: float) -> _Fix:
        """这一帧比平常晚到了多少,配那一刻的里程;再往前 ``meas_age_ms`` 是它最后一次真匹配上。"""
        lag = now - stamp
        self._lags.append((now, lag))
        while now - self._lags[0][0] > LAG_WINDOW_S:
            self._lags.popleft()
        late = lag - min(v for _, v in self._lags)
        t_pair = now - late
        age = p.meas_age_ms / 1000
        s = self._odo_at(t_pair, PAIR_TOL_S)
        seg = -1
        if s is None:
            odom, epoch, path, dr0, turned = None, self._epoch, self._path, 0.0, self._turned
        else:
            odom, epoch, path, turned, seg = s.pose, s.epoch, s.path, s.turned, s.seg
            m = self._odo_at(t_pair - age, None) if age > 0 else s
            dr0 = max(0.0, path - m.path) if m is not None else 0.0
        return _Fix(pose=(p.x, p.y, p.yaw), sigma_xy=p.sigma_xy, sigma_yaw=p.sigma_yaw,
                    source=p.source, at=now, born=t_pair - age, odom=odom, epoch=epoch,
                    path=path, dr0=dr0, turned=turned, seg=seg)

    def _trusted(self, f: _Fix) -> bool:
        # RTK 说它不对的时候不算「可信」:不然最后可信的位置一路跟着错的走,丢定位后的自动重定位
        # 又把它拉回错处(W09e 内审应修 2)
        return f.sigma_xy <= SIGMA_LOST_M and self._state not in ("initializing", "lost") \
            and not self.rtk_disagree and not self.scan_disagree

    @property
    def busy(self) -> bool:
        """正在重定位、或重定位 / 跳变之后还在等稳定(W09e:这时候不拿 RTK 核对)。稳住了但跟锚对不上
        (W35)不算:它不会自己好,RTK 核对要能来救。"""
        return self._reloc is not None or (self._settle > 0 and not self._off_why)

    def _set_good(self, f: _Fix) -> None:
        self._good = f
        if self._anchor_hold is not None:
            return                               # 刚给的锚还没人按它稳下来过:不许盖(W35 外审 I1)
        a = self._anchor
        if f.odom is None and a is not None and a.odom is not None and a.epoch == f.epoch:
            return                               # 这一帧没配上里程:留着同一段里能推的那个(对账 S1)
        self._anchor = f
        # 工单 27:最后可信的位置按里程推过来很准,按紧的线核
        self._anchor_m, self._anchor_what = ANCHOR_TRUSTED_M, "最后可信的位置"
        self._anchor_yaw = ANCHOR_TRUSTED_YAW_RAD
        self._save_keep(force=False)

    def _off_anchor(self, new: _Fix) -> str:
        """稳下来的这一帧跟锚按里程推到现在的位置对不对得上;对不上(或没法比、不该照旧认)回一句说明,
        对得上回空串。没法比的时候怎么办见模块说明「没有能核的锚」(对账 S1)。"""
        if not self._odometry:
            return ""                            # 离线回放、没有里程:核不了(见 __init__)
        a = self._anchor
        if a is None or a.odom is None or a.epoch != new.epoch:
            if a is None and not self._unverified:
                return ""                        # 连上以后一直连续、代理手里也没有锚:照旧认(W34)
            if a is None:
                why = "代理手里没有可信过的位置"
            elif a.odom is None:
                why = f"{self._anchor_what}那会儿未匹配里程"
            else:
                why = f"里程断过(换了段),推不到{self._anchor_what}"
            did = "跳过(或重定位过)" if self._unverified else "刚连上"
            return f"定位器{did},{why},无法核对它稳住的地方:请重新设位置"
        if new.odom is None:
            return f"定位器稳住了,此帧未匹配里程:等配上了再跟{self._anchor_what}核对"
        want = compose(a.T, new.odom)
        if a.source == GIVEN:
            # 给的朝向可能偏几十度:拿它推「往哪走了」会越走越偏(2026-10-13 回放:给偏 45°、边走边
            # 收敛到真实位置的那一趟被冤枉了)。只比离给的位置多远,里程挪了多远就放宽多远
            gap = max(0.0, math.hypot(new.pose[0] - a.pose[0], new.pose[1] - a.pose[1])
                      - math.hypot(new.odom[0] - a.odom[0], new.odom[1] - a.odom[1]))
        else:
            gap = math.hypot(new.pose[0] - want[0], new.pose[1] - want[1])
        turn = abs(_wrap(new.pose[2] - want[2]))
        if gap > self._anchor_m + XCHECK_FRAC * max(0.0, new.path - a.path):
            bad = f"{gap:.1f} m"
        elif turn > self._anchor_yaw + ANCHOR_YAW_DRIFT_RPS * max(0.0, new.at - a.at):
            bad = f"朝向 {math.degrees(turn):.0f}°"
        else:
            return ""
        return (f"定位器稳住的地方跟{self._anchor_what}差 {bad},里程说机器人未这么动过:"
                "请重新设位置")

    def conflict_poses(self) -> tuple[tuple[float, float, float],
                                      tuple[float, float, float]] | None:
        """工单 10:稳住了但跟锚对不上时 → (定位器稳住的位置, 锚按里程推到现在的位置);
        别的时候 None。"""
        a = self._anchor
        if not self._off_why or not self._win or a is None or a.odom is None:
            return None
        new = self._win[-1]
        if new.odom is None or a.epoch != new.epoch:
            return None
        want = compose(a.T, new.odom)
        return (new.pose[0], new.pose[1], new.pose[2]), (want[0], want[1], want[2])

    def accept_localizer(self, why: str) -> bool:
        """工单 10:点云套图核过 —— 定位器稳住的地方比锚像得多:锚换成它(按紧的线核),解开「对不上」,
        下一帧接着稳下来。不在「对不上」里就什么都不做。"""
        if not self._off_why or not self._win:
            return False
        f = self._win[-1]
        self._anchor = f
        self._anchor_m, self._anchor_yaw = ANCHOR_TRUSTED_M, ANCHOR_TRUSTED_YAW_RAD
        self._anchor_what = "点云套图核过的位置"
        self._anchor_hold = None
        self._off_why = ""
        # Phase 4:两处比出来定位器那处更像 ≠ 独立核过(没查图上别处像不像):照样要核
        self._need_verify = True
        self._verified, self.verify_want = None, None
        log.warning("%s:信定位器稳住的位置", why)
        self._save_keep()
        return True

    # ------------------------------------------------------------ 锚记在盘上(对账 S1)

    def _save_keep(self, *, force: bool = True) -> None:
        """把锚写到盘上(没有锚、锚没配上里程就删掉)。``force`` 为假:按 :data:`KEEP_MOVE_M` 等几条
        攒着写(可信的帧一秒十帧)。写不进去只记日志 —— 重启后没有锚,按「没有锚」那条规矩办。"""
        if self._keep is None:
            return
        a, now = self._anchor, self._now()
        try:
            if a is None or a.odom is None or self._map is None:
                self._kept_fix = None
                self._keep.unlink(missing_ok=True)
                return
            p = self._kept_fix
            if not force and p is not None and p.epoch == a.epoch and p.source == a.source:
                if now - self._kept_at < KEEP_MIN_S:
                    return
                if (math.hypot(a.pose[0] - p.pose[0], a.pose[1] - p.pose[1]) < KEEP_MOVE_M
                        and abs(_wrap(a.pose[2] - p.pose[2])) < KEEP_TURN_RAD
                        and now - self._kept_at < KEEP_EVERY_S):
                    return
            what = self._anchor_what.removeprefix("代理重启前")
            body = {"version": KEEP_VERSION, "boot_id": self._boot, "map": list(self._map),
                    "pose": list(a.pose), "odom": list(a.odom), "sigma_xy": a.sigma_xy,
                    "source": a.source, "at": a.at, "anchor_m": self._anchor_m,
                    "anchor_yaw": self._anchor_yaw, "what": what}
            b = self.budget_state()
            if self._abs is not None and all(math.isfinite(v) for v in b.values()):
                body["budget"] = b                       # 评审 P5-I6:预算消耗跟锚一起记盘
            tmp = self._keep.with_name(self._keep.name + ".tmp")
            tmp.write_text(json.dumps(body, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self._keep)                  # 不 fsync:断电就是重开机,本来就不用
            self._kept_fix, self._kept_at = a, now
        except OSError as exc:
            log.warning("锚写不进 %s:%s(代理重启后没有锚可核)", self._keep, exc)

    def _load_keep(self) -> tuple[tuple[str, str], _Fix, float, float, str,
                                  dict[str, float] | None] | None:
        """读回代理重启前记下的锚:(哪张图, 锚, 位置那条线, 朝向那条线, 叫法)。没有、别的开机、坏了
        都是 None。"""
        if self._keep is None or not self._keep.exists():
            return None
        try:
            d = json.loads(self._keep.read_text(encoding="utf-8"))
            if d.get("version") != KEEP_VERSION or d.get("boot_id") != self._boot:
                log.info("盘上的锚不是这一次开机记的:不用")
                return None
            m = d["map"]
            if not (isinstance(m, list) and len(m) == 2 and all(isinstance(s, str) for s in m)):
                raise ValueError("map")
            pose, odom = _num3(d["pose"]), _num3(d["odom"])
            sigma, at, line = (_finite(d[k]) for k in ("sigma_xy", "at", "anchor_m"))
            source, what = d["source"], d["what"]
            if not (isinstance(source, str) and isinstance(what, str)) or sigma < 0 \
                    or line <= 0 or at > self._now():
                raise ValueError("source/what/sigma_xy/anchor_m/at")
            if "anchor_yaw" in d:
                yaw_line = _finite(d["anchor_yaw"])
                if yaw_line <= 0:
                    raise ValueError("anchor_yaw")
            else:
                # 外审 R2:老格式没记朝向线 —— 位置线是「最后可信的位置」那条就按它的朝向线,不放宽
                yaw_line = (ANCHOR_TRUSTED_YAW_RAD if line <= ANCHOR_TRUSTED_M + 1e-9
                            else ANCHOR_YAW_RAD)
            budget: dict[str, float] | None = None
            if "budget" in d:
                raw = d["budget"]
                budget = {k: _finite(raw[k]) for k in ("pos", "yaw", "deg_s", "deg_m")}
                if any(v < 0 for v in budget.values()):
                    raise ValueError("budget")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            log.warning("盘上的锚读不懂,不用:%s", exc)
            return None
        fix = _Fix(pose=pose, sigma_xy=sigma, sigma_yaw=0.0, source=source, at=at, born=at,
                   odom=odom, epoch=0, path=0.0, dr0=0.0)
        return (m[0], m[1]), fix, line, yaw_line, what, budget

    # ------------------------------------------------------------ 定位会话(epoch)

    @property
    def session(self) -> int | None:
        """已提交的定位会话编号;``None`` = 没有(只有候选在核,一律不可信)。"""
        return self._session

    def _commit_wait(self, new: _Fix) -> str:
        """候选(没有已提交的会话)稳住、按锚核过之后,还差什么才能提交;差不了回空串。会话里的复核、
        还在等重定位那一帧的不归这里管(那时本来就不提交)。"""
        if self._session is not None or self._reloc is not None:
            return ""
        if self._sessions.broken:
            return f"定位会话编号写不进盘,不开新会话:{self._sessions.broken}"
        r = self.rules
        tag = "" if r.calibrated else "(门槛暂定)"
        if not self._quality_ok(new):
            if self._state in ("initializing", "lost"):
                return f"定位器说{self._state}:候选不提交"
            return f"定位偏差可能到 {new.sigma_xy:.1f} m:候选不提交"
        left = r.confirm_s - (new.at - self._cand_at)
        if left > 0:
            return f"候选位置在核:还要稳 {left:.1f} 秒{tag}"
        if r.absolute and self._need_verify and not self._evidence(new):
            fn = self._verify_sync if self._verify_sync is not None else OFFLINE_VERIFY
            if fn is not None:
                ok, why = fn(new.pose)
                if ok:
                    self._verified = (self.pose_gen, new.pose)
                    self.verify_want, self.verify_note = None, ""
                else:
                    self.verify_note = why
        if r.absolute and not self._evidence(new):
            if self._need_verify:
                self.verify_want = (self.pose_gen, new.pose)
                self.verify_fix = new                # 第 4 轮 A6:被核那一帧(带配上的里程)
                note = f":{self.verify_note}" if self.verify_note else ""
                who = "人给的位置" if self._settle_human or self._anchor_m >= HUMAN_PRIOR_M \
                    else "给的位置(不是绝对证据)"
                return (f"{who}只当先验(在 {self._anchor_m:.0f} m 范围里找),"
                        f"候选等独立核对{note}")
            return ("代理手里没有能核绝对位置的锚(刚起来、或没可信过;只有里程一致不算):"
                    "请重新设位置")
        return ""

    def _quality_ok(self, f: _Fix) -> bool:
        """候选那一帧的质量(§5 第 2 条):σ 在线内、定位器没说丢。RTK / 点云套图说不对不在这儿卡 ——
        提交以后 ``why_not`` 照样因它们不可信;在这儿卡的话,它们要等候选核完才核,互相等死。"""
        return f.sigma_xy <= SIGMA_LOST_M and self._state not in ("initializing", "lost")

    def _evidence(self, new: _Fix) -> str:
        """这一轮候选有没有绝对位置证据(已按 ``_off_anchor`` 核过之后调):接着已验证会话的锚
        (``continuation``)、人给的先验经独立核对(``verified``,Phase 4)、机器给的位置(``prior``:
        RTK、全图找到的);没有回空串。"""
        a = self._anchor
        if a is None:
            return ""
        if self._need_verify:
            v = self._verified
            if (v is not None and v[0] == self.pose_gen
                    and math.hypot(new.pose[0] - v[1][0], new.pose[1] - v[1][1]) <= ANCHOR_TRUSTED_M
                    and abs(_wrap(new.pose[2] - v[1][2])) <= ANCHOR_TRUSTED_YAW_RAD):
                return "verified"
            return ""
        if a.source == GIVEN:
            # 机器给的:按证据种类(RTK 独立;全图找到、套图跟 3D 共用雷达);没种类的走上面的核对
            return a.kind if a.kind in MACHINE_EVIDENCE else ""
        if a.source == FOUND:
            return "search"
        if not self._odometry or a.odom is None or new.odom is None or a.epoch != new.epoch:
            return ""                                # 里程接不上:可信过的位置推不过来
        return "continuation"

    def confirm_verified(self, gen: int, pose: tuple[float, float, float], why: str) -> bool:
        """Phase 4:运行时独立核对过 ``pose``(世代 ``gen`` 时请的)。世代变了(又设过位置、换过图)、
        定位器此刻已离开那里 → 不算,回假。"""
        f = self._fix
        if gen != self.pose_gen or f is None or not self._need_verify:
            return False
        if (math.hypot(f.pose[0] - pose[0], f.pose[1] - pose[1]) > ANCHOR_TRUSTED_M
                or abs(_wrap(f.pose[2] - pose[2])) > ANCHOR_TRUSTED_YAW_RAD):
            return False
        self._verified = (gen, (float(pose[0]), float(pose[1]), float(pose[2])))
        self.verify_want, self.verify_note = None, ""
        log.warning("候选位置独立核过(%s):可以提交", why)
        return True

    def verify_failed(self, gen: int, why: str) -> None:
        """Phase 4:没核过(说不准、两处都像、没有点云……):候选照旧不提交,原因给人看;运行时过一会儿
        再核。"""
        if gen == self.pose_gen and self._need_verify:
            if why != self.verify_note:
                log.warning("候选位置独立核对没过:%s", why)
            self.verify_note = why

    def confirm_found(self, pose: tuple[float, float, float]) -> bool:
        """自动找位置找到了 ``pose``、跟定位器此刻给的一致、没有另一处也很像(调用方核过):没有已提交
        会话、候选卡在「没有能核绝对位置的锚」时,拿定位器此刻这一帧当锚(来源 :data:`FOUND`,按紧的线
        核),下一帧接着提交。别的时候什么都不做,回假。"""
        f = self._fix
        if self._session is not None or self._reloc is not None or f is None or f.odom is None:
            return False
        if math.hypot(f.pose[0] - pose[0], f.pose[1] - pose[1]) > ANCHOR_TRUSTED_M:
            return False
        self._anchor = replace(f, source=FOUND)
        self._anchor_m, self._anchor_yaw = ANCHOR_TRUSTED_M, ANCHOR_TRUSTED_YAW_RAD
        self._anchor_what = "自动找位置找到的位置"
        self._anchor_hold = None
        self._off_why = ""
        log.warning("自动找位置找到的位置跟定位器给的一致:当绝对位置证据,候选接着核")
        self._save_keep()
        return True

    def moved_unobserved(self, why: str) -> None:
        """D53 / T11:机器人可能被搬动过,而腿式里程、定位器都不一定看得出来(被抱起来、翻倒)。
        证明不了位置还有效 → 会话作废(撤许可),旧的锚和参照位置都不能再当证据(连盘上的一起删),
        之后的帧当候选从头核(要独立核对)。"""
        log.warning("机器人可能被搬动过(%s):定位会话作废,旧锚不再当证据", why)
        self._ref = self._good = self._anchor = None
        self._anchor_m, self._anchor_what = ANCHOR_M, "最后可信的位置"
        self._anchor_yaw = ANCHOR_YAW_RAD
        self._anchor_hold = None
        self._save_keep()
        self._void(f"机器人可能被搬动过:{why}", "moved")

    def _void(self, why: str, kind: str = "unknown") -> None:
        """当前会话作废(不锁存):之后的帧当候选从头核。``kind`` 给影子判历史锚点留不留(第 4 轮)。"""
        if self._session is not None:
            log.warning("定位会话 %d 作废:%s", self._session, why)
        self._session = None
        self._void_why = why
        self.void_kind = kind
        if self.on_void is not None:
            try:
                self.on_void(why)
            except Exception:                        # 撤销那头坏了不许把作废也带走
                log.exception("会话作废时撤销运动许可出错")

    # ------------------------------------------------------------ 严重异常(FATAL)

    def _fatal_check(self, p: Pose, stamp: float, now: float, commit: bool) -> str:
        """这一帧是不是 FATAL(见模块说明);是回原因,不是回空串。"""
        k = self.kin
        tag = "" if k.calibrated else "(门槛暂定)"
        b = self._bounds
        if b is not None and not (b[0] - k.map_margin_m <= p.x <= b[2] + k.map_margin_m
                                  and b[1] - k.map_margin_m <= p.y <= b[3] + k.map_margin_m):
            return f"位置 ({p.x:.1f}, {p.y:.1f}) 越出地图范围{tag}"
        if commit or not self._hist:
            return ""                                # 重定位提交、新连接的第一帧:不比跳变
        if self._conv is not None:
            # Phase 4(评审 12-03):重定位收敛期分两种 ——
            # · 在先验范围内(给的半径 + 里程这期间挪过的 + 正常修正):定位器在找,不按相邻帧比;
            # · 到了范围外:**不单凭这个锁存**(候选收敛到范围外 → 按锚核不过、拒候选、扩大搜索或求助,
            #   见 ``_off_anchor``);范围外的帧之间再按能力上限比,还在不可解释地挪(发散)才是 FATAL
            g, r, _t_c, path_c = self._conv
            moved = max(0.0, self._path - path_c) if self._odometry else 0.0
            if math.hypot(p.x - g[0], p.y - g[1]) <= r + moved + k.allow_m:
                self._conv_out.clear()
                return ""
            out = self._conv_out
            while out and now - out[0][1] > k.window_s:
                out.popleft()
            why = self._kin(p, stamp, now, out, tag) if out else ""
            out.append((stamp, now, (p.x, p.y, p.yaw)))
            return f"重定位收敛到给的范围外以后,{why}" if why else ""
        return self._kin(p, stamp, now, self._hist, tag)

    def _kin(self, p: Pose, stamp: float, now: float,
             hist: deque[tuple[float, float, tuple[float, float, float]]], tag: str) -> str:
        """这一帧跟 ``hist`` 里每一帧比:超出能力上限的位移或转角回原因,没有回空串。"""
        k = self.kin
        for t0, n0, q in reversed(hist):                 # 从最近的一帧比起
            # 时间戳往前走就按时间戳算;钟拨过(往回跳)按收到的时间算 —— 不因此放过跳变
            dt = stamp - t0 if stamp > t0 else max(0.0, now - n0)
            d = math.hypot(p.x - q[0], p.y - q[1])
            lim = k.max_speed_mps * k.margin * dt + k.allow_m
            if d > lim:
                return f"{dt:.2f} 秒内位置挪了 {d:.1f} m(上限 {lim:.1f} m){tag}"
            turn = abs(_wrap(p.yaw - q[2]))
            lim = k.max_yaw_rate * k.margin * dt + k.allow_rad
            if turn > lim:
                return f"{dt:.2f} 秒内朝向转了 {math.degrees(turn):.0f}°{tag}"
        return ""

    def _latch(self, why: str) -> None:
        """锁存:当前这一轮作废,这一帧不采用;之后只有新的一轮重定位稳下来才取代。"""
        if not self._fatal or self._candidate is not None:
            log.error("定位严重异常,锁存:%s", why)
        self._fatal, self._candidate = why, None
        self._void(f"定位严重异常:{why}", "fatal")
        self._conv = None
        self._fix = None
        self._settle = 0
        self._off_why = ""
        self._win.clear()
        self._save_fatal()

    def _save_fatal(self) -> None:
        """未解决的锁存记在盘上(同一次开机、同一张图读回;V0.2.1 §4.4)。"""
        f = self._fatal_file
        if f is None:
            return
        try:
            if not self._fatal or self._map is None:
                f.unlink(missing_ok=True)
                return
            body = {"version": KEEP_VERSION, "boot_id": self._boot, "map": list(self._map),
                    "why": self._fatal.removeprefix("代理重启前")}
            tmp = f.with_name(f.name + ".tmp")
            tmp.write_text(json.dumps(body, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, f)
        except OSError as exc:
            log.warning("锁存写不进 %s:%s", f, exc)

    def _load_fatal(self) -> tuple[tuple[str, str], str] | None:
        f = self._fatal_file
        if f is None or not f.exists():
            return None
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("boot_id") != self._boot:
                return None
            m, why = d["map"], d["why"]
            if not (isinstance(m, list) and len(m) == 2 and all(isinstance(x, str) for x in m)
                    and isinstance(why, str) and why):
                raise ValueError("map/why")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            # 读不懂就不知道是哪张图的,挂不上;记错误日志
            # (已知局限:Phase 2 的会话计数器做 fail-closed)
            log.error("盘上的锁存读不懂,没法读回:%s", exc)
            return None
        return (m[0], m[1]), why

    def _send_prior(self) -> None:
        if not self._connected or self._map is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._prior_rejected = False
        if self.prior_task is not None and not self.prior_task.done():
            self.prior_task.cancel()
        self.prior_task = loop.create_task(self._prior(self._map, self._dir))

    async def _prior(self, ref: tuple[str, str], dir: str) -> None:
        """换先验:没回就再发(定位器可能在忙着载入上一张);拒了停(原因给人看),断了等连上再发。"""
        def make(req: int) -> SetPrior:
            return SetPrior(req=req, map_id=ref[0], map_version=ref[1], dir=dir)
        while self._connected and self._map == ref:
            try:
                r = await self._ask(make, PRIOR_TIMEOUT_S)
            except LocalizerUnavailable:
                return                               # 连上时再发
            except asyncio.TimeoutError:
                if self._map == ref:
                    self._prior_err = f"{PRIOR_TIMEOUT_S:g} 秒未返回,再发一次"
                continue
            if self._map != ref:
                return                               # 等回复的时候又换了图
            if r.ok:
                self._prior_ok, self._prior_err = ref, ""
            else:
                self._prior_err = r.reason or "未说为什么"
                self._prior_rejected = True
            return

    def _mismatch(self, new: _Fix) -> str:
        """这一帧跟窗口里的每一帧比:定位器的相对位移跟里程的对不对得上。对不上回一句说明,对得上
        (或没法比)回空串。"""
        while self._win and new.at - self._win[0].at > XCHECK_WINDOW_S:
            self._win.popleft()
        if new.odom is None:
            return ""
        for old in self._win:
            if old.odom is None or old.epoch != new.epoch:
                continue
            rl = compose(inverse(old.pose), new.pose)
            ro = compose(inverse(old.odom), new.odom)
            gap = math.hypot(rl[0] - ro[0], rl[1] - ro[1])
            turn_allow = min(XCHECK_TURN_MAX_M, XCHECK_TURN_M_PER_RAD * (new.turned - old.turned))
            if gap > XCHECK_M + XCHECK_FRAC * (new.path - old.path) + turn_allow:
                return f"位移差 {gap:.2f} m"
            turn = abs(_wrap(rl[2] - ro[2]))
            if turn > XCHECK_YAW_RAD:
                return f"朝向差 {math.degrees(turn):.0f}°"
        return ""

    def _jumped(self, new: _Fix, why: str, *, human: bool = False, seen: bool = True) -> None:
        """跳了(或刚连上、刚重定位):从这一帧起重新数;修正量的参照还是跳之前最后可信的那一帧
        (稳定期里又跳也不换)。``seen`` 为假 = 只是刚连上,不算定位器跳过(对账 S1)。"""
        self._settle = SETTLE_FIXES
        self._off_why = ""
        self._settle_why = why
        self._cand_at = new.at
        self._settle_human = self._settle_human or human
        self._unverified = self._unverified or seen
        self._win.clear()
        self._win.append(new)

    def _settled(self, new: _Fix) -> None:
        if self._session is None and self._reloc is None:
            try:
                self._session = self._sessions.allocate()
                self._alloc_err = ""
            except OSError as exc:
                self._void_why = self._alloc_err = f"定位会话编号写不进盘,不开新会话:{exc}"
                log.error("%s", self._void_why)
                return
            if self.on_commit is not None:
                try:
                    self.on_commit(self._session)
                except Exception as exc:
                    log.exception("定位会话 %d 的提交事务没做完", self._session)
                    self._session = None
                    self._void_why = f"定位会话提交没做完(导航 / 仲裁器没切过去):{exc}"
                    return
            log.info("定位会话 %d 提交(%s)", self._session, self._settle_why)
        ref, human = self._ref, self._settle_human
        ev = self._evidence(new) if self._anchor is not None else "首次连上"
        if ev != "continuation" and new.odom is not None:
            # Phase 5:这次提交有绝对证据(核过、机器给的、首次连上就信):预算从这里算(起始值是证据本身
            # 的误差);只是接着上一个会话的(里程推过来的)不重算
            self._abs_reset(new, ev or "提交", ev)
        elif ev == "continuation" and self._abs is None and self._kept_budget is not None \
                and self._anchor is not None and self._anchor.odom is not None:
            # 代理重启前的锚接续(评审 P5-I6):预算接着用记盘的那份(不补满),从那个锚往后算
            self._abs_reset(self._anchor, "代理重启前的锚", "", base=self._kept_budget)
            self._kept_budget = None
            self._budget_note(new)
        self._settle_human = False
        self._need_verify = False                    # 提交了:以后跟着可信的帧走
        self._verified, self.verify_want, self.verify_note = None, None, ""
        self._unverified = False                     # 按锚核过了(或一直连续、没有锚):从头记
        delta = None
        if ref is not None and ref.T is not None and new.T is not None and ref.epoch == new.epoch:
            delta = compose(new.T, inverse(ref.T))
        self._ref = new                              # 引擎挪过了:以后的修正量从这一帧算
        # 按给的锚核过、稳下来了:以后跟着可信的帧走。**只有这次请求的那一帧到过之后的稳定轮才算**
        # (W35 复查 R1):还在等那一帧(``_reloc`` 没清)时稳下来的是别的轮 —— 刚连上的普通帧、它
        # 自己跳了一下 —— 不许放手,不然锚被盖成那一轮的位置,真正那一帧来了按错的锚比。
        # 请求跟着连接一起没了(断开时 ``_reloc`` 清了)也算到头:连回来稳的那一轮放手。
        if self._reloc is None:
            self._anchor_hold = None
        self._conv = None                            # 收敛期到头:以后按相邻两帧比
        if self._fatal and self._candidate is not None:
            log.warning("新一轮重定位核过、稳下来了:取代锁存的那一轮(%s)", self._fatal)
            self._fatal, self._candidate = "", None
            self._fatal_restart = False
            self._save_fatal()
        self._offline_renew(new)
        if self._trusted(new):
            self._set_good(new)
        log.info("定位器稳下来了,修正量 %s%s", delta, "(人给的位置)" if human else "")
        if self.on_corrected is not None:
            self.on_corrected(delta, human)
