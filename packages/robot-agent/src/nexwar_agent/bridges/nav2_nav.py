"""``Nav2NavBackend``(W47,`docs/W47-导航换Nav2-设计.md`):规划、局部避障、脱困交给 Nav2,
代理还是总闸。

继承 :class:`PlannedNavBackend`:地图、区域、禁行区回退检查、空闲进禁行区、限速、定位看门都照旧;
换掉的只有「怎么走」:

- ``goto`` / ``return_to``:Nav2 就绪 → 把目标经转接节点交给 Nav2(``NavigateToPose``)。
  **没就绪(转接节点没连上、Nav2 没起来)→ 这一段退回自己的规划导航**,记一条日志、
  发 ``nav_fallback`` 事件。
- 每拍 :meth:`_drive`(走 Nav2 的那一段):

  1. 禁行区回退检查(机身 + σ + 刹车距离)照旧:压上 → 停、FAILED;快碰到 → 这一拍刹住
     (Nav2 的地图里禁行区是致命格,它自己会绕开)。
  2. Nav2 报的目标结果:成功 → SUCCEED;中止、拒绝、被取消 → FAILED,原因写清楚。
  3. 转接节点断了、Nav2 不就绪了 → FAILED(引擎重试那一段时会退回自己的规划)。
  4. 取 Nav2 最新的速度(太旧就发零),按限速(任务、全狗、定位变差、禁行区)截,按死区整形;
     过守卫:**只拦雷达真看到的挡**。看不见的格子由 Nav2 的代价地图管 ——
     「看不见当挡」是 10-28 一串起不了步的根。

- 每拍把时钟、里程、实测速度、``map→odom``(定位可信才有)、新的感知栅格送给转接节点。
  Nav2 看到的跟守卫看到的是同一份,时间都在代理的钟上。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from nexwar_agent import obstacles as obstacles_mod
from nexwar_agent import option2 as option2_mod
from nexwar_agent import route_check, route_ident, route_task
from nexwar_agent.bridges.hal_nav import HalNavBackend
from nexwar_agent.bridges.planned_nav import PlannedNavBackend, _heading
from nexwar_contract import errcodes
from nexwar_contract.footprint import BASE_MARGIN, BODY_LEN, BODY_WID
from nexwar_contract.navbridge import MAX_GOAL_PATH
from nexwar_contract.obsbridge import pack_bits
from nexwar_contract.planning import costmap as cmod
from nexwar_contract.routenet import route
from nexwar_contract.zones import ZoneSet, point_in_polygon, segments_cross
from nexwar_patrol.backends.base import NavRequestError
from nexwar_patrol.protocol.nav_types import NavStatus, Pose

log = logging.getLogger(__name__)

#: Nav2 的速度这么久(秒)没更新就当没有,发零。
CMD_FRESH_S = 0.4
#: 交给 Nav2 的路网途经点沿路每隔多少米一个(W48)。
VIA_STEP_M = 1.0
#: 守卫拦住多久报一次「被挡」(秒);拦着的时候 Nav2 自己会等、退、重规划。
GUARD_REPORT_S = 5.0
#: 引擎按路长估超时:Nav2 不报路长,按直线距离乘这个。
PATH_FACTOR = 1.5
#: 真机能走起来的最低**命令**速度(2026-10-29 C40221 实测:前进、后退 0.13 m/s 以下只踏步不走;
#: 原地转比例 0.10 才实际转 0.069 rad/s,比例 0.10 = 命令 0.15 rad/s —— 11-02 工单 10:原来把实际
#: 转速 0.07 当命令门槛,等于不转)。HAL 报的死区比它小时按它整形。
MIN_TRAVEL_MPS = 0.13
MIN_TURN_RPS = 0.15
#: Nav2 的速度这么小以下才当 0(米/秒、弧度/秒);以上抬到死区(工单 10:原来死区一半以下清零,MPPI 在
#: 障碍边、收尾发的小速度全没了,机器人不动、Nav2「没进展」)。
DEBAND_FLOOR = 0.03
#: 送给 Nav2 的实测速度按位置变化算,低通的系数(每拍新的占多少)。
VEL_ALPHA = 0.5
#: 扫过区里有看不见的格子(两侧盲区)时最快多快(米/秒)。看不见的不当挡(10-28 一串起不了步),
#: 但快了不安全:2026-10-29 仿真里 1.0 m/s 时人从侧面横穿,5 次撞 5 次。降到这个速度,人一进前方
#: 视野守卫就看得见、停得住。
UNKNOWN_SLOW_MPS = 0.3
# ---- 外审 11-14、用户定:删掉贴墙软放行(原来挡的全在地图墙边就降速、少留余量放过去 —— 墙边的人、
#: 箱子也被当墙,定位偏了更说不准)。看得见的挡一律按全余量停。蠕行速度(遮挡限速的下限):真机前进
#: 低于 0.13 m/s 只踏步不走(10-29),0.15 离死区太近。
SOFT_CREEP_MPS = 0.2
#: 外审 11-14、用户定:两侧盲带(前后雷达都看不见)没有 10 s 以内的记忆不许转身 —— 先往看得清、没挡的
#: 一侧直着走这么远(一个车身长 0.93 m 再加视野边缘、栅格的余量:新位置的盲带每一格都在前 / 后雷达
#: 视野里过一遍;1.0 m 时车头角那一格还差一点),再转。前后都挪不了就停下报被挡。最多挪
#: :data:`LOOK_TRIES` 次,离上回挪的地方走出 :data:`LOOK_RESET_M` 才清零(Nav2 原地来回扭的时候
#: 别一回回自己往前挪下去),一次最多 :data:`LOOK_S` 秒。
LOOK_M = 1.2
LOOK_MPS = SOFT_CREEP_MPS
LOOK_S = 10.0
LOOK_TRIES = 2
LOOK_RESET_M = 3.0
#: 挪出去不到这么远(米)就被拦停的不算一次,隔 :data:`LOOK_RETRY_S` 秒再试(仿真 11-17 办公室种子 4:
#: 走廊尽头两次都在行人走到跟前时起步、一步没挪就被挡,次数用完;人走了盲带还拦着原地转,卡死)。
LOOK_MIN_M = 0.15
LOOK_RETRY_S = 2.0
#: 只差朝向的原地转:挪出去看清再倒回出发点,离出发点这么近算回来了(米)。
LOOK_BACK_TOL_M = 0.05
# ---- 看得清就快(决策 76,用户 2026-10-29:报警要 90 s 内到位;两侧盲区让 1.0 m/s 一律跑不安全)
#: 看得清、附近没有地图之外的东西时最快多快(米/秒;还受任务、站点、全狗限速管)。
V_FAST = 1.0
#: 导航 V1 第 1 节:遮挡限速(三类里的「看不见的区域主动限速」)。机身走廊旁边被挡住的阴影里可能冒出
#: 人(停车场两车之间、拐角):按算法限速。"E1" 按冒出点离机身多远分档;"E2" 按「反应 + 刹车」在冒出点
#: 之前停得住;"" 关掉。仿真 runs/nav-sweep-phys-1107(DE1 / DE2 组)比完定。
OCC_ALGO = "E2"
#: 现场换遮挡限速算法(真机 11-20 商场两边货架、柱子,阴影一直在,一路 0.19 m/s):
#: ``NEXWAR_NAV_OCC`` = ``E2``(默认)/ ``E1`` / ``off``。关掉是安全取舍,由现场的人定。
OCC_ALGOS = {"E2": "E2", "E1": "E1", "off": ""}
#: 限速变了多少(米/秒)或者原因换了,记一行日志。
CAP_LOG_STEP = 0.05
#: E1:看走廊两边横向这么远(米)以内的阴影;离机身 < 1 m 限 0.2、< 2 m 限 0.4。
OCC_E1_SIDE_M = 1.5
OCC_E1_TIERS = ((1.0, 0.2), (2.0, 0.4))
#: E2:看横向这么远以内的阴影;人冒出来到守卫叫停按 OCC_REACT_S 算,停在冒出点前 OCC_E2_MARGIN_M。
#: 2.0 m(仿真 DE3):1.0 m 时 ab_parking s33 人从横向 1.46 m 外的车后冒出没限速、撞上;2.0 m 时
#: 人/车 200 趟 0 碰撞,「必须通过」205/270(D 不限 207)。
OCC_E2_SIDE_M = 2.0
OCC_REACT_S = 0.5
OCC_E2_MARGIN_M = 0.1
#: 机身自己的盲带(前雷达贴脸看不见的那一截)不算阴影:机头前这么远(米)以外才算。
OCC_SELF_BLIND_M = 0.05
#: 最近这么多秒(秒)里看见过的格子不算阴影(再久人就可能走进去了)。
OCC_MEMORY_S = 2.0
#: 雷达视野(C40221 实测 obs-3f4,``runs/field-c40221/static-tests/``):机头 / 机尾外 ±OCC_FOV_HALF_M,
#: 每往外 1 m 加宽 OCC_FOV_SLOPE。**阴影只算视野里被挡住的**;视野外的(机身两侧的盲区)永远看不见,
#: 归守卫按「看不见当挡」管 —— 当成阴影的话真机永远压在蠕行,越慢越看不见、出不来。
OCC_FOV_HALF_M = 0.6
OCC_FOV_SLOPE = 0.9
#: 感知不新鲜、没配避障时最快多快。
V_BASE = 0.6
#: 看到地图之外的东西(人、箱子)时最慢降到多少。
VIS_SLOW_MPS = 0.3
#: 前方这么远、机身两边各外扩这么宽的范围里找地图之外的东西。
VIS_LOOK_M = 3.0
VIS_SIDE_M = 2.0
#: 地图之外的东西(人、箱子;感知分不出是不是人,一律当人)离机身多近降到多快(米, 米/秒),
#: 从近往远查,都不够近就 :data:`V_FAST`(用户 2026-11-03:「速度提高到 1.0,周围 2 m 有人降到 0.6,
#: 1 m 以下 0.3」;原来是 0.6 m 处 0.3 到 3 m 处 1.0 的斜线)。
VIS_TIERS = ((1.0, VIS_SLOW_MPS), (2.0, 0.6))
#: 看到的挡离地图上的墙这么近,当成墙(墙不会动,窄门、走廊不拖慢)。
STATIC_NEAR_M = 0.2
#: 机头前这一段真雷达本来就看不见(2026-10-08 实测约 0.47 m):前方看得清多远从这之外算「看不见」。
FRONT_BLIND_M = 0.5
#: 停下来以后离前方第一处挡或看不见的地方至少还留多少(米)。
CLEAR_MARGIN_M = 0.3
#: MPPI 倒车上限跟前进上限之比(``deploy/nav2/params.yaml`` 的 ``-vx_min / vx_max``,测试核着)。
#: MPPI 收到限速时按同一比例缩倒车上限(复查 P3):限速 0.2 时它最多倒 0.06,低于死区。
MPPI_REVERSE_RATIO = 0.3
#: 离目标这么近(米,= Nav2 的 xy_goal_tolerance)只差朝向的,代理自己原地转,不交给 Nav2(11-02 工单 11:
#: Smac Lattice 对「原地换朝向」规划不出路,60 s 不动)。
TURN_ONLY_M = 0.2
#: Nav2 一会儿就好的「未就绪」(刚中止完、在取消上一个目标;动作状态在同步):等这么久(秒)再决定退不
#: 退回自己的规划导航(W70,2026-11-03 C40221:中止后马上回原点,退回去倒退 1.3 m、停 20 s)。
NAV2_SETTLE_S = 10.0
#: 导航 V1 第 2 节:出发前等转接节点回路线最多多久(秒;Smac 规划一般 < 1 s);等不到就不查了。
PLAN_WAIT_S = 3.0
#: SF10(开发阶段 4):Nav2 规划器自己最多搜 5 s;:data:`PLAN_WAIT_S` 没等到的,同一个请求再等这么久
#: (合计 6 s)。再不回就按「超时」**拒绝出发**(不再按「没查成」放行),不是只把超时拉长。
PLAN_LATE_S = 3.0
#: SF10/SF6(开发阶段 4):路线没查成的几种原因 → 拒绝时报的失败码。全都**不派发**(未验证的路线不交给
#: Nav2 执行),都不是最终失败(``final=False``:规划器忙、代价图在变,可以等一会儿再派 / 重规划)。
UNVERIFIED_CODES = {
    "route_check_timeout": "nav_unavailable",     # 规划器没在时限里回
    "no_route": "goal_unreachable",               # 规划器说没路
    "route_check_unavailable": "nav_unavailable", # 转接节点不支持规划请求 / 没有地图
    "route_check_error": "nav_unavailable",       # 查的时候出错
    "route_check_stale_session": "nav_unavailable",  # 查的时候定位会话切了(查的是旧坐标系)
    "route_check_stale_map": "nav_unavailable",   # SF10 原型:查的时候地图换了
}
#: SF10 原型(DEV-41):路线身份对不上而拦下、或者重查以后接着走,一次 goto 里最多重查这么多回,
#: 再不行就停下判失败(不让「拦 → 重查 → 拦」一直转)
ROUTE_GATE_RECHECKS = 4
PLAN_POLL_S = 0.02
#: 等规划、查路线、找绕路的时候,后台每这么久送一拍时钟、里程(真机 11-20:重新查路线卡在一拍里 2 s 多,
#: 转接节点判「代理未在送时钟」= Nav2 未就绪,关了退回就直接失败)。
FEED_WAIT_S = 0.1
NAV2_SETTLE_POLL_S = 0.2
#: 「代理未在送时钟」(2026-11-03 11:58:01:处理中止那一拍卡了 2 s 多):等的时候自己先送上时钟。
NAV2_TRANSIENT = ("取消上一次", "动作状态同步", "未在送时钟")
#: 原地转转到差这么多(弧度,约 3°)算到(W70,2026-11-03 C40221:原来 0.15,原点朝向每次差 8–10°)。
TURN_DONE_RAD = 0.05
#: 转过头了(误差变号)、差得不到这么多也算到:运控有死区、有延迟,不来回摆。
TURN_OVERSHOOT_RAD = 0.1
#: Nav2 到了 xy 容差、朝向差过这么多才由代理接过来原地转(≈ Nav2 的 yaw_goal_tolerance)。
TURN_TAKEOVER_RAD = 0.15
#: 离终点这么近(米)以后,:data:`NEAR_STALL_S` 秒没再靠近 :data:`NEAR_PROGRESS_M`:终点多半贴着障碍、
#: 在 Nav2 的致命带里,它进不了到点范围,只会前后来回(W70,11-03 17:16 商场 P8:离终点 0.3 m 来回
#: 2 分钟,日志一行都没有)。就停在这儿算到(差朝向的先原地转),留话说差多少。巡逻点差半米可以接受。
NEAR_GOAL_M = 0.5
NEAR_STALL_S = 15.0
NEAR_PROGRESS_M = 0.05
#: W72(用户 11-03:导航卡住几十秒要给站点告警,恢复了只留记录):离终点还远,这么多秒既没向终点靠近
#: :data:`NAV2_PROGRESS_M`、也没离开原地 :data:`NAV2_MOVED_M`(原地打转、来回)——
#: 报一次 ``nav_blocked``
#: (站点从被挡起算一分钟报 P2,有进展了报 ``nav_unblocked``、站点自动解除)。绕远路一直在走不算。
#: 11-03 商场绕人贴沙发:Nav2 自己原地转了约 70 s,守卫没拦,站点不知道。
NAV2_NO_PROGRESS_S = 30.0
NAV2_PROGRESS_M = 0.3
NAV2_MOVED_M = 1.0
#: 到了目标、只差朝向时原地转被挡(守卫、地图墙)这么久(秒):就停在这儿算到,留话说朝向差多少
#: (W70,11-03 C40221:原点旁边有椅子、桌子,要转 170°,守卫一直拦,停了一分多钟)。换个方向转没用 ——
#: 机身是对称的长方形,绕远那一边扫过的朝向(按 180° 折一下)包含了近的那一边。
TURN_BLOCKED_S = 10.0
#: Nav2 回了失败、这一段狗挪了不到这么远(米):再试也一样,不重试(W70,11-03 C40221:原点被椅子占了,
#: Nav2 每 23 s 一句 no valid path,失败了代理 1 s 后原样再发一遍,站点手机上一直是 running)。
NO_PROGRESS_M = 0.3
#: Nav2 这么久(秒)一条速度都没给、也没回结果:当它卡住了,取消、把同一个目标重发一遍,
#: 一次 goto 最多重发 :data:`NAV2_RESENDS` 次(W70,11-03 15:00 C40221:Nav2 的 action server、
#: 清图服务都确认超时,规划掉到 1.5 Hz,原地空等到引擎 120 s 超时;重发一次 35 s 就到了)。
#: 脱困里的 Wait 是 5 s,规划失败两三次在 10 s 内。
NAV2_STALL_S = 20.0
NAV2_RESENDS = 2
#: 外审 11-14:照查过的路走(``goal.path``)时控制器放弃了 —— 先换 RPP 跟同一条;还不行从当前位置
#: 重新查路线(Smac 按此刻的代价地图重规划,路上新放的东西绕得开),最多这么多次,再按原来的失败处理。
ROUTE_RECHECKS = 2
#: W71 台阶脱困(11-03 商场 P2→P3,用户:「轮胎和阶梯角度不够大,轮胎一直卡在阶梯边缘出不来…要把角度
#: 调大才能出来」):Nav2 一直让往前、:data:`EDGE_STALL_S` 秒没走出 :data:`EDGE_PROGRESS_M`、
#: 机身横滚超过 :data:`EDGE_ROLL_RAD`(一边的腿在台阶下面) —— 先往目标那边(目标就在正前方时往低的
#: 那边)转 :data:`EDGE_TURN_RAD`,再退 :data:`EDGE_BACK_M`(用户:「困着的时候应该先转角度 再后退」),
#: 斜着往前 :data:`EDGE_FWD_M`,再把目标交回 Nav2。每一步守卫、
#: 地图墙照样管,被挡就跳过这一步。一个目标最多 :data:`EDGE_TRIES` 次。
EDGE_STALL_S = 4.0
EDGE_PROGRESS_M = 0.05
EDGE_ROLL_RAD = math.radians(2.5)
EDGE_BACK_M = 0.25
EDGE_TURN_RAD = math.radians(45.0)
EDGE_FWD_M = 0.6
EDGE_MPS = 0.25
EDGE_STEP_S = 6.0
EDGE_TRIES = 2
# ---- 导航 V1 第 3、4 节:卡住了自己脱困(恢复链)。用户 11-07(广场 1.3 m 死胡同):「那条路必须能过」——
# 转身时机身两边余量太紧,要自己前后挪、分段转(K 字掉头)挪出来;用户 11-10:「回退到原来的点上再重新
# 规划」。恢复链按级往下走(没进展 = :data:`RECOVER_AFTER_S` 秒没向目标靠近也没挪窝,或者原地来回扭):
#   1 级 重新规划(取消、重发目标)→ 2 级 沿原路倒退 :data:`RETREAT_M` 回到刚走过的点、再交给 Nav2
#   (原路刚走过,一定走得通;:meth:`Nav2NavBackend._back_step`)→ 3 级 自己前后挪、分段转
#   (:meth:`Nav2NavBackend._man_step`)→ 停下,``controller_stalled``(遥控接管)。
#   没有原路可退的跳过 2 级。
#   Nav2 规划不出路、机器人原地没动的:先自己挪着转,不行再退原路,还不行才判失败。
#   有进展就从头算。每一级发一条 ``recovery_step`` 事件(级别、做了什么、成没成、用了多久)。
RECOVER_AFTER_S = 20.0
#: 打转:这么多秒里 Nav2 给的转向来回换了 :data:`OSC_REVERSALS` 次(转速 ≥ :data:`OSC_MIN_RPS` 才算),
#: 离目标也没近 —— 不等满 :data:`RECOVER_AFTER_S`。
OSC_WINDOW_S = 10.0
OSC_REVERSALS = 4
OSC_MIN_RPS = 0.1
#: 自己挪:每一小步从「前进 / 后退 / 原地 × 左转 / 右转 / 不转」里挑一个,
#: 走 :data:`MANEUVER_STEP_S` 秒。
#: 挑的规矩:整个一小步里物理车身离地图墙不少于 :data:`MANEUVER_CLEAR_M`(本来就比这近的,不许更近),
#: 朝向往要去的方向转得最多的那个;转不了的,挑能让离墙更远的(挪到宽一点的地方再转)。
#: 人、车、临时东西照样归守卫管(雷达看到不是墙的就停)。
#: 转到差 :data:`MANEUVER_DONE_RAD` 以内交回 Nav2。
MANEUVER_MPS = 0.15
MANEUVER_RPS = 0.4
MANEUVER_STEP_S = 1.0
MANEUVER_MAX_STEPS = 24
MANEUVER_MAX_S = 60.0
MANEUVER_DONE_RAD = math.radians(25.0)
#: 开始时就差不到 :data:`MANEUVER_DONE_RAD`:转到这么细(仿真 11-17 医院:差 24° 当转好了,0 步就交回,
#: 还是那个朝向、还是被拦)。
MANEUVER_FINE_RAD = math.radians(8.0)
MANEUVER_CLEAR_M = 0.03
#: 要去的方向:Nav2 最近那条路线上离机器人这么远(米)的那一点;没有路线就朝目标。
MANEUVER_LOOK_M = 1.0
#: 脱困动作每一拍发速度前,按这个速度往前推这么久(秒)查整个车身扫过的范围(外审 POC r1 C2)
REC_SWEEP_S = 1.0
#: 走廊里掉头(用户 11-17,真实巡逻仿真「绕路」):走着走着 Nav2 的路线调头(前面被堵改走身后那条,
#: 路线上 :data:`MANEUVER_LOOK_M` 外那一点在身后 :data:`UTURN_RAD` 以外)—— Nav2 会边倒车边转,被守卫
#: 拦、两侧盲带的记忆过期,最后横在走廊里动不了。代理马上接过来,趁两侧刚看过按「自己挪」原地转过去
#: (守卫、地图墙照样管;看不见的先直着挪看清、接着就转),转过来再交回 Nav2。出发时下一段就在身后也
#: 一样接(仿真 11-17 办公楼:走廊尽头掉头回起点,Nav2 看清以后不马上转、记忆又过期,卡死)。
#: 离终点 :data:`UTURN_GOAL_M` 以内不接(到点转朝向归只差朝向那套);每个目标最多 :data:`UTURN_MAX` 回,
#: 接过一回要再挪 :data:`UTURN_AFTER_M` 才能接下一回。
UTURN_RAD = math.radians(110.0)
UTURN_AFTER_M = 1.0
UTURN_GOAL_M = 3.0
UTURN_MAX = 2
#: 路线调头要连着这么久(秒)才接:人迎面走来 Nav2 也会临时改往回绕,人让开路线就回来(仿真 11-17 工厂
#: 种子 6:离终点 1.6 m 被人逼得调头,马上接过来转了 140°,背对着目标又卡住)。
UTURN_PERSIST_S = 3.0
#: 开始计以后,路线跟车头差到这么小以下才算「路线又往前了」(等的时候 Nav2 可能已经转了一半,
#: 差小于 :data:`UTURN_RAD` 也还是调头)。
UTURN_KEEP_RAD = math.radians(45.0)
#: 路线第一个点离机器人这么近(米)才算是从这儿新规划的(Nav2 约 1 Hz 从脚下重规划;远的是旧路线)。
UTURN_PLAN_NEAR_M = 0.5
#: 终点要的朝向转不过来(用户 11-17,真实巡逻仿真「仓库巷道」):窄巷尽头的点要朝回走的方向,那儿原地
#: 转不开 —— 查路线拒、或者绕出「巷口掉头倒着进」的怪路,控制器跟不住卡在巷口。照要的朝向查不过(或者
#: 只能靠局部搜索的路),改成朝开进去的方向(规划路线进终点前 :data:`GOAL_APPROACH_M` 那段的走向)
#: 直着能过 → 就按这个朝向到点,发 ``goal_yaw_relaxed``。差不到 :data:`GOAL_YAW_RELAX_RAD` 不改。
GOAL_YAW_RELAX_RAD = math.radians(20.0)
#: 按最后这么长(米)那段的走向:规划器照原来的朝向规划,最后半米常往那个朝向弯(仿真 11-17 仓库
#: 种子 3:巷子 90°、最后 0.5 m 算出 119°,Nav2 照 119° 斜着停在巷子尽头,倒不出来)。
GOAL_APPROACH_M = 1.5
#: 沿原路倒退:记最近 :data:`TRAIL_KEEP_M` 走过的路(每 :data:`TRAIL_STEP_M` 一个点;一拍跳过
#: :data:`TRAIL_JUMP_M` 是定位跳了,清掉重记),退 :data:`RETREAT_M`(原路不到 :data:`RETREAT_MIN_M`
#: 不退),:data:`RETREAT_MPS` 倒着走,跟原路按前瞻 :data:`RETREAT_LOOK_M` 走;
#: 到点差 :data:`RETREAT_DONE_M` 算到。被人、东西挡着就等,挡满 :data:`RETREAT_WAIT_S`
#: 或一共 :data:`RETREAT_MAX_S` 秒没退完算没成。
TRAIL_STEP_M = 0.2
TRAIL_KEEP_M = 10.0
TRAIL_JUMP_M = 1.0
RETREAT_M = 1.5
#: 用户 11-15(最高优先:整趟走完):照路走半路重查也过不去(钻进窄处、原地转不过来)时沿来路倒退这么远
#: (米,原路不够就退到头),退出来再查一次。
RETREAT_ROUTE_M = 2.5
#: 照查过的路走时交给哪个控制器(params.yaml 里跟紧路线的那套 MPPI,仿真 11-15 跟路试验 T2);
#: 它放弃了照旧换 RPP 跟同一条。
PATH_CONTROLLER = "FollowTight"
#: D62(开发第 6 阶段)SF10 方案 2 隔离原型:默认关。开了:执行端握手 + D55 授权 + 每拍车体扫掠;
#: 跟路时周期向 Nav2 要候选(不停车),当前路被挡 / 卡住时候选过了任务走廊 + 路线几何 + 授权才换;
#: 控制器沿用 FollowPath(MPPI)→ RPP。
D62_OPTION2 = os.environ.get("NEXWAR_D62_OPTION2") == "1"
D62_CONTROLLER = "FollowPath"
#: 扫掠里未知格怎么算(:attr:`sweep.GridSweepValidator.unknown`):默认 ``front``(行进方向前方的未知
#: 算挡,指令要求「未知不能当空」);``guard`` = 未知全归原守卫的盲带规则,只作台架对照、要显式开
D62_UNKNOWN = os.environ.get("NEXWAR_D62_UNKNOWN", "front")
#: 停稳:里程实测线速度、角速度都低于这两个值(取消回执、零指令都不算停稳)
D62_STILL_MPS = 0.02
#: 每一拍真发出去的非零速度记一行(JSON lines),给独立执行裁判 ``tools/d62_exec_judge.py``;空 = 不记
D62_LOG = os.environ.get("NEXWAR_D62_LOG", "")
D62_STILL_RADPS = 0.05
#: PROVISIONAL:跟路时每隔多久要一次候选;候选多旧还能用;起点离此刻多远还能用
D62_CAND_S = 2.0
D62_CAND_FRESH_S = 3.0
D62_CAND_NEAR_M = 0.3
#: PROVISIONAL:Nav2 的速度被授权 / 扫掠连着拦这么久(秒),有候选就换
D62_BLOCK_S = 1.5
#: PROVISIONAL:一趟里最多因「当前路被拦」换几次候选(之后照原 SF10 流程:卡住 → 重查 / 退路)
D62_SWAPS = 6
_TOO_LONG = (f"查过的路太长(去掉直线中间的点还超过 {MAX_GOAL_PATH} 个位姿),不交出去照走;"
             "把这个点拆成几段(中间加点)")
RETREAT_MIN_M = 0.5
RETREAT_MPS = 0.2
RETREAT_LOOK_M = 0.4
RETREAT_DONE_M = 0.15
RETREAT_WAIT_S = 10.0
RETREAT_MAX_S = 30.0
#: 用户 11-16:倒着退出窄巷。站在窄处(原地转一圈会扫到地图墙,半径按查路线拐角那个
#: :data:`~nexwar_agent.route_check.CORNER_R`)、下一段要往回走(路线最初 :data:`BACKOUT_LOOK_M`
#: 在身后,或者查路线拒了)→ 先沿来路倒着退,退到转得开的地方(最多 :data:`BACKOUT_M`)再查路线、
#: 交给 Nav2。仿真 11-16:货架通道、死胡同尽头的点到了以后掉不了头,卡住或被拒。
BACKOUT_M = 8.0
BACKOUT_LOOK_M = 0.6
#: 来路要大致在正后方(偏不过这么多弧度)才倒退:斜后方得先原地转,窄处转不了(仿真 11-16:过门、
#: S 弯刚拐过弯就停,退了也挪不动)。
BACKOUT_BEHIND_RAD = math.radians(30)
#: 倒退一开始就被挡、这么久(秒)没挪开 :data:`RETREAT_MIN_M`:不退了,照原来那样交给 Nav2。
BACKOUT_WAIT_S = 3.0
#: 退完重新规划时绕开刚才卡住的地方(用户 11-10:「重规划是不是就不走那条曾经被堵的路径了」):
#: 卡住那一处半径这么大(米)临时当禁行区交给 Nav2,只这一趟有效;绕开就规划不出(只有这一条路)
#: 就撤掉,还走这条。离机器人、离终点太近的不标(不许把自己、终点圈进去)。
AVOID_R = 0.5
AVOID_SIDES = 8
#: 原地转最快(弧度/秒):转快了定位器跟不上(11-02 工单 13)。
TURN_ONLY_MAX_RPS = 0.6
#: 前进速度不到这个(米/秒)就当「原地转」,按地图上的墙核一道(:meth:`Nav2NavBackend._turn_hits_map`)。
TURN_VX = 0.05


def retreat_cmd(x: float, y: float, yaw: float,
                path: list[tuple[float, float]]) -> tuple[float, float] | None:
    """沿原路倒退的一拍(真机代理和仿真共用):``path`` 是还要退过去的点,前瞻 :data:`RETREAT_LOOK_M`
    以内退过的就地弹掉;退完(只剩最后一点、差 :data:`RETREAT_DONE_M` 以内)回 None,否则回
    ``(vx, wz)``(倒着 :data:`RETREAT_MPS` 走、纯跟踪拉回原路;还没去死区、没过守卫)。"""
    while len(path) > 1 and math.dist(path[0], (x, y)) < RETREAT_LOOK_M:
        path.pop(0)
    if not path or (len(path) == 1 and math.dist(path[0], (x, y)) <= RETREAT_DONE_M):
        return None
    px, py = path[0]
    c, sn = math.cos(yaw), math.sin(yaw)
    lx = c * (px - x) + sn * (py - y)
    ly = -sn * (px - x) + c * (py - y)
    if lx > 0.05:                      # 那一点跑到前面去了(偏得厉害):原地先转过来
        return 0.0, math.copysign(MANEUVER_RPS, -ly)
    vx = -RETREAT_MPS
    k = 2.0 * ly / max(1e-6, lx * lx + ly * ly)
    return vx, max(-MANEUVER_RPS, min(MANEUVER_RPS, vx * k))


def _overlap(a: tuple[tuple[float, float], ...], b: tuple[tuple[float, float], ...]) -> bool:
    """两个多边形有没有重叠(一个的顶点在另一个里面,或者有边相交)。"""
    if any(point_in_polygon(x, y, b) for x, y in a) or any(point_in_polygon(x, y, a)
                                                            for x, y in b):
        return True
    ea = list(zip(a, a[1:] + a[:1], strict=True))
    eb = list(zip(b, b[1:] + b[:1], strict=True))
    return any(segments_cross(p, q, r, t) for p, q in ea for r, t in eb)


def _compose_map_odom(est: Any, odom: tuple[float, float, float]) -> list[float]:
    """地图系里里程原点在哪:``T_map_odom = T_map_base · T_odom_base⁻¹``。"""
    ox, oy, oyaw = odom
    yaw = est.yaw - oyaw
    c, s = math.cos(yaw), math.sin(yaw)
    x = est.x - (c * ox - s * oy)
    y = est.y - (s * ox + c * oy)
    return [x, y, math.remainder(yaw, 2 * math.pi)]


#: Nav2 没就绪、退回自己规划的那一段按多大的圆膨胀(米,再加 INFLATE_MARGIN_M 0.05 = 0.40,跟站点查
#: 路线的 ``intercept_reach.REACH_RADIUS_M`` 一样)。原来按外接圆 0.52 m,1.14 m 以下的通道都判走不通:
#: 站点说走得通、Nav2 一没就绪机器人就跳点(11-09)。车身按圆算比 Nav2 的长方形松,
#: 窄处原地转身靠守卫兜底。
FALLBACK_RADIUS_M = 0.35


#: 路网路线检查:拐角原地转按这么大一格(弧度)查
CORNER_STEP_RAD = math.radians(15.0)


def _corner_poses(pts: list[tuple[float, float]], yaw0: float, yaw_goal: float
                  ) -> list[tuple[float, float, float]]:
    """路网折线 → 检查用的位姿:每一段直段朝向不变,拐角(和起点、终点)原地转,转的过程每
    :data:`CORNER_STEP_RAD` 一格(外审 POC r2 #4:原来相邻途经点之间插朝向,机器人在直走廊里就开始转,
    正常路线被拒)。"""
    def turn(x: float, y: float, a: float, b: float) -> list[tuple[float, float, float]]:
        d = math.remainder(b - a, 2 * math.pi)
        n = max(1, math.ceil(abs(d) / CORNER_STEP_RAD))
        return [(x, y, a + d * i / n) for i in range(1, n + 1)]

    out = [(pts[0][0], pts[0][1], yaw0)]
    h = yaw0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
        if math.dist((x0, y0), (x1, y1)) < 1e-6:
            continue
        nh = math.atan2(y1 - y0, x1 - x0)
        if abs(math.remainder(nh - h, 2 * math.pi)) > 1e-6:
            out += turn(x0, y0, h, nh)
        h = nh
        out.append((x1, y1, h))
    x, y, _ = out[-1]
    if abs(math.remainder(yaw_goal - h, 2 * math.pi)) > 1e-6:
        out += turn(x, y, h, yaw_goal)
    return out


#: D61:路网拐角改成圆弧(控制器 MPPI / RPP 照不了「拐角原地转」:R55 / 12-06 复现里在拐角放弃)。
#: 半径 PROVISIONAL;切线长度不超过相邻两段的 :data:`FILLET_MAX_FRAC`;转角大于
#: :data:`FILLET_MAX_TURN_RAD`(近乎掉头)照旧原地转
FILLET_R_M = 0.5
FILLET_MAX_FRAC = 0.45
FILLET_MAX_TURN_RAD = math.radians(150.0)
FILLET_STEP_M = 0.05
#: D61:要执行的路开头的方向跟机器人朝向差超过这么多 → 先原地转(查过的路本来就是「起点原地转」),
#: 再把路交给控制器(MPPI 起步不原地转,直接往前开,偏出走廊)
PRE_ROTATE_RAD = math.radians(45.0)
PRE_ROTATE_DONE_RAD = math.radians(10.0)


def _fillet_poses(pts: list[tuple[float, float]], yaw0: float, yaw_goal: float
                  ) -> list[tuple[float, float, float]]:
    """D61:跟 :func:`_corner_poses` 一样,但**中间的**拐角走圆弧(切线朝向);起点、终点照旧原地转。
    圆弧在两段折线的夹角里面,离拐点最多 r·(1/cos(θ/2) − 1),走廊半宽内。"""
    q = [pts[0]]
    for x, y in pts[1:]:
        if math.dist(q[-1], (x, y)) >= 1e-6:
            q.append((x, y))
    if len(q) < 3:
        return _corner_poses(q, yaw0, yaw_goal)
    poly: list[tuple[float, float, float | None]] = [(q[0][0], q[0][1], None)]
    for k in range(1, len(q) - 1):
        a, p_, b = q[k - 1], q[k], q[k + 1]
        h1, h2 = math.atan2(p_[1] - a[1], p_[0] - a[0]), math.atan2(b[1] - p_[1], b[0] - p_[0])
        th = math.remainder(h2 - h1, 2 * math.pi)
        if abs(th) < 1e-3 or abs(th) > FILLET_MAX_TURN_RAD:
            poly.append((p_[0], p_[1], None))
            continue
        t = min(FILLET_R_M * math.tan(abs(th) / 2),
                FILLET_MAX_FRAC * math.dist(a, p_), FILLET_MAX_FRAC * math.dist(p_, b))
        r = t / math.tan(abs(th) / 2)
        sx, sy = p_[0] - math.cos(h1) * t, p_[1] - math.sin(h1) * t
        side = 1.0 if th > 0 else -1.0
        cx, cy = sx - side * math.sin(h1) * r, sy + side * math.cos(h1) * r
        n = max(2, math.ceil(abs(th) * r / FILLET_STEP_M))
        for i in range(n + 1):
            h = h1 + th * i / n
            poly.append((cx + side * math.sin(h) * r, cy - side * math.cos(h) * r, h))
    poly.append((q[-1][0], q[-1][1], None))
    out: list[tuple[float, float, float]] = [(q[0][0], q[0][1], yaw0)]
    h, prev = yaw0, (q[0][0], q[0][1])
    for x, y, hh in poly[1:]:
        if math.dist(prev, (x, y)) < 1e-9:
            continue
        if hh is None:
            # 直段:朝向 = 这一段的方向;跟上一个差得多(起点、没圆的拐角)就先原地转过去
            nh = math.atan2(y - prev[1], x - prev[0])
            d = math.remainder(nh - h, 2 * math.pi)
            if abs(d) > math.radians(1.0):
                m = max(1, math.ceil(abs(d) / CORNER_STEP_RAD))
                out += [(prev[0], prev[1], h + d * i / m) for i in range(1, m + 1)]
        else:
            nh = hh                                        # 圆弧上:切线朝向(跟进弧的直段接上)
            d = math.remainder(math.atan2(y - prev[1], x - prev[0]) - h, 2 * math.pi)
            if abs(d) > math.radians(30.0):                 # 进弧之前没对上方向(起点就是弧)
                m = max(1, math.ceil(abs(d) / CORNER_STEP_RAD))
                out += [(prev[0], prev[1], h + d * i / m) for i in range(1, m + 1)]
        out.append((x, y, nh))
        h, prev = nh, (x, y)
    d = math.remainder(yaw_goal - h, 2 * math.pi)
    if abs(d) > 1e-6:
        m = max(1, math.ceil(abs(d) / CORNER_STEP_RAD))
        out += [(prev[0], prev[1], h + d * i / m) for i in range(1, m + 1)]
    return out


def _path_heading(path: list[list[float]], x: float, y: float, ahead: float = 0.3) -> float | None:
    """要执行的路从 (x, y) 出发的方向:第一个离开 ``ahead`` 米的点;路太短 None。"""
    for p in path:
        if math.dist((p[0], p[1]), (x, y)) >= ahead:
            return math.atan2(p[1] - y, p[0] - x)
    return None


class Nav2NavBackend(PlannedNavBackend):
    #: D62 原型的默认值(测试里有用 ``__new__`` 造的后端)
    _o2: Any = None
    _o2_checked = False
    _o2_cand: Any = None
    _o2_here: Any = None
    _o2_src: Any = None
    def __init__(self, *a: Any, link: Any = None, **kw: Any) -> None:
        kw.setdefault("robot_radius_m", FALLBACK_RADIUS_M)
        super().__init__(*a, **kw)
        #: 外审 11-17 I1:这个点朝向不要紧(引擎每次 goto 前按点位动作设;默认要紧 = 不许放宽)。
        #: 只管紧接着的那一次 goto,开头读进 ``_yaw_free_now`` 就清掉(回家、返航不沿用)
        self.yaw_free = False
        self._yaw_free_now = False
        #: 这一趟终点朝向放宽了:(要的°, 实际的°),引擎写进这个点的结果;没放宽是 None
        self.yaw_relaxed: tuple[int, int] | None = None
        #: 转接服务端(:class:`~nexwar_agent.navbridge.NavBridgeServer`);``None`` = 没配,
        #: 永远退回自己的规划。
        self.link = link
        #: P3-I4:最近一次定位会话切换时转接那头收到第几条报文;切换之前收到的速度、路线一律不认。
        #: ``_switch_plan`` = 切换之后头一条本目标路线的报文号(控制器的速度要比它晚到)
        self._loc_switch: int | None = None
        self._switch_plan: int | None = None
        occ = os.environ.get("NEXWAR_NAV_OCC", "").strip()
        if occ and occ not in OCC_ALGOS:
            log.warning("NEXWAR_NAV_OCC=%r 不认识,按默认 %s", occ, OCC_ALGO)
        #: 现场指定的遮挡限速(``""`` = 关);None = 按 :data:`OCC_ALGO`。
        self.occ_algo: str | None = OCC_ALGOS.get(occ) if occ else None
        if self.occ_algo is not None:
            log.warning("遮挡限速按现场设置:%s(NEXWAR_NAV_OCC)", self.occ_algo or "关")
        #: 这台机器人实测的雷达视野(:mod:`nexwar_agent.fovmask`;(布尔 n × n, 格子边长));
        #: None = 按写死的视野锥。运行时那边装。
        self.fov_mask: tuple[Any, float] | None = None
        #: 用户 11-20:真机上还没有视野表(没装、还没学好)时遮挡限速关着 —— 写死的锥跟真机对不上,
        #: 空旷处也一直压 0.2。运行时那边置 True;仿真、测试照旧按写死的锥开着。
        #: 现场设了 ``NEXWAR_NAV_OCC`` 的照设的。
        self.occ_need_fov = False
        self._cap_logged: tuple[float, str] | None = None
        #: Nav2 没就绪时退不退回自己的规划(真机 11-20 用户:测 Nav2 的表现时不要备用规划 ——
        #: ``NEXWAR_NAV2_FALLBACK=0`` 关掉:这一段直接失败、原因写清楚)。
        self.fallback_ok = os.environ.get("NEXWAR_NAV2_FALLBACK", "1").strip() != "0"
        #: 目标号从此刻(毫秒,取模)起算:代理重启、换一个后端,也不跟转接节点手里旧目标的号撞上
        #: (旧目标「已取消」的回执晚到,会被当成新目标的结果)。
        self._goal_id = int(time.time() * 1000) % 1_000_000_000
        #: 这一段交给 Nav2 的目标号;``None`` = 这一段走的是自己的规划(或者没在走)。
        self._nav2_goal: int | None = None
        #: 这一段只原地转到这个朝向(工单 11-02-11);``None`` = 不是。
        self._turn_only: float | None = None
        self._look: dict[str, Any] | None = None
        self._look_tries = 0
        self._look_at = (0.0, 0.0)
        self._look_hold = -math.inf                        # 没挪出去的那次之后,到这个时刻前不再起步
        self._uturns = 0                                   # 这个目标接过几回掉头
        self._ut_since: float | None = None                # 路线从什么时候起一直是调头的
        self._ut_from: tuple[float, float] | None = None   # 从这儿挪够了才能接下一回
        self._turn_err: float | None = None                # 上一拍原地转的误差(看转没转过头)
        self._turn_blocked_at: float | None = None         # 只差朝向的原地转从什么时候起被挡(W70)
        self._near_best: float | None = None               # 进了终点半米以后最近到过多近(W70)
        #: W72:离终点最近到过多近、那一刻在哪、从什么时候起没进展、报过被挡没有。
        self._prog: tuple[float, float, float, float] | None = None    # (最近距离, x, y, 起点时刻)
        self._prog_told = False
        self._near_since = 0.0
        self._goal_msg: dict[str, Any] | None = None       # 这一段发给 Nav2 的目标(卡住了重发,W70)
        self._resends = 0
        self._quiet_since: float | None = None             # Nav2 从什么时候起没给速度
        self._settling = False                             # 在等 Nav2 一会儿就好的未就绪
        self._map_dir: Path | None = None
        self._map_req = 0
        self._t_ms = 0
        #: D62 原型(默认关)
        self._o2: option2_mod.Option2 | None = (
            # 跟 t_ms 同一个钟(代理自己的钟;墙钟跟仿真钟不一样,TF 新鲜度会算错)
            option2_mod.Option2(lambda: self._secs(), self._o2_classify, unknown=D62_UNKNOWN)
            if D62_OPTION2 else None)
        #: (时刻, 起点, 查过的结果, wire)
        self._o2_cand: tuple[float, Any, Any, Any] | None = None
        self._o2_cand_task: asyncio.Task | None = None
        self._o2_cand_at = -math.inf
        self._o2_lock = asyncio.Lock()
        self._o2_checked = False
        self._grid_at: float | None = None
        self._guard_since: float | None = None
        self._guard_told = False
        #: 这一段为什么没走 Nav2(给站点看);走了是空串。
        self.fallback_reason = ""
        #: 禁行区回退检查、提前刹按哪个方向查(外审 R6:Nav2 会往后退;``None`` = 按任务的头尾方向)。
        self._travel_sign: int | None = None
        #: 这一拍限速区的上限(外审 R4;送给 Nav2 的 ``speed`` 也按它)。
        self._slow = math.inf
        #: 上一拍送给 Nav2 的限速(复查 P3:MPPI 按它缩倒车上限)。
        self._nav2_speed = V_BASE
        #: 恢复链(导航 V1 第 3、4 节):到了第几级、上一级什么时候做的、这个目标自己挪过没有、
        #: 正在自己挪的状态、Nav2 转向换号的记录(看打转)。
        self._rec_level = 0
        self._rec_at: float | None = None
        self._rec_tried: set[str] = set()
        self._man: dict[str, Any] | None = None
        self._back: dict[str, Any] | None = None
        #: 这一趟临时绕开的地方(卡住过的点,只交给 Nav2)。
        self._avoid: list[tuple[float, float]] = []
        self._osc: deque[tuple[float, int]] = deque()
        #: 最近走过的路(沿原路倒退用;跨目标留着 —— 机器人就是从那儿来的)。
        self._trail: deque[tuple[float, float]] = deque()

    # ------------------------------------------------------------ 图与区域 → 转接节点

    def load_grid(self, map_dir: Path | None) -> None:
        self._map_dir = map_dir
        super().load_grid(map_dir)
        self._send_map()
        if self._o2 is not None:
            self._o2.on_map(map_dir)

    def read_grid(self, map_dir: Path | None) -> tuple[Any, str | None]:   # type: ignore[override]
        """运行时换图:线程里读(:meth:`install_grid` 回到事件循环再装);记下目录,装的时候发给 Nav2。
        """
        self._reading_dir = map_dir
        return PlannedNavBackend.read_grid(map_dir)

    def install_grid(self, base: Any, problem: str | None) -> None:
        super().install_grid(base, problem)
        self._map_dir = getattr(self, "_reading_dir", self._map_dir) if base is not None else None
        self._clear_at = []                               # 换了图:以前临时擦的不算了
        self._send_map()
        if getattr(self, "_o2", None) is not None:
            self._o2.on_map(self._map_dir)

    async def set_zones(self, zs: ZoneSet | None) -> None:
        await super().set_zones(zs)
        self._send_map()

    def _send_map(self) -> None:
        if self.link is None or self._map_dir is None:
            return
        self._map_req += 1
        zs = self._effective(self.zones)
        nogo = [[list(p) for p in z.polygon] for z in zs if z.keep_out]
        for ax, ay in getattr(self, "_avoid", ()):
            nogo.append([[round(ax + AVOID_R * math.cos(2 * math.pi * i / AVOID_SIDES), 3),
                          round(ay + AVOID_R * math.sin(2 * math.pi * i / AVOID_SIDES), 3)]
                         for i in range(AVOID_SIDES)])
        speed = [{"poly": [list(p) for p in z.polygon], "mps": float(z.max_speed_mps)}
                 for z in (self.zones.zones if self.zones is not None else ())
                 if z.kind == "slow" and z.max_speed_mps and not z.keep_out]
        self.link.send({"type": "map", "req": self._map_req, "map_id": self._map_id,
                        "map_version": "", "dir": str(self._map_dir), "nogo": nogo,
                        "speed": speed, "clear": list(getattr(self, "_clear_at", []))})

    def _start_cause(self, here: Any) -> str:
        """Nav2 说起点致命(11-05):机器人中心那格在发给 Nav2 的静态图里是挡 —— ``nogo`` = 在禁行区里;
        ``map`` = 地图上那格是挡(扫图时的人、摊位留下的残影;机器人站着,那里一定是空的);``""`` =
        都不是(感知的障碍)。"""
        from nexwar_contract.planning.costmap import load_floor
        from nexwar_contract.zones import point_in_polygon
        for z in self._effective(self.zones):
            if z.keep_out and point_in_polygon(here.x, here.y, z.polygon):
                return "nogo"
        if self._map_dir is None:
            return ""
        try:
            free, res, origin = load_floor(self._map_dir)
        except Exception:                                 # noqa: BLE001 - 读不了就不判
            return ""
        r = int(math.floor((here.y - origin[1]) / res))
        c = int(math.floor((here.x - origin[0]) / res))
        h, w = free.shape
        return "map" if 0 <= r < h and 0 <= c < w and not free[r, c] else ""

    # ------------------------------------------------------------ 起、停

    def nav2_ready(self) -> str:
        """Nav2 能不能用;能用回空串,不能用回原因。"""
        if self.link is None:
            return "未配置 Nav2 转接"
        if not self.link.connected:
            return "Nav2 转接节点未连接"
        if not self.link.ready:
            return f"Nav2 未就绪({self.link.reason})"
        return ""

    async def _go(self, pose: Pose, op: str) -> None:
        self.yaw_relaxed = None                            # 外审 11-17 I1:只管这一次,被拒也算用过
        self._yaw_free_now, self.yaw_free = self.yaw_free, False
        why = self.nav2_ready()
        if why and any(k in why for k in NAV2_TRANSIENT):
            if self._settling:
                raise NavRequestError(op, f"在等 {why}")
            log.info("%s:%s,等它最多 %g 秒", op, why, NAV2_SETTLE_S)
            self._settling = True
            try:
                for _ in range(max(1, round(NAV2_SETTLE_S / NAV2_SETTLE_POLL_S))):
                    if "未在送时钟" in why:
                        self._feed()                       # 机器人这时停着:送上时钟、里程就行
                    await asyncio.sleep(NAV2_SETTLE_POLL_S)
                    why = self.nav2_ready()
                    if not why or not any(k in why for k in NAV2_TRANSIENT):
                        break
            finally:
                self._settling = False
        if why:
            # SF10 原型(DEV-41):不自动退回自己的规划 —— 那条路没经过 Route Validator,
            # 紧急任务也一样。NEXWAR_NAV2_FALLBACK 在这个原型里不起作用
            log.warning("%s:%s,不退回自己的规划(未验证的路线不执行):这一段不走", op, why)
            raise NavRequestError(op, f"{why}(不退回未验证的规划)", code="nav_unavailable")
            return
        here = await self._here()        # 先取位置:下面查状态到发目标之间不再让出(不让两次派发都过)
        if self._status is not NavStatus.STANDBY or self._planning:
            raise NavRequestError(op, f"只能在 StandBy 下启动,当前 {self._status.value}")
        if self.nogo_at(pose.position.x, pose.position.y) is not None:
            raise NavRequestError(op, "终点在禁行区里")
        self.fallback_reason = ""
        self._turn_only = None
        self._prerot = None
        self._look, self._look_tries = None, 0
        self._turn_err = None
        if here is not None and math.dist((here.x, here.y),
                                          (pose.position.x, pose.position.y)) <= TURN_ONLY_M:
            self._nav2_goal = None
            self._turn_only = pose.yaw
            log.info("%s:已在目标附近,只原地转到 %.0f°(不交给 Nav2)", op, math.degrees(pose.yaw))
            await HalNavBackend.goto(self, pose)
            return
        pose = await self._snap_for_nav2(here, pose, op)
        goal_xy = (pose.position.x, pose.position.y)
        if self._avoid:                                    # 上一趟的临时绕开:先撤再查路
            self._avoid = []
            self._send_map()
        # W48:有路网就先在路网上找路,途经点交给 Nav2(NavigateThroughPoses,只是路过)
        via = route(self.route_net, (here.x, here.y), goal_xy) \
            if self.route_net is not None and here is not None else []
        got = None
        sess0 = getattr(self, "loc_session", None)
        mv0 = self._map_ver()
        # D61:派发时选了走路网 → 这趟任务的合法走廊冻结下来;之后每条要授权的路(首发、重查)都要在里面
        self._task = route_task.TaskRoute.build((here.x, here.y), via, goal_xy) \
            if here is not None else None
        if here is None:
            # SF10 原型:不知道此刻在哪儿就查不了路 —— 原来照样交给 Nav2 自己规划
            got = route_check.unchecked("route_check_unavailable", "不知道此刻在哪儿,没法查路线")
        else:
            # SF6(开发阶段 4):紧急任务也查路线 —— 紧急 ≠ 免检(用户 11-09「走最快的路」只保留不限
            # 巡逻速度那一半;硬安全门跟普通任务同一道)
            # 导航 V1 第 2 节:出发前查路线几何;拒了不交给 Nav2,原因码给引擎、不重试。
            # 外审 POC I5:有路网时查沿路网(途经点)走的那条,不是跳过
            self._planning = True                          # 等的时候不许再派一个
            try:
                got = await (self._via_check(here, pose, via, op) if via
                             else self._route_check(here, pose, op))
            finally:
                self._planning = False
        if got is not None and not via:
            relaxed = await self._relaxed_yaw(here, pose, got, op)
            if relaxed is not None:
                pose, got = relaxed
        if got is not None:
            got = self._same_session(got, sess0)
        backout = await self._backout_why(here, got, via, goal_xy) if got is not None else None
        if backout is not None:
            log.warning("%s:%s —— 先沿来路倒着退出来,转得开了再查路线", op, backout)
        elif got is not None and got.status == "unchecked":
            # SF10(开发阶段 4):没查成 = 未验证,**不派发**。原来守卫健康就交给 Nav2 自己规划着走,
            # 走的那条谁也没查过;规划器说没路也当「没查成」放行了
            code = self._unverified(got, op)
            raise NavRequestError(op, f"路线没查成({got.why}),不出发;可以等一会儿再派",
                                  code=code)
        elif got is not None and not got.ok:
                log.warning("%s:路线检查不过 code=%s:%s", op,
                            errcodes.tag(errcodes.nav(got.code)) if got.code else "-", got.why)
                if self.on_event is not None:
                    self.on_event("route_rejected", {"code": got.code, "reason": got.why[:200],
                                                     "x": round(got.at[0], 2) if got.at else None,
                                                     "y": round(got.at[1], 2) if got.at else None})
                alt = None
                if not via:
                    self._planning = True
                    try:
                        alt = await self._detour(here, pose, got, op)
                    finally:
                        self._planning = False
                if alt is None:
                    raise NavRequestError(op, got.why, code=got.code, final=True)
                got = alt
        stale = self._same_route(got, sess0, mv0)
        if stale is not got:
            # 绕路也要等规划:等的时候会话 / 地图换了,查过的路也作废
            code = self._unverified(stale, op)
            raise NavRequestError(op, f"{stale.why},查过的路作废,不出发;可以再派", code=code)
        wire = None
        if backout is None or got.ok:
            wire = self._wire_checked(got)
            if wire is None:
                raise NavRequestError(op, _TOO_LONG if (got.path or got.checked) else
                                      "查过的路没有可执行的位姿,不出发", code="goal_unreachable",
                                      final=True)
        if wire is not None:
            why = self._task_why(wire)
            if why:
                raise NavRequestError(op, why[:200], code="goal_unreachable", final=True)
        self._goal_id += 1
        self._nav2_goal = self._goal_id if backout is None else None
        self._goal_from = (here.x, here.y) if here is not None else None
        self._route_gate_rechecks = 0
        if wire is not None:
            self._bind_route(wire, sess0, mv0, op)
        self.link.goal_states.clear()
        self.link.cmd = None                 # 外审 R7:上一个目标晚到的速度不许驱动这一个
        msg: dict[str, Any] = {"type": "goal", "goal_id": self._goal_id, "x": pose.position.x,
                               "y": pose.position.y, "yaw": pose.yaw}
        if wire is not None:
            # SF10 方案 1 原型(DEV-41):**一律**照查过的这一条走(FollowPath + FollowTight),
            # 不交 NavigateToPose / NavigateThroughPoses 让 Nav2 另规划。
            # 有路网时查的就是沿途经点那条
            msg["path"] = wire
            msg["controller"] = self._path_ctl()
            log.info("%s:照查过的这条走(%d 个位姿,最窄处剩 %.2f m,路线 %s 代次 %d)", op,
                     len(wire), got.margin, self._route_ident.digest, self._route_ident.gen)
        pre = self._pre_rotate_due(wire, here) if backout is None else None
        if self._o2 is not None:
            self._o2_cand, self._o2_swaps, self._o2_blocked_since = None, 0, None
        if backout is None and pre is None:
            self.link.send(msg)
            self._o2_grant()
        self._goal_msg, self._resends, self._quiet_since = dict(msg), 0, None
        self._prerot = None
        if pre is not None:
            self._prerot = self._prerot_h0 = pre
        self._edge, self._edge_tries, self._fwd_ref = None, 0, None
        self._look, self._look_tries = None, 0
        self._rec_level, self._rec_at, self._man, self._back = 0, None, None, None
        self._rec_tried = set()
        self._rechecks = 0
        self._uturns, self._ut_from, self._ut_since = 0, None, None
        self._osc.clear()
        self._prog_reset()                                 # W72:新目标,进展从头算
        if here is not None:
            pts = [(here.x, here.y), *via, goal_xy]
            self.planned_length_m = PATH_FACTOR * sum(math.dist(a, b)
                                                      for a, b in zip(pts, pts[1:], strict=False))
        self._guard_since, self._guard_told = None, False
        if backout is not None:
            await HalNavBackend.goto(self, pose)
            self._start_retreat(here, backout, level=0, metres=BACKOUT_M, after="recheck",
                                room=True)
            # 退不动时照原来那样交给 Nav2(查路线过了的那条;拒了的没有,退不动就重查)
            self._back["orig"] = dict(msg) if got.ok else None
            return
        log.info("%s:交给 Nav2(目标 %d)→ (%.2f, %.2f)", op, self._goal_id, pose.position.x,
                 pose.position.y)
        await HalNavBackend.goto(self, pose)

    async def _backout_why(self, here: Any, got: Any, via: list,
                           goal_xy: tuple[float, float]) -> str | None:
        """用户 11-16:这一段要不要先倒着退出窄巷(:data:`BACKOUT_M`);要 → 回原因。来路不够长、
        站的地方原地转得开、查路线没查成(紧急任务、转接节点不规划)都不退。"""
        if here is None or self._trail_len() < RETREAT_MIN_M or got.status == "unchecked":
            return None
        if not self._trail_behind(here) or not await self._cramped(here):
            return None
        if not got.ok:
            return f"站在窄处转不开,往那儿的路线也查不过({got.why[:60]})"
        pts = ([(float(x), float(y)) for x, y in via] + [goal_xy] if via
               else [(float(p[0]), float(p[1])) for p in getattr(self, "_plan_poses", None) or []])
        c, sn = math.cos(here.yaw), math.sin(here.yaw)
        for px, py in pts:
            if math.dist((px, py), (here.x, here.y)) >= BACKOUT_LOOK_M:
                if c * (px - here.x) + sn * (py - here.y) < 0:
                    return "站在窄处转不开,下一段要往回走"
                return None
        return None

    def _trail_behind(self, here: Any) -> bool:
        """来路(离机器人 :data:`RETREAT_LOOK_M` 以外最近那一点)在不在正后方
        :data:`BACKOUT_BEHIND_RAD` 以内:倒着退不用先原地转。"""
        for px, py in reversed(self._trail):
            if math.dist((px, py), (here.x, here.y)) >= RETREAT_LOOK_M:
                rel = math.atan2(py - here.y, px - here.x) - (here.yaw + math.pi)
                return abs(math.remainder(rel, 2 * math.pi)) <= BACKOUT_BEHIND_RAD
        return False

    async def _cramped(self, here: Any) -> bool:
        """站在这儿原地转一圈,车身(加查路线的余量,半径 ``CORNER_R``)会不会扫到地图墙。
        没有地图、读不了 → 当转得开(不退,跟以前一样)。"""
        if self._map_dir is None:
            return False
        try:
            walls, res, (ox, oy) = await self._route_walls()
        except Exception:                                  # 只是改善:读不了就不退
            log.exception("读地图墙没成:不判窄处")
            return False
        r = route_check.CORNER_R
        h, w = walls.shape
        c0, c1 = max(0, int((here.x - r - ox) / res)), min(w, int((here.x + r - ox) / res) + 1)
        r0, r1 = max(0, int((here.y - r - oy) / res)), min(h, int((here.y + r - oy) / res) + 1)
        if c0 >= c1 or r0 >= r1:
            return False
        win = walls[r0:r1, c0:c1]
        if not win.any():
            return False
        rows, cols = np.nonzero(win)
        dx = ox + (cols + c0 + 0.5) * res - here.x
        dy = oy + (rows + r0 + 0.5) * res - here.y
        return bool((np.hypot(dx, dy) - res / 2 < r).any())

    def _guard_healthy(self) -> tuple[bool, str]:
        """路线没查成时能不能继续:有守卫、有障碍数据,而且数据此刻新鲜。"""
        if self.guard is None or self.obstacles is None:
            return False, "没有避障守卫"
        st = self.obstacles.state()
        if st != "ok":
            return False, f"障碍数据{obstacles_mod.describe(st)}"
        return True, ""

    @contextlib.asynccontextmanager
    async def _feeding(self) -> Any:
        """这一段里后台照样送时钟、里程(:data:`FEED_WAIT_S`);套着套着只开一个。"""
        n = getattr(self, "_feeders", 0)
        self._feeders = n + 1
        task = None
        if n == 0 and self.link is not None:
            async def loop() -> None:
                while True:
                    await asyncio.sleep(FEED_WAIT_S)
                    try:
                        self._feed()
                    except Exception:
                        log.exception("等规划的时候送时钟出错")
            task = asyncio.create_task(loop())
        try:
            yield
        finally:
            self._feeders -= 1
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    def _same_session(self, got: Any, sess0: Any) -> Any:
        """SF10 阶段 4「同一路径版本 / 会话绑定」:查路线(最多等 6 s)期间定位会话切了,查的是旧坐标系
        下的路,不算查过。"""
        now = getattr(self, "loc_session", None)
        if now == sess0:
            return got
        return route_check.unchecked("route_check_stale_session",
                                     f"查路线的时候定位会话从 {sess0} 切到了 {now}")

    def _map_ver(self) -> str:
        """SF10 原型:地图版本 = 地图目录 + floor.pgm 的大小和修改时间(纳秒)。
        换图、同目录重写都会变。"""
        d = self._map_dir
        if d is None:
            return "-"
        try:
            st = (Path(d) / "floor.pgm").stat()
            return f"{d}#{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            return f"{d}#?"

    def _same_route(self, got: Any, sess0: Any, mv0: str) -> Any:
        """SF10 原型:查路线期间定位会话或地图换了 → 查过的不算(``unchecked``)。"""
        got = self._same_session(got, sess0)
        if got.status != "unchecked" and self._map_ver() != mv0:
            return route_check.unchecked("route_check_stale_map",
                                         f"查路线的时候地图换了({mv0} → {self._map_ver()})")
        return got

    def _wire_checked(self, got: Any) -> list[list[float]] | None:
        """SF10 原型:要执行的那条 = 局部搜索放行的 ``path``,没有就是整条查过的 ``checked``。
        两个都没有、压不进 :data:`MAX_GOAL_PATH`、不到两个位姿 → None(不派)。"""
        src = got.path or got.checked
        if not got.ok or not src:
            return None
        wire = _wire_path(src)
        if wire is None or len(wire) < 2:
            return None
        return wire

    def _bind_route(self, wire: list[list[float]], sess: Any, mv: str, task: str) -> None:
        """SF10 原型:给这条路发身份(新代次);之前发出去的一律作废。"""
        self._route_gen = getattr(self, "_route_gen", 0) + 1
        self._route_wire = wire
        self._route_echo_ok = None
        self._route_ident = route_ident.RouteIdent(
            route_ident.digest(wire), route_ident.FRAME, mv, sess, self._goal_id, task[:60],
            self._route_gen)
        if self.on_event is not None:
            self.on_event("route_bound", self._route_ident.as_dict())

    def _route_gate(self, msg: dict[str, Any] | None) -> str:
        """SF10 原型:这条目标此刻能不能交给 Nav2;能 → ``""``,不能 → 原因。重发前每次都过。"""
        ident = getattr(self, "_route_ident", None)
        if msg is None or not msg.get("path"):
            return "目标里没有查过的路(只给了终点:Nav2 会自己规划)"
        if ident is None:
            return "这条路没有身份"
        if route_ident.digest(msg["path"]) != ident.digest:
            return "要发的路跟查过的那条内容不一样"
        why = ident.stale_why(map_ver=self._map_ver(), loc_session=getattr(self, "loc_session",
                                                                            None),
                              gen=getattr(self, "_route_gen", 0))
        if why:
            return why
        here = getattr(self, "_here_seen", None)
        if here is not None:
            d = route_ident.off_path(msg["path"], here.x, here.y)
            if d > route_ident.REJOIN_M:
                return (f"机器人离查过的路 {d:.2f} m(> {route_ident.REJOIN_M:g} m):"
                        "接回去那一段没人查过")
        return ""

    def _pre_rotate_due(self, wire: list[list[float]] | None, here: Any) -> float | None:
        """D61:路开头的方向跟朝向差超过 :data:`PRE_ROTATE_RAD` → 先原地转到这个方向(回目标朝向)。"""
        if not wire or here is None or getattr(self, "_task", None) is None:
            return None                       # 只管有任务走廊的(没有走廊的照原来的规矩)
        h = _path_heading(wire, here.x, here.y)
        if h is None or abs(math.remainder(h - here.yaw, 2 * math.pi)) <= PRE_ROTATE_RAD:
            return None
        log.info("路开头朝 %.0f°,机器人朝 %.0f°:先原地转过去再交给控制器", math.degrees(h),
                 math.degrees(here.yaw))
        return h

    async def _prerot_step(self, here: Any, dt_s: float) -> None:
        """D61:交路之前原地转到路的方向(查过的路本来就是起点原地转那几格)。地图墙、守卫照样管;
        被挡 :data:`TURN_BLOCKED_S` 秒 → 不转了,照原样交给控制器(路照样受路线身份、走廊核)。"""
        h = self._prerot
        if self._look is not None and await self._look_go(None, here, dt_s):
            return                                         # 两侧没看过:先挪出去看清、倒回来,再转
        err = math.remainder(h - here.yaw, 2 * math.pi)
        done = abs(err) <= PRE_ROTATE_DONE_RAD
        wz = 0.0
        blocked = None
        if not done:
            top = max(MIN_TURN_RPS, min(self._wmax, TURN_ONLY_MAX_RPS))
            wz = math.copysign(min(top, max(MIN_TURN_RPS, abs(err))), err)
            if self._turn_hits_map(0.0, wz, here):
                blocked = "原地转会扫到地图上的墙"
            elif self.guard is not None and self.obstacles is not None:
                v = self._guard_check(0.0, wz)
                if v.stops and v.band_only and await self._look_go(v, here, dt_s, ret=True):
                    return                                 # 跟只差朝向的原地转同一条规矩
                if v.stops:
                    blocked = v.reason
        if blocked is not None:
            await self._send(0.0, 0.0, dt_s)
            now = self._secs()
            since = getattr(self, "_prerot_blocked", None)
            if since is None:
                self._prerot_blocked = now
                return
            if now - since < TURN_BLOCKED_S:
                return
            log.warning("交路前原地转被挡 %.0f 秒(%s):照原样交给控制器", now - since, blocked)
            done = True
        if not done:
            self._prerot_blocked = None
            await self._send(0.0, wz, dt_s)
            return
        await self._send(0.0, 0.0, dt_s)
        self._prerot, self._prerot_blocked = None, None
        self._here_seen = here
        self._resend_goal()

    def _task_why(self, wire: list[list[float]], *, quiet: bool = False) -> str:
        """D61:这条路违不违反这趟任务的走廊;违反 → 记 ``route_events["task"]``、发
        ``route_task_violation`` 事件、回原因(不派)。``quiet``(D62 候选):只记
        ``route_events["cand_task"]``,不发事件(候选本来就要筛)。"""
        task = getattr(self, "_task", None)
        if task is None:
            return ""
        why = task.violation(wire)
        if why and quiet:
            cnt = self.__dict__.setdefault("route_events", {"blocked": 0, "unauthorized": 0})
            cnt["cand_task"] = cnt.get("cand_task", 0) + 1
            return why
        if why:
            cnt = self.__dict__.setdefault("route_events", {"blocked": 0, "unauthorized": 0})
            cnt["task"] = cnt.get("task", 0) + 1
            log.warning("任务走廊:%s", why)
            if self.on_event is not None:
                self.on_event("route_task_violation", {"reason": why[:200], "task": task.as_dict()})
        return why

    def _route_note(self, kind: str, why: str) -> None:
        """SF10 原型:记一次路线身份事件。``blocked`` = 拦下了、没执行;``unauthorized`` = 发现
        Nav2 那边在执行别的路(应为 0)。"""
        cnt = self.__dict__.setdefault("route_events", {"blocked": 0, "unauthorized": 0})
        cnt[kind] = cnt.get(kind, 0) + 1
        ident = getattr(self, "_route_ident", None)
        log.warning("路线身份:%s —— %s", "拦下" if kind == "blocked" else "越权执行", why)
        if self.on_event is not None:
            self.on_event("route_" + kind, {"reason": why[:200],
                                            "ident": ident.as_dict() if ident else None})

    def _unverified(self, got: Any, op: str) -> str:
        """SF10:路线没查成 → 记一笔、发 ``route_unchecked``(``dispatched: false``),
        回拒绝用的失败码。
        超时、没路、不支持、出错分开报(``code``),都不派发。"""
        code = UNVERIFIED_CODES.get(got.code, "nav_unavailable")
        log.warning("%s:路线没查成 code=%s:%s —— 未验证的路线不派发(%s)", op, got.code, got.why,
                    code)
        if self.on_event is not None:
            self.on_event("route_unchecked", {"code": got.code, "reason": got.why[:200],
                                              "dispatched": False, "fail_code": code})
        return code

    async def _route_check(self, here: Any, pose: Pose, op: str) -> Any:
        async with self._feeding():
            return await self._route_check_now(here, pose, op)

    async def _route_check_now(self, here: Any, pose: Pose, op: str) -> Any:
        """导航 V1 第 2 节 Route Validator V1.0:向转接节点要一条路线(``plan``),沿路线查有效车身离
        地图墙的余量(:mod:`nexwar_agent.route_check`)。查不成(转接节点不支持、不回、规划器忙或说没路、
        没地图、出错)回 ``status == "unchecked"`` 的结果 —— 不等于通过;开发阶段 4(SF10)起
        :meth:`goto` 一律不派发(:meth:`_unverified`)。"""
        results = getattr(self.link, "plan_results", None)
        if results is None or self._map_dir is None:
            return route_check.unchecked("route_check_unavailable",
                                         "转接节点不支持规划请求或没有地图")
        self._plan_req = getattr(self, "_plan_req", 0) + 1
        rid = self._plan_req
        results.pop(rid, None)
        req = {"type": "plan", "req_id": rid,
               "start": [round(here.x, 3), round(here.y, 3), round(here.yaw, 4)],
               "goal": [pose.position.x, pose.position.y, pose.yaw]}
        if getattr(self, "_o2", None) is not None:
            req["candidate"] = True            # D62:跟路时也能要(转接节点只在规划器空着时给)
        self.link.send(req)
        deadline = time.monotonic() + PLAN_WAIT_S
        while rid not in results and time.monotonic() < deadline:
            await asyncio.sleep(PLAN_POLL_S)
        if rid not in results:
            # SF10:Nav2 规划器自己最多搜 5 s —— 同一个请求再等 PLAN_LATE_S(合计 6 s)
            log.info("%s:%g 秒没等到规划结果,同一个请求再等 %g 秒", op, PLAN_WAIT_S, PLAN_LATE_S)
            deadline = time.monotonic() + PLAN_LATE_S
            while rid not in results and time.monotonic() < deadline:
                await asyncio.sleep(PLAN_POLL_S)
        m = results.pop(rid, None)
        if m is None:
            return route_check.unchecked("route_check_timeout",
                                         f"{PLAN_WAIT_S + PLAN_LATE_S:g} 秒没等到规划结果")
        if not m["ok"]:
            return route_check.unchecked("no_route",
                                         f"规划器没给路线({m.get('reason', '')})")
        self._plan_poses = m["poses"]
        try:
            walls = await self._route_walls()
            return await asyncio.to_thread(route_check.check_route, m["poses"], *walls)
        except Exception as exc:                          # 查不了:算没查成
            log.exception("%s:路线检查出错", op)
            return route_check.unchecked("route_check_error", f"路线检查出错:{exc}"[:200])

    async def _relaxed_yaw(self, here: Any, pose: Pose, got: Any,
                           op: str) -> tuple[Pose, Any] | None:
        """照要的朝向查不过(或只能靠局部搜索):朝开进去的方向直着能过就改成这个(:data:`GOAL_YAW_RELAX_RAD`)。
        只在引擎说这个点朝向不要紧(:attr:`yaw_free`,不拍照、不看云台、没检查项)时放宽
        (外审 11-17 I1)。"""
        if not self._yaw_free_now or got.status == "unchecked" or (got.ok and not got.path):
            return None
        pts = getattr(self, "_plan_poses", None) or []
        gx, gy = pose.position.x, pose.position.y
        if len(pts) < 2 or math.dist((pts[-1][0], pts[-1][1]), (gx, gy)) > 0.3:
            return None
        h = None
        for p in reversed(pts[:-1]):
            if math.dist((p[0], p[1]), (gx, gy)) >= GOAL_APPROACH_M:
                h = math.atan2(gy - p[1], gx - p[0])
                break
        if h is None or abs(math.remainder(h - pose.yaw, 2 * math.pi)) < GOAL_YAW_RELAX_RAD:
            return None
        alt_pose = Pose.from_xy_yaw(gx, gy, h)
        self._planning = True
        try:
            alt = await self._route_check(here, alt_pose, f"{op}(朝向按开进去的方向)")
        finally:
            self._planning = False
        if alt.status == "unchecked" or not alt.ok or alt.path:
            return None
        log.warning("%s:终点要朝 %.0f° 那儿转不过来(%s),改成朝开进去的方向 %.0f° 到点", op,
                    math.degrees(pose.yaw), got.why[:80] if not got.ok else "只能靠局部搜索的路",
                    math.degrees(h))
        self.yaw_relaxed = (round(math.degrees(pose.yaw)), round(math.degrees(h)))
        if self.on_event is not None:
            self.on_event("goal_yaw_relaxed", {"x": round(gx, 2), "y": round(gy, 2),
                                               "want_deg": round(math.degrees(pose.yaw)),
                                               "yaw_deg": round(math.degrees(h))})
        return alt_pose, alt

    async def _detour(self, here: Any, pose: Pose, got: Any, op: str) -> Any:
        async with self._feeding():
            return await self._detour_now(here, pose, got, op)

    async def _detour_now(self, here: Any, pose: Pose, got: Any, op: str) -> Any:
        """路线检查卡在一处(用户 11-15:整趟走完优先):本趟把那一处(半径 :data:`AVOID_R`)临时标成
        绕开,送图,重新要路线、重新查。过了回新的检查结果(标记留着,Nav2 自己规划也绕);不过、没查成
        都撤掉标记回 None。卡的地方离机器人、离终点太近不标(不许把自己、终点圈进去)。"""
        if here is None or got.at is None:
            return None
        ax, ay = float(got.at[0]), float(got.at[1])
        if (math.dist((ax, ay), (here.x, here.y)) < AVOID_R + 0.6
                or math.dist((ax, ay), (pose.position.x, pose.position.y)) < AVOID_R + 0.6
                or any(math.dist((ax, ay), p) < AVOID_R for p in self._avoid)):
            return None
        self._avoid.append((ax, ay))
        self._send_map()
        log.warning("%s:卡在 (%.2f, %.2f),本趟把那一处标成绕开,重新查一条", op, ax, ay)
        alt = await self._route_check(here, pose, f"{op}(绕开)")
        if alt.status == "ok":
            log.info("%s:绕开 (%.2f, %.2f) 的那条过了(最窄处剩 %.2f m)", op, ax, ay, alt.margin)
            if self.on_event is not None:
                self.on_event("route_detour", {"x": round(ax, 2), "y": round(ay, 2),
                                               "margin": round(float(alt.margin), 3)})
            return alt
        log.warning("%s:绕开那一处也不行(%s),撤掉标记", op, alt.why[:120])
        self._avoid.remove((ax, ay))
        self._send_map()
        return None

    async def _via_check(self, here: Any, pose: Pose, via: list, op: str) -> Any:
        """有路网时的路线检查(外审 POC I5):沿 当前位置 → 途经点 → 目标 这条折线查余量;直段朝向不变、
        拐角原地转(:func:`_corner_poses`)。转接节点不会规划(老的)、没地图时跟
        :meth:`_route_check` 一样不查。"""
        if getattr(self.link, "plan_results", None) is None or self._map_dir is None:
            return route_check.unchecked("route_check_unavailable",
                                         "转接节点不支持规划请求或没有地图")
        pts = [(here.x, here.y), *[(float(x), float(y)) for x, y in via],
               (pose.position.x, pose.position.y)]
        poses = _fillet_poses(pts, here.yaw, pose.yaw)     # D61:中间拐角走圆弧
        try:
            walls = await self._route_walls()
            return await asyncio.to_thread(route_check.check_route, poses, *walls)
        except Exception as exc:                          # 查不了:算没查成
            log.exception("%s:路线检查(路网)出错", op)
            return route_check.unchecked("route_check_error", f"路线检查出错:{exc}"[:200])

    async def _route_walls(self) -> tuple[Any, float, tuple[float, float]]:
        """地图墙(原分辨率,不降采样:余量只差 0.2 m,粗格子会错一格);按地图目录缓存。"""
        d = self._map_dir
        cached = getattr(self, "_walls_cache", None)
        if cached is not None and cached[0] == d:
            return cached[1]
        from nexwar_contract.planning.costmap import load_floor
        free, res, origin = await asyncio.to_thread(load_floor, Path(d))
        walls = (~np.asarray(free, dtype=bool), float(res), (float(origin[0]), float(origin[1])))
        self._walls_cache = (d, walls)
        return walls

    async def _snap_for_nav2(self, here: Any, pose: Pose, op: str) -> Pose:
        """W71(11-03 商场):终点只是落在地图墙的膨胀圈里 → 挪到最近能站的点再交给 Nav2(跟自己的规划、
        站点查可达同一条规矩)。站点说到得了,Nav2 却判终点在致命带里规划失败。查不了就原样。"""
        if self._base is None or here is None:
            return pose
        try:
            # Nav2 的机身是长方形、斜着停也得放得下:挪点照旧按外接圆(备用规划那个小半径只管找路)
            cm = await self._costmap_async(self._margin(here, pose), cmod.ROBOT_RADIUS_M)
            snapped = self._snap_goal(cm, pose, cmod.ROBOT_RADIUS_M)
        except Exception:                                 # 只是改善,查不了照原样
            log.exception("%s:查终点贴不贴墙没成,照原样交给 Nav2", op)
            return pose
        if snapped is None:
            return pose
        log.info("%s:终点 (%.2f, %.2f) 贴着墙(膨胀圈里),改去最近能站的 (%.2f, %.2f)", op,
                 pose.position.x, pose.position.y, snapped.position.x, snapped.position.y)
        return snapped

    # ------------------------------------------------------------ D62 方案 2 原型

    def _path_ctl(self) -> str:
        return D62_CONTROLLER if getattr(self, "_o2", None) is not None else PATH_CONTROLLER

    def _o2_grant(self, *, lazy: bool = False) -> None:
        """给此刻在走的这条查过的路签授权(``lazy``:还没有本目标的授权、握手到了再签)。"""
        o2 = getattr(self, "_o2", None)
        ident = getattr(self, "_route_ident", None)
        if o2 is None or ident is None or self._nav2_goal is None:
            return
        g = o2.auth.grant
        if lazy and g is not None and g.goal_id == str(self._nav2_goal) \
                and g.route_digest == ident.digest:
            return
        r = o2.grant(self._nav2_goal, getattr(ident, "task", "") or "",
                     ident.digest)
        if isinstance(r, option2_mod.MA.Verdict) and not lazy:
            log.info("D62:目标 %s 暂时签不了授权(%s),握手到了再签", self._nav2_goal, r.why)

    def _o2_classify(self) -> Any:
        """扫掠验证器每拍的来源:地图墙(缓存的原分辨率)∪ 实时障碍。"""
        cached = getattr(self, "_walls_cache", None)
        if cached is None or cached[0] != self._map_dir:
            return None
        here = getattr(self, "_o2_here", None)
        return option2_mod.classifier(cached[1], self.obstacles, here,
                                      tuple(self._odom_pose) if self._odom_pose else None)

    def _o2_refused(self, why: str, here: Any) -> None:
        now = self._secs()
        if getattr(self, "_o2_blocked_since", None) is None:
            self._o2_blocked_since = now
            self._route_note("blocked", f"D62 不放行:{why}"[:200])
        if self.on_event is not None and getattr(self, "_o2_said", "") != why[:40]:
            self._o2_said = why[:40]
            self.on_event("d62_refused", {"why": why[:200], "goal": self._nav2_goal,
                                          "x": round(here.x, 2), "y": round(here.y, 2)})

    def _o2_cand_due(self, here: Any, tgt: Any) -> None:
        """跟路时每 :data:`D62_CAND_S` 秒在后台要一次候选(不停车;规划器空着才给)。"""
        if self._o2 is None or tgt is None or self._nav2_goal is None \
                or getattr(self, "_route_ident", None) is None:
            return
        t = self._o2_cand_task
        now = self._secs()
        if (t is not None and not t.done()) or now - self._o2_cand_at < D62_CAND_S:
            return
        self._o2_cand_at = now
        self._o2_cand_task = asyncio.ensure_future(self._o2_candidate(here, tgt))

    async def _o2_candidate(self, here: Any, tgt: Any) -> None:
        try:
            async with self._o2_lock:
                await self._route_walls()
                got = await self._route_check_now(here, tgt, "D62 候选")
            if got.status == "unchecked" or not got.ok:
                return
            wire = self._wire_checked(got)
            if wire is None or self._task_why(wire, quiet=True):
                return
            self._o2_cand = (self._secs(), (here.x, here.y), got, wire)
        except Exception:                                 # 候选没要成就算了
            log.exception("D62 候选出错")

    def _route_note_cand(self, wire: list) -> None:
        cnt = self.__dict__.setdefault("route_events", {"blocked": 0, "unauthorized": 0})
        cnt["cand_adopted"] = cnt.get("cand_adopted", 0) + 1
        if self.on_event is not None:
            self.on_event("d62_candidate_adopted", {"poses": len(wire), "goal": self._nav2_goal})

    async def _send(self, vx: float, wz: float, dt_s: float) -> None:
        """D62:代理自己发的每一拍(原地转、看清、退路、脱困)也过车体扫掠;
        Nav2 那拍已经过了的不重查。"""
        o2 = getattr(self, "_o2", None)
        if o2 is not None and (vx or wz) and not self._o2_checked:
            here = getattr(self, "_o2_here", None)
            if here is None:
                o2.counts["no_pose"] = o2.counts.get("no_pose", 0) + 1
                why = "没有位姿"
            else:
                why = o2.sweep_why((here.x, here.y, here.yaw), vx, wz, "agent")
            if why:
                if getattr(self, "_o2_own_said", "") != why[:40]:
                    self._o2_own_said = why[:40]
                    log.info("D62:代理自己的这拍不执行:%s", why)
                vx, wz = 0.0, 0.0
        self._o2_checked = False
        if o2 is not None and D62_LOG and (vx or wz):
            self._o2_log(vx, wz)
        self._o2_src = None
        await super()._send(vx, wz, dt_s)

    def _o2_log(self, vx: float, wz: float) -> None:
        """原始字段(不写判断结论):裁判自己判这一拍合不合法。"""
        import json
        o2, g = self._o2, self._o2.auth.grant
        here, ident = self._o2_here, getattr(self, "_route_ident", None)
        src = getattr(self, "_o2_src", None) or ("agent", None)
        ack = o2.auth.ack
        row = {"t": round(self._secs(), 3), "vx": round(vx, 3), "wz": round(wz, 3),
               "src": src[0], "cmd_goal": src[1], "nav_goal": self._nav2_goal,
               "pose": [round(here.x, 3), round(here.y, 3), round(here.yaw, 4)] if here else None,
               "session": o2.session, "map_digest": o2.map_digest,
               "route_digest": ident.digest if ident is not None else None,
               "ack": None if ack is None else {"session": ack.session, "map": ack.map_digest,
                                                "epoch": ack.executor_epoch},
               "ack_tf_stamp": o2.ack_tf_stamp,
               "grant": None if g is None else {"gen": g.gen, "goal": g.goal_id,
                                                "route": g.route_digest, "session": g.session,
                                                "map": g.map_digest, "epoch": g.executor_epoch,
                                                "kind": g.kind, "expires": round(g.expires, 3)},
               "cancelling": o2.auth.cancelling}
        try:
            with open(D62_LOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _o2_take(self, here: Any) -> Any:
        """新鲜、起点就在脚下的候选 → (查过的结果, wire);没有 → None。"""
        c = self._o2_cand
        ident = getattr(self, "_route_ident", None)
        if c is None or self._secs() - c[0] > D62_CAND_FRESH_S \
                or math.dist(c[1], (here.x, here.y)) > D62_CAND_NEAR_M \
                or (ident is not None and route_ident.digest(c[3]) == ident.digest):
            return None
        self._o2_cand = None
        return c[2], c[3]

    def _cancel_nav2(self) -> None:
        g, self._nav2_goal = self._nav2_goal, None
        if getattr(self, "_o2", None) is not None and g is not None \
                and not getattr(self, "_o2_replacing", False):
            self._o2.cancel()
        if g is not None and self.link is not None:
            self.link.send({"type": "cancel", "goal_id": g})

    def _travel(self, here: Any) -> tuple[tuple[float, float, float], float]:
        """走 Nav2 的那一段按真在走的方向查(外审 R6):Nav2 会往后退(脱困 BackUp、MPPI 倒车)。"""
        if self._nav2_goal is None or self._travel_sign is None:
            return super()._travel(here)
        return (here.x, here.y, here.yaw), _heading(here.yaw, self._travel_sign)

    def _backstop_to(self, here: Any, sign: int | None) -> tuple[str, Any]:
        self._travel_sign = sign
        try:
            return self._backstop(here)
        finally:
            self._travel_sign = None

    def _zone_cap_to(self, here: Any, sign: int) -> float:
        self._travel_sign = sign
        try:
            return self._zone_cap(here)
        finally:
            self._travel_sign = None

    def _log_cap(self, cap: float, parts: dict[str, float]) -> None:
        """真机 11-20(商场一路 0.19 m/s、日志里看不出为什么):限速变了 :data:`CAP_LOG_STEP`
        以上、或者卡住它的原因换了,记一行(原因、各项数值)。"""
        why = min(parts, key=lambda k: parts[k])
        last = getattr(self, "_cap_logged", None)
        if last is not None and last[1] == why and abs(last[0] - cap) < CAP_LOG_STEP:
            return
        self._cap_logged = (cap, why)
        log.info("限速 %.2f m/s,卡在「%s」(%s)", cap, why, "、".join(
            f"{k} {'不限' if math.isinf(v) else f'{v:.2f}'}" for k, v in parts.items()))

    def _slow_cap(self, here: Any, sign: int) -> float:
        """限速区的上限(外审 R4、复查 N2):机身(行进方向上从机尾到机头再往前半米、机身宽)这块矩形
        压上的限速区里最低的那个。按多边形相交算(原来每 10 cm 取一个点,窄的区会漏)。"""
        zs = self.zones.zones if self.zones is not None else ()
        slow = [z for z in zs if z.kind == "slow" and z.max_speed_mps and not z.keep_out]
        if not slow:
            return math.inf
        g = self.guard
        hl = getattr(g, "body_len", BODY_LEN) / 2 + getattr(g, "margin", BASE_MARGIN)
        hw = getattr(g, "body_wid", BODY_WID) / 2 + getattr(g, "margin", BASE_MARGIN)
        h = _heading(here.yaw, sign)
        c, sn = math.cos(h), math.sin(h)
        rect = tuple((here.x + c * dx - sn * dy, here.y + sn * dx + c * dy)
                     for dx, dy in ((-hl, -hw), (hl + 0.5, -hw), (hl + 0.5, hw), (-hl, hw)))
        v = math.inf
        for z in slow:
            if _overlap(rect, tuple(z.polygon)):
                v = min(v, float(z.max_speed_mps))
        return v

    async def stop(self) -> None:
        self._cancel_nav2()
        await super().stop()

    async def _enter_terminal(self, status: NavStatus) -> None:
        self._turn_only = None
        self._prerot = None
        self._look, self._look_tries = None, 0
        self._man = self._back = None
        if getattr(self, "_avoid", None):
            self._avoid = []                               # 临时绕开的只管这一趟
            self._send_map()
        self._edge, self._fwd_ref = None, None
        self._turn_blocked_at = None
        self._goal_msg, self._quiet_since = None, None
        self._near_best = None
        self._prog_reset()
        if status is not NavStatus.SUCCEED:
            self._cancel_nav2()
        self._nav2_goal = None
        if self._guard_told and self.on_event is not None:
            self.on_event("nav_unblocked", {"waited_s": 0.0, "detour": False})
        self._guard_since, self._guard_told = None, False
        await super()._enter_terminal(status)

    def current_path(self) -> tuple[tuple[float, float], ...] | None:
        """正在走的路线(站点地图上画):走 Nav2 的那一段是 Nav2 最近一次规划出的(转接节点抽稀过);
        退回自己规划的那一段照旧。"""
        if self._nav2_goal is None:
            return super().current_path()
        p = getattr(self.link, "plan", None)
        return p[1] if p is not None and p[0] == self._nav2_goal else None

    def health(self) -> dict[str, Any]:
        """设备健康里的一条(``nav2``):Nav2 就绪没有;没就绪写清楚为什么、导航退回自己的规划。"""
        from nexwar_contract.devices import device
        why = self.nav2_ready()
        if not why:
            return device("nav2", "online", "Nav2 就绪")
        return device("nav2", "offline", f"{why};导航退回自己的规划")

    # ------------------------------------------------------------ 每拍

    def on_loc_session(self, n: int) -> None:
        """P3-I4:Nav2 这头的提交那一步 —— 转接那头缓存的速度作废,记下切换时刻:之后只认切换以后
        收到的速度,控制器的还要等切换以后的新路线(Nav2 按新的 map→odom 重新规划)。"""
        super().on_loc_session(n)
        if self.link is not None:
            self.link.cmd = None
            self._loc_switch = int(getattr(self.link, "_rx", 0))
            self._switch_plan = None

    def loc_ack_why(self, session: int, map_ref: tuple[str, str]) -> str:
        """P5-I5:Nav2 这头的回执 —— 切换之后,在走的目标要等 Nav2 按新的 map→odom 出了本目标的新路线
        (控制器的速度才认);没在走目标的,切过去就算。TF 本身不带会话号:这里以「切换以后的新路线」
        作 TF 已用上新坐标的证据(登记:TF 按会话打标签要定位器那边一起改)。"""
        why = super().loc_ack_why(session, map_ref)
        if why:
            return why
        if (self.link is not None and self._nav2_goal is not None and self._loc_switch is not None
                and self._status in (NavStatus.INITIALIZING, NavStatus.ACTIVE)):
            last = getattr(self.link, "plan_last_rx", None)
            p = getattr(self.link, "plan", None)
            if self._switch_plan is None and not (
                    last is not None and last > self._loc_switch and p is not None
                    and p[0] == self._nav2_goal):
                return "等 Nav2 按新会话出路线"
        return ""

    async def step(self, dt_s: float) -> None:
        await super().step(dt_s)
        self._feed()

    def _pose_vel(self, x: float, y: float, yaw: float) -> list[float]:
        """机身系的实测速度,**按里程位置的变化算**(低通):厂家里程报的速度低速时不可信 —— 原地踏步
        也报在走(2026-10-29 实测),Nav2 会以为狗在动。"""
        t = self._now() / 1000.0
        prev, self._vel_prev = getattr(self, "_vel_prev", None), (t, x, y, yaw)
        v = getattr(self, "_vel", [0.0, 0.0, 0.0])
        if prev is None or t - prev[0] <= 1e-3 or t - prev[0] > 1.0:
            self._vel = [0.0, 0.0, 0.0]
            return self._vel
        dt = t - prev[0]
        dx, dy = x - prev[1], y - prev[2]
        c, s = math.cos(yaw), math.sin(yaw)
        raw = [(c * dx + s * dy) / dt, (-s * dx + c * dy) / dt,
               math.remainder(yaw - prev[3], 2 * math.pi) / dt]
        self._vel = [VEL_ALPHA * r + (1 - VEL_ALPHA) * o for r, o in zip(raw, v, strict=True)]
        return self._vel

    def _feed(self) -> None:
        """时钟、里程、``map→odom``、新的感知栅格送给转接节点。"""
        if self.link is None:
            return
        self.link.tick()
        self._t_ms = max(self._t_ms + 1, int(self._now()))
        # 复查 N2:按实际许的发(不再垫到最低档 0.3);0 在 Nav2 里是「不限」,所以垫到能走起来的最低速度
        self._nav2_speed = round(max(min(getattr(self, "_vis", V_BASE), self._vlim(),
                                         self._slow), MIN_TRAVEL_MPS), 3)
        ox, oy, oyaw = self._odom_pose
        est = self.anchor.estimate((ox, oy, oyaw)) if self.anchor.ok(self.odom_ok) else None
        mo = None if est is None else _compose_map_odom(est, (ox, oy, oyaw))
        tick = {"type": "tick", "t_ms": self._t_ms, "odom": [ox, oy, oyaw],
                "vel": self._pose_vel(ox, oy, oyaw), "map_odom": mo,
                # 复查 N2:按实际许的发(不再垫到最低档 0.3);0 在 Nav2 里是「不限」,所以
                # 垫到能走起来的最低速度(再低代理这边也会停)
                "speed": self._nav2_speed}
        o2 = getattr(self, "_o2", None)
        if o2 is not None:
            sess = getattr(self, "loc_session", None)
            tick["loc_session"] = sess
            o2.on_tick(self._t_ms, est if mo is not None else None, sess)
            vel = getattr(self, "_vel", None)
            still = vel is not None and math.hypot(vel[0], vel[1]) < D62_STILL_MPS \
                and abs(vel[2]) < D62_STILL_RADPS \
                and abs(getattr(self, "_v_meas", 1.0)) < D62_STILL_MPS
            if o2.auth.cancelling is not None and still:
                o2.stopped()                     # 取消以后**里程实测**停稳才签新授权
            ack = getattr(self.link, "ack", None)
            if ack is not None:
                self.link.ack = None
                why = o2.on_ack(ack, self._t_ms)
                if why and why != getattr(self, "_o2_ack_said", ""):
                    log.info("D62 握手没过:%s", why)
                self._o2_ack_said = why
        self.link.send(tick)
        view = self.obstacles
        frames = getattr(view, "frames", None)
        if frames:
            f = frames[0]
            if f.at != self._grid_at:
                self._grid_at = f.at
                self.link.send({"type": "grid", "t_ms": self._t_ms, "pose": list(f.pose),
                                "res": float(f.res), "size": int(f.size),
                                "occ": pack_bits(bytes(f.occ), f.size),
                                "known": pack_bits(bytes(f.known), f.size)})

    async def _drive(self, here: Any, dt_s: float) -> None:
        self._o2_here = here                # D62:这一拍里所有发出去的速度都按此刻位姿查扫掠
        if getattr(self, "_prerot", None) is not None:
            await self._prerot_step(here, dt_s)
            return
        if self._turn_only is not None:
            await self._turn_step(here, dt_s)
            return
        if getattr(self, "_edge", None) is not None:
            await self._edge_step(here, dt_s)
            return
        if getattr(self, "_man", None) is not None:
            await self._man_step(here, dt_s)
            return
        if getattr(self, "_back", None) is not None:
            await self._back_step(here, dt_s)
            return
        self._here_seen = here
        if self._o2 is not None and self._nav2_goal is not None and getattr(self, "_route_ident",
                                                                            None) is not None:
            self._o2_cand_due(here, self._target)
            b = getattr(self, "_o2_blocked_since", None)
            ident = getattr(self, "_route_ident", None)
            cand = self._o2_cand
            if b is not None and self._secs() - b >= D62_BLOCK_S \
                    and getattr(self, "_recheck_due", None) is None and cand is not None \
                    and route_ident.digest(cand[3]) != ident.digest \
                    and getattr(self, "_o2_swaps", 0) < D62_SWAPS:
                self._o2_blocked_since = None
                self._o2_swaps = getattr(self, "_o2_swaps", 0) + 1
                self._recheck_due = "D62:当前路被拦,换候选"
        due = getattr(self, "_recheck_due", None)
        if due is not None:
            # SF10 原型:重发被拦下、换目标、走偏了 —— 停在这儿,从这儿重查一条
            self._recheck_due = None
            n = getattr(self, "_route_gate_rechecks", 0) + (0 if due.startswith("D62") else 1)
            self._route_gate_rechecks = n
            tgt = self._target
            if tgt is None or n > ROUTE_GATE_RECHECKS:
                await self._send(0.0, 0.0, dt_s)
                await self._fail(f"路线身份对不上({due[:80]}),重查 {n - 1} 次还不行,停在这儿",
                                 code="nav_unavailable")
                return
            await self._recheck_route(here, tgt, due)
            return
        if self._nav2_goal is None:
            await super()._drive(here, dt_s)              # 这一段走的是自己的规划
            return
        if self._hold:
            await self._send(0.0, 0.0, dt_s)
            return
        vm, lv = self._v_meas, self._last_vx
        # 外审 R6:按真在走的方向查;复查 N5:实测刚过零、上一条命令还没停(可能还在执行)时按那条的方向
        moving = (1 if vm > 0.02 else -1 if vm < -0.02 else
                  1 if lv > 1e-6 else -1 if lv < -1e-6 else None)
        verdict, z = self._backstop_to(here, moving)
        if verdict == "inside":
            await self._inside_nogo(z, here)
            return
        if verdict == "near":
            await self._send(0.0, 0.0, dt_s)              # 这一拍刹住;Nav2 的地图里那是致命格
            return
        link = self.link
        while link.goal_states:
            m = link.goal_states.popleft()
            if m["goal_id"] != self._nav2_goal or m["state"] == "accepted":
                continue
            if m["state"] == "succeeded":
                await self._enter_terminal(NavStatus.SUCCEED)
                return
            await self._nav2_failed(m, here)
            return
        why = self.nav2_ready()
        if why and any(k in why for k in NAV2_TRANSIENT):
            # 真机 11-20:代理卡了一阵(事件循环 10 s 没动)、恢复以后转接节点的状态还写着
            # 「代理未在送时钟」—— 先停车、照常送时钟,等它最多 NAV2_SETTLE_S;还不行才判失败
            # (以前当场失败,一趟跳 7 个点)
            now = self._secs()
            since = getattr(self, "_unready_since", None)
            if since is None:
                self._unready_since = since = now
                log.warning("走着走着 Nav2 一时不能用:%s(停车等它,最多 %g 秒)", why, NAV2_SETTLE_S)
            if now - since < NAV2_SETTLE_S:
                await self._send(0.0, 0.0, dt_s)
                return
        if why:
            self._unready_since = None
            log.warning("走着走着 Nav2 不能用了:%s(这一趟判失败)", why)
            await self._fail(why, code="nav_unavailable")
            return
        if getattr(self, "_unready_since", None) is not None:
            log.info("Nav2 又能用了(等了 %.1f 秒),接着走", self._secs() - self._unready_since)
            self._unready_since = None
        if await self._route_watch(here, dt_s):
            return
        tgt = self._target
        if tgt is not None and math.dist((here.x, here.y), (tgt.position.x, tgt.position.y)) \
                <= TURN_ONLY_M and abs(math.remainder(tgt.yaw - here.yaw, 2 * math.pi)) \
                > TURN_TAKEOVER_RAD:
            # 工单 11-02-18:到了 xy 容差、只差朝向 —— Nav2 在这儿常常转不起来(三次没进展、卡 50 s),
            # 代理取消它的目标,自己原地转
            log.info("Nav2 到了目标附近、只差朝向 %.0f°:代理接过来原地转",
                     math.degrees(math.remainder(tgt.yaw - here.yaw, 2 * math.pi)))
            self._cancel_nav2()
            # 先直走看清的路上经过了目标:那段直走撤掉(不然走完它、在离目标 1 m 的地方转、算到了;
            # 办公楼仿真 11-17)。站在目标上转,两侧没看过的照常先挪出去看清、再倒回来
            self._look = None
            self._turn_only, self._turn_err = tgt.yaw, None
            await self._turn_step(here, dt_s)
            return
        if tgt is not None and await self._near_stalled(here, tgt, dt_s):
            return
        if tgt is not None and self._uturn_due(here, tgt):
            self._start_uturn(here)
            await self._man_step(here, dt_s)
            return
        if tgt is not None:
            self._watch_progress(here, tgt)
            if await self._recover_check(here, tgt, dt_s):
                return
        c = link.cmd
        now = link._now()
        if (c is not None and self._loc_switch is not None
                and (len(c) <= 7 or c[7] <= self._loc_switch)):
            c = None                       # P3-I4:定位会话切换之前收到的(旧坐标上算的)
        if c is None or now - c[0] > CMD_FRESH_S:
            await self._send(0.0, 0.0, dt_s)
            self._watch_stall(self._secs())
            return
        self._quiet_since = None
        if len(c) > 5 and c[5] != self._nav2_goal:
            # 外审 R7、复查 N3:别的目标的、转接节点那会儿没在走目标(没标号)的速度都不认
            await self._send(0.0, 0.0, dt_s)
            return
        src = c[6] if len(c) > 6 else "ctl"
        if src == "beh" and self._o2 is not None:
            # D62:行为树脱困动作的速度 —— 授权有效、车体扫掠过了才执行
            self._o2.renew()
            g = self._o2.auth.grant
            ok = g is not None and str(self._nav2_goal) == g.goal_id \
                and self._o2.clock() <= g.expires
            why = "" if ok else "没有有效授权"
            if ok:
                why = self._o2.sweep_why((here.x, here.y, here.yaw), c[2], c[4], "recovery")
            if why:
                self._route_note("blocked", f"脱困动作不执行:{why}"[:200])
                await self._send(0.0, 0.0, dt_s)
                return
            self._o2_src = ("beh", c[5] if len(c) > 5 else None)
            self._o2_checked = True
        elif src == "beh":
            # SF10 原型:照查过的路走是直接调控制器(FollowPath),不经行为树 —— 行为树脱困动作
            # (BackUp / Spin)的速度不该出现;出现了不执行
            if getattr(self, "_beh_noted", None) != self._nav2_goal:
                self._beh_noted = self._nav2_goal
                self._route_note("blocked", "照路走时收到行为树脱困动作的速度(没经过查路线)")
            await self._send(0.0, 0.0, dt_s)
            return
        if src != "beh":
            # 复查 P1:控制器的速度要等这个目标自己的规划路线来了、而且比路线**晚到**才认 —— 控制器
            # 拿到新路线之后才出新目标的速度;路线之前收到(门槛打开前缓存着的)不管标的是谁都可能是
            # 上一个目标的。脱困动作(BackUp,复查第三轮 P4)常在规划不出来时做,不等路线;
            # 目标号照样要对。
            p = getattr(link, "plan", None)
            if p is None or p[0] != self._nav2_goal:
                await self._send(0.0, 0.0, dt_s)
                return
            prx = getattr(link, "plan_rx", {}).get(self._nav2_goal)
            if self._loc_switch is not None:
                # P3-I4:定位会话切换之后,控制器的速度要等 Nav2 按新坐标重新出的本目标路线来了、
                # 而且比它晚到才认
                last = getattr(link, "plan_last_rx", None)
                if (self._switch_plan is None and last is not None and last > self._loc_switch
                        and p is not None and p[0] == self._nav2_goal):
                    self._switch_plan = last
                if self._switch_plan is None or c[7] <= self._switch_plan:
                    await self._send(0.0, 0.0, dt_s)
                    return
            if len(c) > 7 and prx is not None and c[7] < prx:
                await self._send(0.0, 0.0, dt_s)
                return
        _, _, vx, _vy, wz = c[:5]
        self._osc_note(wz)
        sign = 1 if vx >= 0 else -1
        if abs(vx) > 1e-6 and sign != moving:
            verdict, z = self._backstop_to(here, sign)     # 要换方向:往要去的那边也查一遍
            if verdict == "inside":
                await self._inside_nogo(z, here)
                return
            if verdict == "near":
                await self._send(0.0, 0.0, dt_s)
                return
        vis, occ = self._vis_cap(here, sign), self._occ_cap(here, sign)
        self._vis = min(vis, occ)
        self._slow = self._slow_cap(here, sign)
        parts = {"看得清": vis, "遮挡": occ, "任务/巡逻/定位": self._vlim(),
                 "区域": self._zone_cap_to(here, sign), "限速区": self._slow}
        cap = min(parts.values())
        self._log_cap(cap, parts)
        # 工单 11-02-9:压前进、压转向都按同一个比例,走的还是 Nav2 算的那条弯(只压前进弯就变急,
        # 11-02 回程急拐向方块角、守卫一直拦)
        vx, wz = self._fit(vx, wz, cap)
        if self._turn_hits_map(vx, wz, here):
            from nexwar_agent.obstacles import Verdict
            self._guarded(Verdict(False, "原地转会扫到地图上的墙(窄处不转)"), here)
            await self._send(0.0, 0.0, dt_s)
            return
        if self.guard is not None and self.obstacles is not None and (abs(vx) > 1e-6
                                                                     or abs(wz) > 1e-6):
            v = self._guard_check(vx, wz)
            if v.cause == "unknown" \
                    and abs(vx) > UNKNOWN_SLOW_MPS:
                # 只有看不见的:快了就慢下来再查一遍;转向同比例压(导航 V1:走的还是 Nav2 那条弯)
                wz *= UNKNOWN_SLOW_MPS / abs(vx)
                vx = math.copysign(UNKNOWN_SLOW_MPS, vx)
                v = self._guard_check(vx, wz)
            # 开始挪了就挪完:中间几拍 Nav2 发别的(倒车撞墙之类)也接着挪(仿真 11-14:只挪了 0.1 m)
            if (self._look is not None or v.band_only) and await self._look_go(v, here, dt_s):
                return
            if v.stops:
                self._guarded(v, here)
                await self._send(0.0, 0.0, dt_s)
                return
        self._look = None
        if self._look_tries and math.dist(self._look_at, (here.x, here.y)) >= LOOK_RESET_M:
            self._look_tries = 0                           # 离上回挪的地方走远了:下回再被拦还能挪
        if self._guard_told and self.on_event is not None:
            self.on_event("nav_unblocked", {"waited_s": round(self._secs()
                                                              - (self._guard_since or 0), 1),
                                            "detour": True})
        self._guard_since, self._guard_told = None, False
        if await self._edge_stuck(here, vx):
            await self._send(0.0, 0.0, dt_s)
            return
        self._o2_src = (src, c[5] if len(c) > 5 else None)
        if self._o2 is not None and src != "beh":
            ident = getattr(self, "_route_ident", None)
            self._o2_grant(lazy=True)
            why = self._o2.cmd_why(vx, wz, (here.x, here.y, here.yaw),
                                   cmd_goal=c[5] if len(c) > 5 else None,
                                   nav_goal=self._nav2_goal,
                                   route_digest=ident.digest if ident is not None else None)
            if why:
                self._o2_refused(why, here)
                await self._send(0.0, 0.0, dt_s)
                return
            self._o2_blocked_since = None
            self._o2_checked = True
        self._trail_note(here)
        await self._send(vx, wz, dt_s)

    async def _edge_stuck(self, here: Any, vx: float) -> bool:
        """Nav2 让往前、走不动、机身横滚着:开始台阶脱困(:data:`EDGE_STALL_S`)。"""
        now = self._secs()
        ref = getattr(self, "_fwd_ref", None)
        if vx <= TURN_VX or ref is None or math.dist(ref[0], (here.x, here.y)) > EDGE_PROGRESS_M:
            self._fwd_ref = ((here.x, here.y), now) if vx > TURN_VX else None
            return False
        if now - ref[1] < EDGE_STALL_S or getattr(self, "_edge_tries", 0) >= EDGE_TRIES:
            return False
        try:
            imu = await self._hal.imu()
        except Exception:                                  # noqa: BLE001 - 读不到姿态就不判
            return False
        if not getattr(imu, "valid", False) or abs(imu.roll) < EDGE_ROLL_RAD:
            return False
        tgt = self._target
        side = 1.0 if imu.roll < 0 else -1.0               # 左边低(roll < 0)往左
        if tgt is not None:
            g = math.remainder(math.atan2(tgt.position.y - here.y, tgt.position.x - here.x)
                               - here.yaw, 2 * math.pi)
            if abs(g) > math.radians(10):
                side = math.copysign(1.0, g)
        self._edge_tries = getattr(self, "_edge_tries", 0) + 1
        self._fwd_ref = None
        log.warning("Nav2 让往前、%.0f 秒没走出 %.0f cm,机身横滚 %.1f°:多半是贴着台阶边打滑 —— "
                    "往%s转 %.0f°、退 %.2f m、斜着上(第 %d 次)", now - ref[1],
                    EDGE_PROGRESS_M * 100, math.degrees(imu.roll), "左" if side > 0 else "右",
                    math.degrees(EDGE_TURN_RAD), EDGE_BACK_M, self._edge_tries)
        self._cancel_nav2()
        self._edge = {"phase": "turn", "from": (here.x, here.y), "t": now,
                      "yaw": here.yaw + side * EDGE_TURN_RAD}
        return True

    async def _edge_step(self, here: Any, dt_s: float) -> None:
        """台阶脱困的一拍:转 → 退 → 斜着往前 → 交回 Nav2。"""
        e, now = self._edge, self._secs()
        moved = math.dist(e["from"], (here.x, here.y))
        if e["phase"] in ("back", "fwd"):
            done = moved >= (EDGE_BACK_M if e["phase"] == "back" else EDGE_FWD_M)
            vx = -EDGE_MPS if e["phase"] == "back" else EDGE_MPS
            vx, _ = self._deband(vx, 0.0)
            blocked = False
            if not done and self.guard is not None and self.obstacles is not None:
                v = self._guard_check(vx, 0.0)
                blocked = v.stops
            if not (done or blocked or now - e["t"] > EDGE_STEP_S):
                await self._send(vx, 0.0, dt_s)
                return
            await self._send(0.0, 0.0, dt_s)
            if e["phase"] == "back":
                self._edge = {**e, "phase": "fwd", "t": now, "from": (here.x, here.y)}
            else:
                self._edge = None
                self._resend_goal()
            return
        err = math.remainder(e["yaw"] - here.yaw, 2 * math.pi)
        wz = math.copysign(max(MIN_TURN_RPS, min(TURN_ONLY_MAX_RPS, abs(err))), err)
        blocked = self._turn_hits_map(0.0, wz, here)
        if not blocked and self.guard is not None and self.obstacles is not None:
            v = self._guard_check(0.0, wz, free_s=obstacles_mod.REC_FREE_S)  # 台阶脱困(用户 11-14)
            blocked = v.stops
        if abs(err) > TURN_DONE_RAD * 2 and not blocked and now - e["t"] <= EDGE_STEP_S:
            await self._send(0.0, wz, dt_s)
            return
        await self._send(0.0, 0.0, dt_s)
        self._edge = {**e, "phase": "back", "t": now, "from": (here.x, here.y)}

    # ------------------------------------------------------------ 恢复链(导航 V1 第 3、4 节)

    def _osc_note(self, wz: float) -> None:
        """记 Nav2 给的转向换没换号(看打转)。"""
        if abs(wz) < OSC_MIN_RPS:
            return
        sgn, now = (1 if wz > 0 else -1), self._secs()
        q = self._osc
        if not q or q[-1][1] != sgn:
            q.append((now, sgn))
        while q and now - q[0][0] > OSC_WINDOW_S:
            q.popleft()

    def _oscillating(self, now: float) -> bool:
        q = self._osc
        while q and now - q[0][0] > OSC_WINDOW_S:
            q.popleft()
        return len(q) - 1 >= OSC_REVERSALS

    def _step_event(self, level: int, action: str, ok: bool | None, here: Any, why: str,
                    took_s: float = 0.0) -> None:
        if self.on_event is not None:
            self.on_event("recovery_step", {"level": level, "action": action, "ok": ok,
                                            "reason": why[:200], "took_s": round(took_s, 1),
                                            "x": round(here.x, 2), "y": round(here.y, 2)})

    async def _recover_check(self, here: Any, tgt: Any, dt_s: float) -> bool:
        """没进展、打转 → 恢复链往下走一级。

        回 True = 这一拍归恢复链管了(在挪、或者已经停下判失败)。"""
        p = self._prog
        if p is None or getattr(self, "_quiet_since", None) is not None:
            # Nav2 一直不给速度的归 W70 的重发管(:meth:`_watch_stall`);恢复链管它在给、却没进展的
            return False
        now = self._secs()
        last = self._rec_at if self._rec_at is not None else -math.inf
        since = max(p[3], last)
        osc = now - p[3] >= OSC_WINDOW_S and now - last >= OSC_WINDOW_S and self._oscillating(now)
        if not osc and now - since < RECOVER_AFTER_S:
            return False
        why = ("原地来回扭(打转),离目标没近" if osc
               else f"{now - since:.0f} 秒没向目标靠近、也没挪窝")
        self._rec_level += 1
        self._rec_at = now
        self._osc.clear()
        if "replan" not in self._rec_tried:
            self._rec_tried.add("replan")
            log.warning("%s:恢复链 1 级 —— 重新规划(取消、重发目标) code=%s", why,
                        errcodes.tag(errcodes.nav("controller_stalled")))
            self._step_event(1, "replan", None, here, why)
            self._resend_goal()
            return False
        if "retreat" not in self._rec_tried and self._trail_len() >= RETREAT_MIN_M:
            self._start_retreat(here, why, level=self._rec_level)
            await self._back_step(here, dt_s)
            return True
        if "maneuver" not in self._rec_tried and self._map_dir is not None:
            self._start_maneuver(here, why, level=self._rec_level)
            await self._man_step(here, dt_s)
            return True
        log.warning("%s:恢复链试完了(重新规划、退原路、自己挪),停下等人接管", why)
        self._step_event(self._rec_level, "give_up", False, here, why)
        self.fail_final = True
        await self._send(0.0, 0.0, dt_s)
        await self._fail(f"卡住了:{why};重新规划、退原路、自己挪都试过了,在 ({here.x:.2f}, "
                         f"{here.y:.2f}),请遥控接管"[:200], code="controller_stalled")
        return True

    def _man_heading(self, here: Any) -> float:
        """自己挪要转到的方向:Nav2 最近那条路线上 :data:`MANEUVER_LOOK_M` 外的那一点;
        没有就朝目标。"""
        plan = getattr(self.link, "plan", None) if self.link is not None else None
        pts = plan[1] if plan and plan[0] == self._goal_id else ()
        for x, y in pts:
            if math.dist((x, y), (here.x, here.y)) >= MANEUVER_LOOK_M:
                return math.atan2(y - here.y, x - here.x)
        tgt = self._target
        if tgt is None:
            return here.yaw
        if math.dist((tgt.position.x, tgt.position.y), (here.x, here.y)) < 0.05:
            return tgt.yaw
        return math.atan2(tgt.position.y - here.y, tgt.position.x - here.x)

    def _uturn_want(self, here: Any) -> float | None:
        """Nav2 这个目标的路线上 :data:`MANEUVER_LOOK_M` 外那一点的方向;没有回 None。"""
        plan = getattr(self.link, "plan", None) if self.link is not None else None
        if not plan or plan[0] != self._nav2_goal or not plan[1] \
                or math.dist(plan[1][0], (here.x, here.y)) > UTURN_PLAN_NEAR_M:
            return None
        for x, y in plan[1]:
            if math.dist((x, y), (here.x, here.y)) >= MANEUVER_LOOK_M:
                return math.atan2(y - here.y, x - here.x)
        return None

    def _uturn_due(self, here: Any, tgt: Any) -> bool:
        if self._uturns >= UTURN_MAX or (self._ut_from is not None and math.dist(
                (here.x, here.y), self._ut_from) < UTURN_AFTER_M) \
                or math.dist((here.x, here.y), (tgt.position.x, tgt.position.y)) <= UTURN_GOAL_M:
            return False
        want = self._uturn_want(here)
        err = abs(math.remainder(want - here.yaw, 2 * math.pi)) if want is not None else 0.0
        if err < (UTURN_RAD if self._ut_since is None else UTURN_KEEP_RAD):
            if want is not None:                           # 一拍没路线(重规划中)不清
                self._ut_since = None
            return False
        now = self._secs()
        if self._ut_since is None:
            self._ut_since = now
        return now - self._ut_since >= UTURN_PERSIST_S

    def _start_uturn(self, here: Any) -> None:
        want = self._uturn_want(here)
        assert want is not None
        self._uturns += 1
        self._ut_from, self._ut_since = (here.x, here.y), None
        self._cancel_nav2()
        self._man = {"want": want, "t0": self._secs(), "steps": 0, "cur": None, "level": 0,
                     "why": "路线调头", "fail": None, "last": None, "kind": "uturn"}
        log.info("Nav2 的路线调头(要往 %.0f°,现在 %.0f°):代理接过来原地掉头(第 %d 回),转过来再交回",
                 math.degrees(want), math.degrees(here.yaw), self._uturns)
        if self.on_event is not None:
            self.on_event("nav_uturn", {"x": round(here.x, 2), "y": round(here.y, 2),
                                        "want_deg": round(math.degrees(want)),
                                        "yaw_deg": round(math.degrees(here.yaw))})

    def _start_maneuver(self, here: Any, why: str, *, level: int,
                        fail: tuple[str, str] | None = None) -> None:
        self._rec_tried.add("maneuver")
        self._cancel_nav2()
        want = self._man_heading(here)
        self._man = {"want": want, "t0": self._secs(), "steps": 0, "cur": None, "level": level,
                     "why": why, "fail": fail, "last": None, "fine": abs(math.remainder(
                         want - here.yaw, 2 * math.pi)) <= MANEUVER_DONE_RAD}
        log.warning("%s:恢复链 %d 级 —— 自己前后挪、分段转,转到 %.0f°(现在 %.0f°)再交回 Nav2",
                    why, level, math.degrees(want), math.degrees(here.yaw))
        self._step_event(level, "maneuver", None, here, why)

    def _man_pick(self, here: Any, want: float, walls: Any,
                  last: tuple[float, float] | None) -> tuple[float, float] | None:
        """挑下一小步 ``(vx, wz)``;都不行回 None。"""
        blocked, res, origin = walls
        x0, y0, yaw0 = here.x, here.y, here.yaw
        m0 = float(route_check.pose_margins([(x0, y0, yaw0)], blocked, res, origin)[0]) \
            + BASE_MARGIN
        thr = min(MANEUVER_CLEAR_M, m0 - 0.01)
        e0 = abs(math.remainder(want - yaw0, 2 * math.pi))
        best: tuple[float, float, float] | None = None
        n = max(1, round(MANEUVER_STEP_S / 0.1))
        for v in (MANEUVER_MPS, -MANEUVER_MPS, 0.0):
            for w in (MANEUVER_RPS, -MANEUVER_RPS, 0.0):
                if v == 0.0 and w == 0.0:
                    continue
                poses, (x, y, yaw) = [], (x0, y0, yaw0)
                for _ in range(n):
                    x += v * 0.1 * math.cos(yaw + w * 0.05)
                    y += v * 0.1 * math.sin(yaw + w * 0.05)
                    yaw += w * 0.1
                    poses.append((x, y, yaw))
                if not self._nogo_sweep_ok(here, poses):
                    continue
                ms = route_check.pose_margins(poses, blocked, res, origin) + BASE_MARGIN
                if float(ms.min()) < thr:
                    continue
                gain = e0 - abs(math.remainder(want - yaw, 2 * math.pi))
                score = gain + 0.5 * (float(ms[-1]) - m0)
                if w == 0.0 and last is not None and last[1] == 0.0 and last[0] == v:
                    score -= 0.05                          # 别一直往一个方向直着挪
                if score > 1e-3 and (best is None or score > best[0]):
                    best = (score, v, w)
        return None if best is None else (best[1], best[2])

    async def _man_finish(self, here: Any, ok: bool, dt_s: float) -> None:
        m, now = self._man, self._secs()
        self._man = None
        await self._send(0.0, 0.0, dt_s)
        took = now - m["t0"]
        if m.get("kind") != "uturn":                       # 掉头不是恢复链的一级
            self._step_event(m["level"], "maneuver", ok, here, m["why"], took)
            self._rec_at = now
        if ok:
            log.info("自己挪完了(%.0f 秒,%d 步,朝向 %.0f°):交回 Nav2", took, m["steps"],
                     math.degrees(here.yaw))
            self._prog_reset()
            self._resend_goal()
            return
        if m["fail"] is not None:
            if "retreat" not in self._rec_tried and self._trail_len() >= RETREAT_MIN_M:
                self._rec_level += 1
                self._start_retreat(here, m["why"], level=self._rec_level, fail=m["fail"])
                return
            why, code = m["fail"]
            log.warning("%s", why)
            await self._fail(why, code=code)
            return
        log.warning("自己挪了 %.0f 秒没挪出来:交回 Nav2,再没进展就停下", took)
        self._resend_goal()

    async def _man_step(self, here: Any, dt_s: float) -> None:
        """自己挪的一拍(恢复链 2 级)。"""
        m, now = self._man, self._secs()
        if self._look is not None and await self._look_go(None, here, dt_s):
            m["cur"] = None                                # 挪完看清了重挑这一步
            return
        err = math.remainder(m["want"] - here.yaw, 2 * math.pi)
        if abs(err) <= (MANEUVER_FINE_RAD if m.get("fine") else MANEUVER_DONE_RAD):
            await self._man_finish(here, True, dt_s)
            return
        cur = m["cur"]
        if cur is None or now - cur["t"] >= MANEUVER_STEP_S:
            if now - m["t0"] > MANEUVER_MAX_S or m["steps"] >= MANEUVER_MAX_STEPS:
                await self._man_finish(here, False, dt_s)
                return
            try:
                walls = await self._route_walls()
                pick = await asyncio.to_thread(self._man_pick, here, m["want"], walls, m["last"])
            except Exception:                              # 算不了就当挪不了
                log.exception("自己挪:挑下一步出错")
                pick = None
            if pick is None:
                await self._man_finish(here, False, dt_s)
                return
            cur = m["cur"] = {"v": pick[0], "w": pick[1], "t": now}
            m["steps"] += 1
            m["last"] = pick
        vx, wz = self._deband(cur["v"], cur["w"])
        v = await self._rec_safe(here, vx, wz)
        if v is not None:
            if v.cause == "data":
                await self._send(0.0, 0.0, dt_s)           # 看不清就等,不瞎挪
                return
            if (self._look is not None or v.band_only) and await self._look_go(v, here, dt_s):
                m["cur"] = None
                return
            self._guarded(v, here)                         # 挡着 / 看不见 / 扫到墙:下一拍重挑
            m["cur"] = None
            await self._send(0.0, 0.0, dt_s)
            return
        await self._send(vx, wz, dt_s)

    async def _rec_safe(self, here: Any, vx: float, wz: float) -> Any:
        """脱困动作(自己挪、沿原路倒退)发速度前最后一道检查(外审 POC r1 C2);过了回 None,不过回
        拦下的原因(``Verdict``)。

        1. 车身按这个速度走 :data:`REC_SWEEP_S` 秒扫过的范围不许压上地图墙、不许进禁行区(余量规矩跟
           挑步子一样:不低于 :data:`MANEUVER_CLEAR_M`,已经更贴就不许更贴);地图墙读不出来不动。
        2. 守卫:放行才走;看得见的挡(地图墙也算,外审 11-14)、障碍数据不新鲜不走;看不见的按守卫
           的规矩(外审 11-14):前进、只在车头视野里看不见,不超过 :data:`UNKNOWN_SLOW_MPS` 才走;
           两侧盲带、后退、原地转有看不见的不走。"""
        from nexwar_agent.obstacles import Verdict
        if abs(vx) < 1e-6 and abs(wz) < 1e-6:
            return None
        try:
            walls = await self._route_walls()
            ok = await asyncio.to_thread(self._sweep_ok, here, vx, wz, walls)
        except Exception:                                  # 查不了就不动
            log.exception("脱困:查车身扫过的范围出错,这一步不动")
            ok = False
        if not ok:
            return Verdict(False, "脱困这一步车身会扫到地图上的墙或禁行区")
        if self.guard is not None and self.obstacles is not None:
            v = self._guard_check(vx, wz, free_s=obstacles_mod.REC_FREE_S)   # 用户 11-14
            if v.ok:
                return None
            if v.cause == "data":
                return v
            if v.hits:
                # 外审 11-14:看得见的挡一律不动。原来挡点全是地图墙就放行(第 1 条按地图查过车身)——
                # 定位偏了,地图说不压、雷达看见的墙其实就在那
                return v
            if v.cause == "unknown" and abs(vx) <= UNKNOWN_SLOW_MPS + 1e-9:
                return None                                # 前进、看不见的只在车头视野里:慢着走
            return v                                       # 盲带 / 后退 / 原地转看不见、说不清:不动
        return None

    def _sweep_ok(self, here: Any, vx: float, wz: float, walls: Any) -> bool:
        """按 ``(vx, wz)`` 走 :data:`REC_SWEEP_S` 秒,整个车身一路上离地图墙的余量够不够、
        进没进禁行区。"""
        blocked, res, origin = walls
        x, y, yaw = here.x, here.y, here.yaw
        m0 = float(route_check.pose_margins([(x, y, yaw)], blocked, res, origin)[0]) + BASE_MARGIN
        thr = min(MANEUVER_CLEAR_M, m0 - 0.01)
        poses = []
        for _ in range(max(1, round(REC_SWEEP_S / 0.1))):
            x += vx * 0.1 * math.cos(yaw + wz * 0.05)
            y += vx * 0.1 * math.sin(yaw + wz * 0.05)
            yaw += wz * 0.1
            poses.append((x, y, yaw))
        if not self._nogo_sweep_ok(here, poses):
            return False
        ms = route_check.pose_margins(poses, blocked, res, origin) + BASE_MARGIN
        return bool(float(ms.min()) >= thr)

    def _nogo_sweep_ok(self, here: Any, poses: list) -> bool:
        """整个车身(机身矩形,不是中心)一路上离禁行区(含当禁行的限速区)的距离:不低于
        :data:`MANEUVER_CLEAR_M`,已经更近的不许更近(外审 POC r2 #3:原来只查中心,车尾扫进禁行区)。"""
        from nexwar_agent import zone_guard as zg
        for z in self._closed:
            c0 = zg.clearance((here.x, here.y, here.yaw), z, MANEUVER_CLEAR_M)
            if c0 <= 0.0:
                return False          # 已经压上禁行区:不自动挪(外审 POC r3 #2:相交以后距离恒为 0)
            # 不许碰上;已经比 MANEUVER_CLEAR_M 近的,一点都不许更近(外审 POC r4 #1:原来还让 1 cm)
            thr = min(MANEUVER_CLEAR_M, c0) - 1e-6
            if any((c := zg.clearance(p, z, MANEUVER_CLEAR_M)) <= 0.0 or c < thr for p in poses):
                return False
        return True

    def _trail_note(self, here: Any) -> None:
        """记走过的路(沿原路倒退用)。"""
        tr = self._trail
        if tr:
            d = math.dist(tr[-1], (here.x, here.y))
            if d > TRAIL_JUMP_M:
                tr.clear()                                 # 定位跳了:原来记的对不上了
            elif d < TRAIL_STEP_M:
                return
        tr.append((here.x, here.y))
        while len(tr) > max(2, round(TRAIL_KEEP_M / TRAIL_STEP_M)):
            tr.popleft()

    def _trail_len(self) -> float:
        tr = list(self._trail)
        return sum(math.dist(a, b) for a, b in zip(tr, tr[1:], strict=False))

    def _start_retreat(self, here: Any, why: str, *, level: int,
                       fail: tuple[str, str] | None = None, metres: float = RETREAT_M,
                       after: str | None = None, room: bool = False) -> None:
        """恢复链:沿原路倒退 ``metres``(卡住不动时 :data:`RETREAT_M`,用户 11-10),退完再交给 Nav2;
        ``after == "recheck"``:退完从那儿重新查路线(用户 11-15);``room``:退到原地转得开就停
        (倒着退出窄巷,用户 11-16)。"""
        if after is None:
            self._rec_tried.add("retreat")
        self._cancel_nav2()
        pts, acc = [(here.x, here.y)], 0.0
        for p in reversed(self._trail):
            acc += math.dist(pts[-1], p)
            pts.append(p)
            if acc >= metres:
                break
        self._back = {"path": pts[1:], "t0": self._secs(), "level": level, "why": why,
                      "fail": fail, "blocked": None, "stuck": (here.x, here.y), "after": after,
                      "room": room,
                      "max_s": max(RETREAT_MAX_S, acc / RETREAT_MPS * 1.5 + RETREAT_WAIT_S)}
        log.warning("%s:恢复链 %d 级 —— 沿原路倒退 %.1f m 回到 (%.2f, %.2f),再交给 Nav2", why,
                    level, acc, pts[-1][0], pts[-1][1])
        self._step_event(level, "retreat", None, here, why)

    async def _back_finish(self, here: Any, ok: bool, dt_s: float) -> None:
        b, now = self._back, self._secs()
        self._back = None
        await self._send(0.0, 0.0, dt_s)
        took = now - b["t0"]
        self._step_event(b["level"], "retreat", ok, here, b["why"], took)
        self._rec_at = now
        if b.get("room") and not ok and b.get("orig") is not None and self._target is not None \
                and math.dist(b["stuck"], (here.x, here.y)) < RETREAT_MIN_M:
            # 倒退一开始就被挡、没挪开:不退了,照原来那样交给 Nav2(仿真 11-16)
            log.info("倒着退不动(%.0f 秒):照原来那样交给 Nav2", took)
            self._goal_msg = dict(b["orig"])
            self._prog_reset()
            self._resend_goal()
            return
        if b.get("after") == "recheck" and self._target is not None:
            # 用户 11-15:退出来了(没退完也一样,能退多少退多少)—— 从这儿重新查路线
            log.info("沿来路退了 %.0f 秒(%s):从 (%.2f, %.2f) 重新查路线", took,
                     "退完" if ok else "没退完", here.x, here.y)
            self._trail.clear()
            self._prog_reset()
            await self._recheck_route(here, self._target, "沿来路退出来了")
            return
        if ok:
            sx, sy = b["stuck"]
            tgt = self._target
            far = math.dist((sx, sy), (here.x, here.y)) >= AVOID_R + 0.6
            off_goal = tgt is None or math.dist((sx, sy), (tgt.position.x, tgt.position.y)) \
                >= AVOID_R + 0.6
            if far and off_goal:
                self._avoid.append((sx, sy))
                self._send_map()                           # 先送图(带临时绕开的那一处)再发目标
            log.info("沿原路退完了(%.0f 秒):交回 Nav2 重新规划%s", took,
                     f",绕开刚才卡住的 ({sx:.2f}, {sy:.2f})" if far and off_goal else "")
            self._trail.clear()                            # 退过的那段不再当「来路」
            self._prog_reset()
            self._resend_goal()
            return
        if b["fail"] is not None:
            why, code = b["fail"]
            log.warning("%s", why)
            await self._fail(why, code=code)
            return
        log.warning("沿原路退了 %.0f 秒没退完:交回 Nav2,再没进展就往下一级", took)
        self._resend_goal()

    async def _back_step(self, here: Any, dt_s: float) -> None:
        """沿原路倒退的一拍:倒着走,跟原路(前瞻 :data:`RETREAT_LOOK_M`)。"""
        b, now = self._back, self._secs()
        if b.get("room") and not await self._cramped(here):
            await self._back_finish(here, True, dt_s)     # 退到转得开的地方了
            return
        cmd = retreat_cmd(here.x, here.y, here.yaw, b["path"])
        if cmd is None:
            await self._back_finish(here, True, dt_s)
            return
        if now - b["t0"] > b.get("max_s", RETREAT_MAX_S):
            await self._back_finish(here, False, dt_s)
            return
        vx, wz = self._deband(*cmd)
        v = await self._rec_safe(here, vx, wz)
        if v is not None:
            if b["blocked"] is None:
                b["blocked"] = now
            self._guarded(v, here)
            await self._send(0.0, 0.0, dt_s)
            if now - b["blocked"] > (BACKOUT_WAIT_S if b.get("room") and math.dist(
                    b["stuck"], (here.x, here.y)) < RETREAT_MIN_M else RETREAT_WAIT_S):
                await self._back_finish(here, False, dt_s)
            return
        b["blocked"] = None
        await self._send(vx, wz, dt_s)

    async def retarget(self, pose: Pose) -> bool:
        """走着换目标(W74 跟人):这一段走的是 Nav2 → 换一个目标号交给它(Nav2 收新目标就放下旧的),
        不经路网(跟人走直的);走的是自己的规划 → 按自己的规划换。只原地转、没在走、新目标在禁行区里
        → 不换。"""
        if self._nav2_goal is None:
            if self._turn_only is not None:
                return False
            return await super().retarget(pose)
        if self._status not in (NavStatus.INITIALIZING, NavStatus.ACTIVE) or self.link is None:
            return False
        if self.nogo_at(pose.position.x, pose.position.y) is not None:
            return False
        self._target = pose
        self._goal_msg = {"type": "goal", "goal_id": self._goal_id, "x": pose.position.x,
                          "y": pose.position.y, "yaw": pose.yaw}
        # SF10 原型:换目标也要先查新路线 —— 停下、取消旧的,_drive 里重查(不直接交终点给 Nav2)
        self._cancel_nav2()
        self.link.cmd = None
        # D61:换目标 = 引擎发的新任务(W74 跟人,不经路网)—— 原任务的走廊不再适用;
        # 新目标没有走廊约束,照原来的路线检查(这是任务语义的明确规定,不是悄悄放宽)
        self._task = None
        self._recheck_due = "换目标"
        self._route_gen = getattr(self, "_route_gen", 0) + 1    # 旧路作废
        self._resends = 0
        self._prog_reset()
        self._near_best = None
        return True

    async def _recheck_route(self, here: Any, tgt: Pose, raw: str) -> None:
        """照路走的控制器都放弃了:从这儿重新要路线、重新查(外审 11-14);查的规矩跟出发前一样。
        查的这几秒里照样送时钟(真机 11-20)。"""
        async with self._feeding():
            await self._recheck_route_now(here, tgt, raw)

    async def _recheck_route_now(self, here: Any, tgt: Pose, raw: str) -> None:
        log.warning("照查过的路走:%s,从 (%.2f, %.2f) 重新查路线(第 %d 次)",
                    raw, here.x, here.y, self._rechecks)
        sess0 = getattr(self, "loc_session", None)
        mv0 = self._map_ver()
        task = getattr(self, "_task", None)
        cand = self._o2_take(here) if getattr(self, "_o2", None) is not None else None
        if cand is not None:
            # D62:跟路时已经查好的候选(Nav2 规划 + 走廊 + 几何都过了),不停车直接换
            got, wire = cand
            self._route_note_cand(wire)
            msg = {k: v for k, v in self._goal_msg.items() if k not in ("path", "controller")}
            msg["path"], msg["controller"] = wire, self._path_ctl()
            self._bind_route(wire, sess0, mv0, "D62 换候选")
            self._goal_msg = msg
            self._goal_from = (here.x, here.y)
            self._resend_goal()
            return
        await self._send(0.0, 0.0, 0.0)
        self._planning = True
        try:
            if task is not None:
                # D61:有任务走廊 → 只沿**剩下**的途经点重查(原型在这里丢了路网,改抄直线)
                rem = task.remaining_via(here.x, here.y)
                async with self._feeding():
                    got = await self._via_check(here, tgt, rem, "重查路线(沿路网)")
            else:
                got = await self._route_check(here, tgt, "重查路线")
        finally:
            self._planning = False
        got = self._same_session(got, sess0)
        msg = {k: v for k, v in self._goal_msg.items() if k not in ("path", "controller")}
        if got.status == "unchecked":
            # SF10(开发阶段 4):重查没查成也不把没查过的路交给 Nav2
            code = self._unverified(got, "重查路线")
            await self._fail(f"重查路线没查成({got.why}),停在这儿;可以等一会儿再派"[:200],
                             code=code)
            return
        elif not got.ok:
            if self.on_event is not None:
                self.on_event("route_rejected", {"code": got.code, "reason": got.why[:200],
                                                 "x": round(got.at[0], 2) if got.at else None,
                                                 "y": round(got.at[1], 2) if got.at else None})
            if "route_retreat" not in self._rec_tried and self._trail_len() >= RETREAT_MIN_M:
                # 用户 11-15:钻进窄处转不过来 —— 沿来路退出来,退完再查(:meth:`_back_finish`)
                self._rec_tried.add("route_retreat")
                self._start_retreat(here, f"重查路线也过不去({got.why[:60]})",
                                    level=self._rec_level + 1, metres=RETREAT_ROUTE_M,
                                    after="recheck")
                return
            alt = None
            if task is None:                    # 有任务走廊时不另找绕路(绕路不受走廊约束)
                self._planning = True
                try:
                    alt = await self._detour(here, tgt, got, "重查路线")
                finally:
                    self._planning = False
            if alt is None:
                self.fail_final = True
                await self._fail(got.why[:200], code=got.code)
                return
            got = alt
        stale = self._same_route(got, sess0, mv0)
        if stale is not got:
            code = self._unverified(stale, "重查路线")
            await self._fail(f"{stale.why},查过的路作废,停在这儿;可以再派"[:200], code=code)
            return
        # SF10 原型:一律照查过的这一条走
        wire = self._wire_checked(got)
        if wire is None:
            self.fail_final = True
            await self._fail(_TOO_LONG if (got.path or got.checked) else
                             "重查的路没有可执行的位姿,停在这儿", code="goal_unreachable")
            return
        why = self._task_why(wire)
        if why:
            self.fail_final = True
            await self._fail(f"{why},停在这儿"[:200], code="goal_unreachable")
            return
        msg["path"] = wire
        msg["controller"] = self._path_ctl()
        self._here_seen = here
        self._bind_route(wire, sess0, mv0, "重查路线")
        self._goal_msg = msg
        self._goal_from = (here.x, here.y)
        pre = self._pre_rotate_due(wire, here)
        if pre is not None:
            self._cancel_nav2()
            self.link.cmd = None
            self._prerot = self._prerot_h0 = pre
            return
        self._resend_goal()

    def _resend_goal(self) -> None:
        """把这次 goto 的目标重新交给 Nav2(新目标号)。"""
        msg = getattr(self, "_goal_msg", None)
        if msg is None or self.link is None:
            return
        why = self._route_gate(msg)
        if why:
            # SF10 原型:不发。先取消旧的、旧速度作废,停下从这儿重查(_drive 里接着做)
            self._cancel_nav2()
            self.link.cmd = None
            self._route_note("blocked", why)
            self._recheck_due = why
            return
        self._o2_replacing = True              # 换一条查过的路 = 授权替换,不是取消
        try:
            self._cancel_nav2()
        finally:
            self._o2_replacing = False
        self._goal_id += 1
        self._nav2_goal = self._goal_id
        ident = getattr(self, "_route_ident", None)
        if ident is not None:
            self._route_ident = replace(ident, goal_id=self._goal_id)
            self._route_echo_ok = None
        self.link.goal_states.clear()
        self.link.cmd = None
        self.link.send({**msg, "goal_id": self._goal_id})
        self._o2_grant()

    async def _route_watch(self, here: Any, dt_s: float) -> bool:
        """SF10 原型,每拍:① 转接节点回报的本目标路线必须是交出去的那条(BT / 控制器私自换路 →
        越权,停车、判失败);② 机器人离查过的路超过 :data:`route_ident.DEVIATE_M` → 停下从这儿重查。
        处理了(这一拍不再往下走)回 True。"""
        wire = getattr(self, "_route_wire", None)
        link = self.link
        if wire is None or link is None:
            return False
        p = getattr(link, "plan", None)
        # 每条新回报都核(按报文本身认新旧:替身、老转接节点不一定有 plan_rx)
        if p is not None and p[0] == self._nav2_goal and p is not getattr(self, "_route_echo_seen",
                                                                          None):
            self._route_echo_seen = p
            why = route_ident.echo_why(wire, p[1])
            if why:
                self._cancel_nav2()
                link.cmd = None
                self._route_note("unauthorized", why)
                await self._send(0.0, 0.0, dt_s)
                self.fail_final = True
                await self._fail(f"Nav2 在执行的不是查过的那条路({why[:80]}),停车",
                                 code="nav_unavailable")
                return True
            self._route_echo_ok = True
        task = getattr(self, "_task", None)
        if task is not None:
            task.update(here.x, here.y)                    # D61:沿任务走廊的进度(只往前)
        d = route_ident.off_path(wire, here.x, here.y)
        if d > route_ident.DEVIATE_M:
            self._cancel_nav2()
            link.cmd = None
            await self._send(0.0, 0.0, dt_s)
            self._route_note("blocked", f"离查过的路 {d:.2f} m(> {route_ident.DEVIATE_M:g} m)")
            self._recheck_due = f"走偏了 {d:.2f} m"
            return True
        return False

    async def _near_stalled(self, here: Any, tgt: Any, dt_s: float) -> bool:
        """离终点 :data:`NEAR_GOAL_M` 以内、:data:`NEAR_STALL_S` 秒没再靠近(W70):停在这儿算到。"""
        d = math.dist((here.x, here.y), (tgt.position.x, tgt.position.y))
        if d > NEAR_GOAL_M:
            self._near_best = None
            return False
        now = self._secs()
        if self._near_best is None or d < self._near_best - NEAR_PROGRESS_M:
            self._near_best, self._near_since = d, now
            return False
        if now - self._near_since < NEAR_STALL_S:
            return False
        err = math.remainder(tgt.yaw - here.yaw, 2 * math.pi)
        log.warning("离终点 %.2f m,%.0f 秒没再靠近(终点多半贴着障碍,Nav2 进不了到点范围):"
                    "就停在这儿算到%s", d, now - self._near_since,
                    f",原地转 {math.degrees(err):.0f}°" if abs(err) > TURN_TAKEOVER_RAD else "")
        self._cancel_nav2()
        self._near_best = None
        if abs(err) > TURN_TAKEOVER_RAD:
            self._turn_only, self._turn_err = tgt.yaw, None
            await self._turn_step(here, dt_s)
        else:
            await self._send(0.0, 0.0, dt_s)
            await self._enter_terminal(NavStatus.SUCCEED)
        return True

    def _prog_reset(self) -> None:
        if self._prog_told and self.on_event is not None:
            self.on_event("nav_unblocked", {"waited_s": 0.0, "detour": False})
        self._prog, self._prog_told = None, False

    def _watch_progress(self, here: Any, tgt: Any) -> None:
        """W72:离终点还远、:data:`NAV2_NO_PROGRESS_S` 秒没进展(没靠近、也没挪窝)报一次被挡;有进展了
        报恢复。终点半米以内归 :meth:`_near_stalled` 管。"""
        d = math.dist((here.x, here.y), (tgt.position.x, tgt.position.y))
        now = self._secs()
        if d <= NEAR_GOAL_M:
            self._prog_reset()
            return
        p = self._prog
        if p is None or d < p[0] - NAV2_PROGRESS_M or math.dist((here.x, here.y), (p[1], p[2])) \
                >= NAV2_MOVED_M:
            if self._prog_told and self.on_event is not None:
                self.on_event("nav_unblocked", {"waited_s": round(now - p[3], 1) if p else 0.0,
                                                "detour": True})
            if p is not None and self._rec_level:
                log.info("恢复链:有进展了,从头算(之前到了第 %d 级)", self._rec_level)
            self._rec_level = 0
            self._prog, self._prog_told = (d, here.x, here.y, now), False
            return
        if not self._prog_told and now - p[3] >= NAV2_NO_PROGRESS_S and self.on_event is not None:
            self._prog_told = True
            waited = now - p[3]
            log.warning("离终点 %.1f m,%.0f 秒没向目标靠近、也没挪窝(原地打转或来回):报被挡",
                        d, waited)
            why = f"{waited:.0f} 秒没向目标靠近(原地打转或来回绕)"
            self.on_event("nav_blocked", {"reason": why,
                                          "x": round(here.x, 2), "y": round(here.y, 2),
                                          "waited_s": round(waited, 1)})

    def _watch_stall(self, now: float) -> None:
        """Nav2 一直不给速度、也不回结果(W70):过 :data:`NAV2_STALL_S` 取消、重发同一个目标。"""
        if getattr(self, "_quiet_since", None) is None:
            self._quiet_since = now
            return
        msg = getattr(self, "_goal_msg", None)
        if msg is None or now - self._quiet_since < NAV2_STALL_S \
                or self._resends >= NAV2_RESENDS or self.link is None:
            return
        self._resend_goal()
        self._resends += 1
        self._quiet_since = now
        log.warning("Nav2 %.0f 秒没给速度也没回结果:当它卡住了,取消、重发同一个目标"
                    "(第 %d 次,目标 %d)", NAV2_STALL_S, self._resends, self._goal_id)

    async def _nav2_failed(self, m: dict, here: Any) -> None:
        """Nav2 回了失败(W70):目标点被实时障碍占了 —— 再试也一样,说清楚、不重试;规划不出路线而
        狗没挪窝的说清楚原因,照旧让引擎再试一次(11-03 15:00 现场:第一次空等 2 分钟,再发一次
        35 s 就到了)。"""
        raw = f"Nav2 {m['state']}:{m.get('reason', '') or '没说原因'}"
        tgt = self._target
        msg0 = getattr(self, "_goal_msg", None)
        if msg0 is not None and msg0.get("path"):
            if msg0.get("controller") != "RPP" and not _has_reverse(msg0["path"]):
                # 外审 11-17 I3:RPP 不许倒车、会原地转过来正着走 —— 带倒车段的路不换它,直接重查
                # 跟行为树里 MPPI 走不动换 RPP 一样(导航 V1 第 4 步),跟的还是这条查过的路
                log.warning("照查过的路走:MPPI 放弃了(%s),换 RPP 跟同一条", raw)
                self._goal_msg = {**msg0, "controller": "RPP"}
                self._resend_goal()
                return
            if getattr(self, "_rechecks", 0) < ROUTE_RECHECKS and tgt is not None:
                self._rechecks = getattr(self, "_rechecks", 0) + 1
                await self._recheck_route(here, tgt, f"MPPI、RPP 都放弃了({raw})")
                return
        if self._avoid and getattr(self, "_goal_msg", None) is not None:
            log.warning("绕开刚才卡住的地方就规划不出(%s):只有那一条路,撤掉临时标记、还走那条", raw)
            self._avoid = []
            self._send_map()
            self._resend_goal()
            return
        # W71(11-03 17:28 商场:机身歪着,身边一圈被判成挡,Nav2「Starting point in lethal space」,
        # 原来报「目标点被占」):机器人自己被围住先说被困 —— 不是终局,挪开一点再试能好
        lethal = "lethal" in str(m.get("reason", "")).lower()
        cause = self._start_cause(here) if lethal else ""
        if cause == "map":
            g = self.guard
            self._clear_at = (list(getattr(self, "_clear_at", [])) + [[
                round(here.x, 3), round(here.y, 3), round(here.yaw, 4),
                getattr(g, "body_len", BODY_LEN) / 2, getattr(g, "body_wid", BODY_WID) / 2]])[-8:]
            self._send_map()
        trapped = lethal or self._trapped(here)
        occupied = not trapped and tgt is not None and self._target_occupied(here, tgt)
        start = getattr(self, "_goal_from", None)
        stuck = start is not None and math.dist(start, (here.x, here.y)) < NO_PROGRESS_M
        if cause == "map":
            why = (f"机器人站的地方在地图上是障碍(多半是扫图时的人、摊位留下的残影,在 "
                   f"({here.x:.2f}, {here.y:.2f})):机身底下这块已经临时当空地,再试一次;"
                   "回头在网页上清理地图这一处")
        elif cause == "nogo":
            why = "机器人在禁行区里(导航把禁行区当墙,规划不出路):先遥控挪出禁行区再派"
        elif lethal:
            why = ("机器人脚下被判成障碍(贴着东西、台阶边,或者机身歪着),规划不出路;"
                   "把它挪开一点或遥控出来再派")
        elif trapped:
            why = ("机器人被困:前后都被判成障碍(台阶、地面高差,或者贴着东西),规划不出路;"
                   "把它挪开一点或遥控出来再派")
        elif occupied:
            why = "目标点被占(那里有东西,机器人站不下),去不了:把东西挪开后再派一次"
        elif stuck:
            why = ("规划不出到目标的路线,机器人没动(路被堵死,或者目标附近有东西;"
                   "再试一次还不行就清开后再派)")
        else:
            log.warning("Nav2 回了失败,这一趟判失败:%s", raw)   # 11-04:以前这一支不留日志
            await self._fail(raw[:200], code="nav2_plan_failed")
            return
        if (stuck or trapped) and not occupied and not cause \
                and getattr(self, "_goal_msg", None) is not None:
            # 恢复链(导航 V1 第 3 节):规划不出、原地没动 —— 多半是转不开身:先自己挪着转,不行退原路
            code0 = "robot_trapped" if trapped else "goal_unreachable"
            fail = (f"{why};自己挪、退原路都没出来({raw})"[:200], code0)
            short = "Nav2 规划不出路线、机器人没挪窝"
            facing = abs(math.remainder(self._man_heading(here) - here.yaw, 2 * math.pi)) \
                <= MANEUVER_DONE_RAD                       # 本来就朝着要去的方向:转身帮不上
            if "maneuver" not in self._rec_tried and self._map_dir is not None and not facing:
                self._rec_level = max(self._rec_level, 2)
                self._start_maneuver(here, short, level=self._rec_level, fail=fail)
                return
            if "retreat" not in self._rec_tried and self._trail_len() >= RETREAT_MIN_M:
                self._rec_level += 1
                self._start_retreat(here, short, level=self._rec_level, fail=fail)
                return
        log.warning("%s(%s)", why, raw)
        self.fail_final = occupied                        # 先标上:引擎收到 Failed 时就读它
        code = ("robot_trapped" if trapped or cause else "goal_occupied" if occupied
                else "goal_unreachable")
        await self._fail(f"{why}({raw})"[:200], code=code)

    def _trapped(self, here: Any) -> bool:
        """机身外面 0.15–0.35 m 那一圈,前、后都有挡(障碍记忆,看得见才算):前进后退都不行。
        机身两侧贴身那一条雷达本来看不见,不看;机器人也不横着走。"""
        view = self.obstacles
        if view is None or not getattr(view, "frames", None):
            return False
        g = self.guard
        hl = getattr(g, "body_len", BODY_LEN) / 2
        hw = getattr(g, "body_wid", BODY_WID) / 2
        ends: list[list[tuple[float, float]]] = [[], []]
        for d in (0.15, 0.25, 0.35):
            for k in range(-4, 5):
                ends[0].append((hl + d, k / 4 * hw))
                ends[1].append((-hl - d, k / 4 * hw))
        for pts in ends:
            try:
                hits, _ = view.lookup(pts, self._odom_pose)
            except Exception:                             # noqa: BLE001 - 判不了就当没困
                return False
            if len(hits) < 2:
                return False
        return True

    def _target_occupied(self, here: Any, tgt: Any) -> bool:
        """目标位姿上的机身矩形里,障碍记忆说有挡的格子(看得见才算;看不见的不算占)。"""
        view = self.obstacles
        if view is None or not getattr(view, "frames", None):
            return False
        g = self.guard
        hl = getattr(g, "body_len", BODY_LEN) / 2
        hw = getattr(g, "body_wid", BODY_WID) / 2
        c, s = math.cos(tgt.yaw), math.sin(tgt.yaw)
        ch, sh = math.cos(here.yaw), math.sin(here.yaw)
        pts = []
        for i in range(-int(hl / 0.1), int(hl / 0.1) + 1):
            for j in range(-int(hw / 0.1), int(hw / 0.1) + 1):
                wx = tgt.position.x + c * i * 0.1 - s * j * 0.1
                wy = tgt.position.y + s * i * 0.1 + c * j * 0.1
                dx, dy = wx - here.x, wy - here.y            # 地图 → 此刻机身系
                pts.append((ch * dx + sh * dy, -sh * dx + ch * dy))
        try:
            hits, _ = view.lookup(pts, self._odom_pose)
        except Exception:                                 # noqa: BLE001 - 判不了就当没占
            return False
        return len(hits) >= 2

    def _look_end(self, moved: float, now: float) -> None:
        """往外挪的那段结束了:没挪出 :data:`LOOK_MIN_M` 的不算一次,隔 :data:`LOOK_RETRY_S` 再试。"""
        self._look = None
        if moved < LOOK_MIN_M:
            self._look_tries = max(0, self._look_tries - 1)
            self._look_hold = now + LOOK_RETRY_S

    async def _look_go(self, v: Any, here: Any, dt_s: float, *, ret: bool = False) -> bool:
        """转身被两侧盲带看不见拦住(``v``;``None`` = 只把进行中的接着做):先直着往看得清、没挡的
        一侧挪 :data:`LOOK_M`,盲带看过一遍再转(外审 11-14、用户定)。``ret``:挪完再原路倒回出发点
        (只差朝向的原地转要站在目标上)。这一拍发了挪的速度回 True;挪不了、挪完了回 False,调用方
        照常停、报被挡。"""
        now = self._secs()
        lk = self._look
        if lk is None:
            if v is None or self._look_tries >= LOOK_TRIES or now < self._look_hold:
                return False
            # 先挑地图上整段 LOOK_M 都放得下的一侧(死胡同里别先往尽头挪),都放不下再挑能动的
            try:
                walls = await self._route_walls()
                room = {d: await asyncio.to_thread(self._sweep_ok, here, d * LOOK_M / REC_SWEEP_S,
                                                   0.0, walls) for d in (1, -1)}
            except Exception:
                log.exception("先挪看清:查地图上放不放得下出错,按两边都放不下挑")
                room = {1: False, -1: False}
            for d in sorted((1, -1), key=lambda d: not room[d]):
                vx, _ = self._deband(d * LOOK_MPS, 0.0)
                if await self._rec_safe(here, vx, 0.0) is None:
                    lk = self._look = {"dir": d, "from": (here.x, here.y), "t": now,
                                       "ret": ret, "phase": "out"}
                    self._look_tries += 1
                    self._look_at = (here.x, here.y)
                    log.info("转身被两侧盲带挡住(%s):先%s直走 %.1f m 看清再转%s", v.reason,
                             "往前" if d > 0 else "往后", LOOK_M, "、再倒回来" if ret else "")
                    break
            else:
                return False
        moved = math.dist(lk["from"], (here.x, here.y))
        if lk["phase"] == "out":
            done = moved >= LOOK_M or now - lk["t"] > LOOK_S
            if done and lk["ret"]:
                lk = self._look = {**lk, "phase": "back", "t": now}
            elif done:
                self._look_end(moved, now)
                return False
        d = lk["dir"] if lk["phase"] == "out" else -lk["dir"]
        if lk["phase"] == "back" and (moved <= LOOK_BACK_TOL_M or now - lk["t"] > LOOK_S):
            self._look = None
            return False
        vx, _ = self._deband(d * LOOK_MPS, 0.0)
        if await self._rec_safe(here, vx, 0.0) is not None:
            if lk["phase"] == "out":
                self._look_end(moved, now)
            else:
                self._look = None
            return False
        self._trail_note(here)                             # 挪过的也是走过的路(沿原路倒退要用)
        await self._send(vx, 0.0, dt_s)
        return True

    async def _turn_step(self, here: Any, dt_s: float) -> None:
        """只差朝向:原地转到 :attr:`_turn_only`(工单 11-02-11)。地图上的墙、守卫照样管;被挡
        :data:`TURN_BLOCKED_S` 秒就停在这儿算到(W70)。"""
        assert self._turn_only is not None
        if self._look is not None and await self._look_go(None, here, dt_s):
            return                                         # 挪出去看清、倒回来,做完再转
        err = math.remainder(self._turn_only - here.yaw, 2 * math.pi)
        over = self._turn_err is not None and err * self._turn_err < 0
        self._turn_err = err
        if abs(err) <= TURN_DONE_RAD or (over and abs(err) <= TURN_OVERSHOOT_RAD):
            self._turn_err = None
            await self._send(0.0, 0.0, dt_s)
            await self._enter_terminal(NavStatus.SUCCEED)
            return
        top = max(MIN_TURN_RPS, min(self._wmax, TURN_ONLY_MAX_RPS))
        wz = math.copysign(min(top, max(MIN_TURN_RPS, abs(err))), err)
        blocked = None
        if self._turn_hits_map(0.0, wz, here):
            from nexwar_agent.obstacles import Verdict
            blocked = Verdict(False, "原地转会扫到地图上的墙(窄处不转)")
        elif self.guard is not None and self.obstacles is not None:
            v = self._guard_check(0.0, wz)
            if v.stops:
                blocked = v
        if blocked is not None and blocked.band_only \
                and await self._look_go(blocked, here, dt_s, ret=True):
            return
        if blocked is None:
            self._turn_blocked_at = None
            await self._send(0.0, wz, dt_s)
            return
        self._guarded(blocked, here)
        await self._send(0.0, 0.0, dt_s)
        now = self._secs()
        if self._turn_blocked_at is None:
            self._turn_blocked_at = now
        elif now - self._turn_blocked_at >= TURN_BLOCKED_S:
            log.warning("到了目标、只差朝向 %.0f°,原地转被挡 %.0f 秒(%s):就停在这儿算到",
                        math.degrees(err), now - self._turn_blocked_at, blocked.reason)
            self._turn_blocked_at, self._turn_err = None, None
            await self._enter_terminal(NavStatus.SUCCEED)

    def _fit(self, vx: float, wz: float, cap: float) -> tuple[float, float]:
        """Nav2 的速度 → 这一拍真发的:限速、转速上限按同一比例压(工单 11-02-9,走的还是 Nav2 那条弯),
        再整形到死区(:meth:`_deband`,转向同比例抬)。外审 R5:抬到死区以后超了限速(限速比死区还低)
        —— 不往前走;原地转抬完超了转速上限 —— 不转;走着的抬完转速超了上限 —— 截到上限
        (最接近的弯)。"""
        k = 1.0
        if abs(vx) > cap:
            k = cap / abs(vx)
        if abs(wz) * k > self._wmax:
            k = self._wmax / abs(wz)
        vx, wz = vx * k, wz * k
        v1, w1 = self._deband(vx, wz, rev_max=MPPI_REVERSE_RATIO * self._nav2_speed)
        if abs(v1) > cap + 1e-9:
            v1, w1 = self._deband(0.0, wz)
        if abs(w1) > self._wmax + 1e-9:
            w1 = math.copysign(self._wmax, w1) if abs(v1) > 1e-6 else 0.0
        return v1, w1

    def _deband(self, vx: float, wz: float, *,
                rev_max: float = math.inf) -> tuple[float, float]:
        """运控有死区(低于它的前进速度 HAL 直接拒、转速发了也不转):Nav2 起步、收尾、贴着障碍时会发很
        小的速度。:data:`DEBAND_FLOOR` 以下当 0,以上抬到死区(工单 11-02-10)。走着的时候前进抬了
        k 倍,转向也抬 k 倍(外审 11-14:原来转向不动,弯变缓 —— 低速正发生在墙边、窄处、终点前);
        原地转的转向单独整形。

        复查 P3:``rev_max`` = MPPI 这会儿最多倒多快(限速 × :data:`MPPI_REVERSE_RATIO`)。
        它被限速压到死区以下时,门槛改成它的一半 —— Nav2 要的倒车照最小能走的倒车执行
        (抬上去以后超了上限的,外面照样停)。"""
        db = max(float(getattr(self._caps, "deadband_vx", 0.0) or 0.0), MIN_TRAVEL_MPS)
        if 0.0 < abs(vx) < db:
            thr = DEBAND_FLOOR if vx > 0 else min(DEBAND_FLOOR, rev_max / 2)
            if abs(vx) < thr:
                vx = 0.0
            else:
                wz *= db / abs(vx)
                vx = math.copysign(db, vx)
        dbw = max(float(getattr(self._caps, "deadband_wz", 0.0) or 0.0), MIN_TURN_RPS)
        if vx == 0.0 and 0.0 < abs(wz) < dbw:
            wz = 0.0 if abs(wz) < DEBAND_FLOOR else math.copysign(dbw, wz)
        return vx, wz

    def _vis_cap(self, here: Any, travel: int) -> float:
        """看得清就快(决策 76):此刻许跑多快。两样取小的,
        最高 :data:`V_FAST`、最低 :data:`VIS_SLOW_MPS`:

        1. 前方看得清多远:机身宽的走廊里、机头前 :data:`FRONT_BLIND_M` 之外,
           第一处挡或看不见的格子有多远;按「延迟 + 刹车距离 + :data:`CLEAR_MARGIN_M`」
           反推最快多快(刹车用守卫那份减速度)。
        2. 地图之外的东西有多近:前方 :data:`VIS_LOOK_M`、两边各外扩 :data:`VIS_SIDE_M` 里看到的挡,
           离地图上的墙 :data:`STATIC_NEAR_M` 以内的当墙不算;剩下的(人、箱子)最近那个按
           :data:`VIS_TIERS` 分档降。

        感知不新鲜、没配避障::data:`V_BASE`。"""
        view, g = self.obstacles, self.guard
        if view is None or g is None or not getattr(view, "frames", None):
            return V_BASE
        if not view.fresh():
            return V_BASE
        f = view.frames[0]
        n, res = f.size, f.res
        c = (np.arange(n) - n / 2 + 0.5) * res
        occ = f.occ.reshape(n, n).astype(bool)
        known = f.known.reshape(n, n).astype(bool)
        sgn = 1.0 if travel >= 0 else -1.0
        X = np.broadcast_to(c[:, None] * sgn, (n, n))            # 行进方向上的前后
        Y = np.broadcast_to(c[None, :], (n, n))
        margin = getattr(g, "margin", BASE_MARGIN)
        hl = getattr(g, "body_len", BODY_LEN) / 2 + margin
        hw = getattr(g, "body_wid", BODY_WID) / 2 + margin
        corr = (np.abs(Y) <= hw) & (X > hl)
        bad = corr & (occ | (~known & (X > hl + FRONT_BLIND_M)))
        clear = float(X[bad].min() - hl) if bad.any() else float(X[corr].max() - hl)
        a, t = float(getattr(g, "decel", 0.5)), float(getattr(g, "latency", 0.2))
        room = clear - CLEAR_MARGIN_M
        v_clear = a * (-t + math.sqrt(t * t + 2.0 * room / a)) if room > 0 else 0.0
        v_dyn = V_FAST
        zone = occ & (X > hl - 0.2) & (X <= hl + VIS_LOOK_M) & (np.abs(Y) <= hw + VIS_SIDE_M)
        if zone.any():
            xs, ys = X[zone] * sgn, Y[zone]                        # 拍下这一帧时的机身系
            dist = np.hypot(np.maximum(np.abs(X[zone]) - hl, 0.0),
                            np.maximum(np.abs(ys) - hw, 0.0))
            dyn = ~self._near_static(xs, ys, f.pose, here)
            if dyn.any():
                d = float(dist[dyn].min())
                v_dyn = next((v for near, v in VIS_TIERS if d < near), V_FAST)
        return max(min(V_FAST, v_clear, v_dyn), VIS_SLOW_MPS)

    def _occ_cap(self, here: Any, travel: int) -> float:
        """导航 V1 第 1 节遮挡限速:此刻许跑多快(米/秒;不限是 :data:`V_FAST`)。

        「可能冒出东西的格子」= 在雷达视野锥里(:data:`OCC_FOV_HALF_M`)却看不见的(被挡住的阴影;最近
        :data:`OCC_MEMORY_S` 秒里看见过的不算)、不在地图墙里、跟机身走廊之间横向没有挡(看得见的挡或
        地图墙都算挡)、在机头前(机身盲带之外)。离走廊边横向 :data:`OCC_E2_SIDE_M`(E1 用
        :data:`OCC_E1_SIDE_M`)以内的才管。感知不新鲜、没配避障:不限
        (``_vis_cap`` 那边已经按 V_BASE)。
        """
        algo = getattr(self, "occ_algo", None)
        if algo is None and getattr(self, "occ_need_fov", False) \
                and getattr(self, "fov_mask", None) is None:
            return V_FAST                                # 真机还没有视野表:先不限
        algo = OCC_ALGO if algo is None else algo
        view, g = self.obstacles, self.guard
        if not algo or view is None or g is None or not getattr(view, "frames", None):
            return V_FAST
        if not view.fresh():
            return V_FAST
        f = view.frames[0]
        n, res = f.size, f.res
        cc = (np.arange(n) - n / 2 + 0.5) * res
        occ = f.occ.reshape(n, n).astype(bool)
        known = f.known.reshape(n, n).astype(bool)
        XX, YY = np.meshgrid(cc, cc, indexing="ij")         # 行 = 朝前,列 = 朝左(拍下时机身系)
        wall = self._map_wall_grid(XX, YY, f.pose, here)
        shield = occ | wall
        margin = getattr(g, "margin", BASE_MARGIN)
        hl = getattr(g, "body_len", BODY_LEN) / 2 + margin
        hw = getattr(g, "body_wid", BODY_WID) / 2 + margin
        X = XX * (1.0 if travel >= 0 else -1.0)
        gap = np.abs(YY) - hw
        jl = int(np.searchsorted(cc, hw))                   # 左边第一列在走廊外
        jr = int(np.searchsorted(cc, -hw)) - 1              # 右边第一列在走廊外
        sh = np.zeros((n, n), dtype=bool)                   # 这一格到走廊边之间(含)有挡
        sh[:, jl:] = np.logical_or.accumulate(shield[:, jl:], axis=1)
        if jr >= 0:
            sh[:, :jr + 1] = np.logical_or.accumulate(shield[:, :jr + 1][:, ::-1], axis=1)[:, ::-1]
        fm = getattr(self, "fov_mask", None)
        if fm is not None and fm[0].shape == (n, n) and abs(fm[1] - res) < 1e-9:
            fov = fm[0]                          # 这台机器人实测的视野(机身系,前进后退不翻)
        else:
            fov = np.abs(YY) <= OCC_FOV_HALF_M + OCC_FOV_SLOPE * np.maximum(X - (hl - margin),
                                                                             0.0)
        em = (~known) & fov & (~sh) & (gap > 0) & (X > hl + OCC_SELF_BLIND_M)
        if em.any() and hasattr(view, "lookup"):
            # 刚刚看见过的不算(机身系 → 拍下这一帧时的里程位姿;lookup 按里程换到各帧)
            ii, jj = np.nonzero(em)
            pts = list(zip(XX[ii, jj].tolist(), YY[ii, jj].tolist(), strict=True))
            _, unknown = view.lookup(pts, f.pose, max_age=OCC_MEMORY_S)
            em = np.zeros_like(em)
            if unknown:
                u = np.asarray(unknown)
                em[ii[u], jj[u]] = True
        if not em.any():
            return V_FAST
        x, gp = np.maximum(X[em] - hl, 0.0), gap[em]
        if algo == "E1":
            sel = gp <= OCC_E1_SIDE_M
            if not sel.any():
                return V_FAST
            d = float(np.hypot(x[sel], gp[sel]).min())
            return next((v for near, v in OCC_E1_TIERS if d < near), V_FAST)
        sel = gp <= OCC_E2_SIDE_M
        if not sel.any():
            return V_FAST
        room = float(x[sel].min()) - OCC_E2_MARGIN_M
        a, t = float(getattr(g, "decel", 0.5)), OCC_REACT_S
        v = a * (-t + math.sqrt(t * t + 2.0 * room / a)) if room > 0 else 0.0
        return min(V_FAST, max(v, SOFT_CREEP_MPS))

    def _map_wall_grid(self, XX: Any, YY: Any, frame_pose: tuple[float, float, float],
                       here: Any) -> Any:
        """拍下时机身系的格子 → 落在地图墙上的(布尔,同形状);出了地图当墙,没图全 False。"""
        if self._base is None:
            return np.zeros(XX.shape, dtype=bool)
        blocked, res, (ox, oy) = self._base
        fx, fy, fyaw = frame_pose
        c, s = math.cos(fyaw), math.sin(fyaw)
        odx, ody = fx + c * XX - s * YY, fy + s * XX + c * YY      # 里程系
        mo = _compose_map_odom(here, self._odom_pose)
        c2, s2 = math.cos(mo[2]), math.sin(mo[2])
        mx, my = mo[0] + c2 * odx - s2 * ody, mo[1] + s2 * odx + c2 * ody
        h, w = blocked.shape
        r = np.floor((my - oy) / res).astype(int)
        k = np.floor((mx - ox) / res).astype(int)
        inb = (r >= 0) & (r < h) & (k >= 0) & (k < w)
        out = np.ones(XX.shape, dtype=bool)
        out[inb] = blocked[r[inb], k[inb]]
        return out

    def _near_static(self, xs: Any, ys: Any, frame_pose: tuple[float, float, float],
                     here: Any) -> Any:
        """拍下时机身系的点 → 离地图上的墙 :data:`STATIC_NEAR_M` 以内的(布尔数组)。
        没图都算 False。"""
        if self._base is None:
            return np.zeros(len(xs), dtype=bool)
        blocked, res, (ox, oy) = self._base
        fx, fy, fyaw = frame_pose
        c, s = math.cos(fyaw), math.sin(fyaw)
        odx, ody = fx + c * xs - s * ys, fy + s * xs + c * ys      # 里程系
        mo = _compose_map_odom(here, self._odom_pose)
        c2, s2 = math.cos(mo[2]), math.sin(mo[2])
        mx, my = mo[0] + c2 * odx - s2 * ody, mo[1] + s2 * odx + c2 * ody
        h, w = blocked.shape
        r0 = np.floor((my - oy) / res).astype(int)
        k0 = np.floor((mx - ox) / res).astype(int)
        span = int(math.ceil(STATIC_NEAR_M / res))
        near = np.zeros(len(xs), dtype=bool)
        for dr in range(-span, span + 1):
            for dk in range(-span, span + 1):
                r, k = r0 + dr, k0 + dk
                inb = (r >= 0) & (r < h) & (k >= 0) & (k < w)
                hit = np.zeros(len(xs), dtype=bool)
                hit[inb] = blocked[r[inb], k[inb]]
                near |= hit
        return near

    def _turn_hits_map(self, vx: float, wz: float, here: Any) -> bool:
        """原地转扫过的那片(守卫算的扇形,机身外)压上地图里的墙没有。不靠雷达(墙进了两侧盲区、记忆
        过期都还在),不靠 Nav2 的配置:2026-10-29 仿真里 Nav2 的脱困原地转(Spin)在 0.85 m 门里扫到
        门框。直走不查:窄处两侧本来就贴得近,定位差几厘米就会误拦。"""
        if self._base is None or self.guard is None or abs(vx) > TURN_VX or abs(wz) < 1e-6:
            return False
        blocked, res, (ox, oy) = self._base
        h, w = blocked.shape
        c, s = math.cos(here.yaw), math.sin(here.yaw)
        for px, py in self.guard.swept(0.0, wz, 0.0, (self._last_wz, self._w_meas)):
            x, y = here.x + c * px - s * py, here.y + s * px + c * py
            r, k = int((y - oy) // res), int((x - ox) // res)
            if 0 <= r < h and 0 <= k < w and blocked[r, k]:
                return True
        return False

    def _guarded(self, v: Any, here: Any) -> None:
        """守卫拦住了 Nav2 的速度(雷达真看到挡,或者障碍数据不新鲜):拦久了报一次被挡。"""
        now = self._secs()
        if self._guard_since is None:
            self._guard_since = now
            log.info("守卫拦住 Nav2 的速度:%s", v.reason)
        if not self._guard_told and now - self._guard_since >= GUARD_REPORT_S \
                and self.on_event is not None:
            self._guard_told = True
            self.on_event("nav_blocked", {"reason": v.reason[:200], "x": round(here.x, 2),
                                          "y": round(here.y, 2),
                                          "waited_s": round(now - self._guard_since, 1)})


def _wire_path(path: Any) -> list[list[float]] | None:
    """查过的路 → ``goal.path``(协议 7):取三位小数。太长(> :data:`MAX_GOAL_PATH`)只去掉直着走、
    朝向不变、正好在线上的中间点(转接节点按 5 cm 插回去,几何一样);倒车段、原地转、拐点一个不删。
    压完还超:回 None,不交(外审 11-17 I4:原来等间隔抽点会删掉倒车段和转向点)。"""
    pts = [[round(float(x), 3), round(float(y), 3), round(float(yaw), 4)] for x, y, yaw in path]
    if len(pts) <= MAX_GOAL_PATH:
        return pts
    keep = [pts[0]]
    for i in range(1, len(pts) - 1):
        if not _straight_middle(keep[-1], pts[i], pts[i + 1]):
            keep.append(pts[i])
    keep.append(pts[-1])
    return keep if len(keep) <= MAX_GOAL_PATH else None


def _straight_middle(a: list[float], b: list[float], c: list[float]) -> bool:
    """``b`` 夹在 ``a``、``c`` 中间:三个朝向一样、同一个方向挪(都前进或都倒车)、在一条线上。"""
    if not (a[2] == b[2] == c[2]):
        return False
    ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
    lu, lv = math.hypot(ux, uy), math.hypot(vx, vy)
    if lu < 1e-6 or lv < 1e-6:
        return False
    return (ux * vx + uy * vy) / (lu * lv) > 0.9999 and abs(ux * vy - uy * vx) / lu <= 0.002


def _has_reverse(path: Any) -> bool:
    """路里有车头朝前、往后挪的段(倒车)。"""
    for a, b in zip(path, path[1:], strict=False):
        dx, dy = b[0] - a[0], b[1] - a[1]
        if math.hypot(dx, dy) > 1e-3 and dx * math.cos(a[2]) + dy * math.sin(a[2]) < 0:
            return True
    return False
