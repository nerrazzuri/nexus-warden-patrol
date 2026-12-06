"""D62(开发第 6 阶段):SF10 方案 2 原型 —— 代理这一侧把 D55 公共授权接到真实 Nav2 转接上。

链路::

    任务约束 → Nav2 候选路径(含跟路中途的重规划)→ 任务语义(D61 走廊)→ 路线几何(route_check)
    → D55 授权(目标 / 任务 / 路线身份 / 会话 / 地图摘要 / 执行端进程 / 有效期 / TF)
    → 控制器执行 → 每拍授权 + 车体扫掠 / 制动检查(:mod:`nexwar_agent.sweep`)→ 本体

这里管三件事:

1. **握手**:转接节点每拍回执 ``exec_ack``(它冻结读进来的地图的摘要、它从 TF 树查到的 map→base_link
   和时间、代理给的会话、进程身份)。代理核:会话 = 此刻的;地图摘要 = 代理自己算的;**TF 位姿 = 代理在
   那个时刻发出去的位姿**(核的是 Nav2 真在用的坐标,不是回显会话号);TF 不旧。都对才 ``on_ack``。
2. **授权**:每条要执行的路绑一个 :class:`motion_auth.Grant`;每拍续期(握手新鲜才续)。
3. **每拍**:Nav2 的速度要过 :meth:`MotionAuthority.check_velocity`(代次 = 本目标的才算,别的目标
   / 迟到的一律 -1 → 拒);代理自己发的每一拍(跟路、原地转、退路、脱困)都过扫掠验证器。
   扫掠拦占用(地图墙 ∪ 实时看见的障碍)、地图外,和行进方向前方的未知(``unknown="front"``,默认);
   ``unknown="guard"`` = 未知全归原守卫的盲带规则,只作台架对照(写明的放宽)。

默认拒绝:没握手、握手过期、没授权、验证器没有栅格 → 停。参数全部 PROVISIONAL。
"""

from __future__ import annotations

import logging
import math
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from nexwar_agent import motion_auth as MA
from nexwar_agent import sweep as SW

log = logging.getLogger(__name__)

#: PROVISIONAL(台架):回执里 TF 位姿跟代理那一刻发出的位姿最多差多少才算同一份
TF_MATCH_M = 0.05
TF_MATCH_RAD = math.radians(2.0)
#: PROVISIONAL(台架一拍 0.1 s,TF 回执晚一到两拍):TF 最老多少秒
TF_MAX_AGE_S = 0.35
#: PROVISIONAL:授权有效期(每拍续)
GRANT_TTL_S = 0.4


class Option2:
    """挂在 :class:`~nexwar_agent.bridges.nav2_nav.Nav2NavBackend` 上的授权 / 握手 / 扫掠。"""

    def __init__(self, clock: Callable[[], float], classify: Callable[[], Any], *,
                 unknown: str = "front") -> None:
        self.clock = clock
        self.auth = MA.MotionAuthority(clock=clock, ttl_s=GRANT_TTL_S, tf_max_age_s=TF_MAX_AGE_S,
                                       sweep=SW.GridSweepValidator(classify, unknown=unknown))
        self.sweep: SW.GridSweepValidator = self.auth.sweep      # type: ignore[assignment]
        #: 代理发给转接节点的位姿(地图系 base_link):(t_ms, x, y, yaw)
        self.hist: deque[tuple[int, float, float, float]] = deque(maxlen=64)
        self.map_dir: str | None = None
        self.map_digest: str | None = None
        self.session: int | None = None
        self.last_ack_why = ""
        self.counts: dict[str, int] = {}
        self.ack_tf_stamp: float | None = None

    def _n(self, k: str) -> None:
        self.counts[k] = self.counts.get(k, 0) + 1

    # ---- 输入

    def on_map(self, map_dir: Path | None) -> None:
        d = str(map_dir) if map_dir is not None else None
        if d == self.map_dir:
            return
        self.map_dir = d
        try:
            self.map_digest = MA.map_identity(d).digest if d else None
        except (OSError, ValueError) as exc:
            log.warning("地图身份算不出(%s):不授权", exc)
            self.map_digest = None
        self.auth.set_localization(self.session, self.map_digest)

    def on_tick(self, t_ms: int, pose: Any, session: int | None) -> None:
        if pose is not None:
            self.hist.append((int(t_ms), float(pose.x), float(pose.y), float(pose.yaw)))
        if session != self.session:
            self.session = session
        self.auth.set_localization(self.session, self.map_digest)

    def on_ack(self, m: dict[str, Any], now_ms: int) -> str:
        """核一条回执;对 → ``""``(握手更新),不对 → 原因(握手不更新;旧的过期了自然不授权)。"""
        why = self._ack_why(m)
        self.last_ack_why = why
        if why:
            self._n("ack_bad")
            return why
        stamp = self.clock() - max(0, now_ms - int(m["tf_ms"])) / 1000.0
        v = self.auth.on_ack(MA.ExecutorAck(int(m["session"]), str(m["map_digest"]), stamp,
                                            str(m["epoch"])))
        if not v.ok:
            self._n("ack_refused")
            self.last_ack_why = v.why
            return v.why
        self.ack_tf_stamp = stamp
        return ""

    def _ack_why(self, m: dict[str, Any]) -> str:
        if m.get("session") is None or m.get("session") != self.session:
            return f"执行端的会话 {m.get('session')} ≠ 代理的 {self.session}"
        if not self.map_digest or m.get("map_digest") != self.map_digest:
            return "执行端的地图摘要跟代理的不一样(或没有)"
        tf = m.get("tf")
        if tf is None:
            return "执行端查不到 TF(map→base_link)"
        sent = next((h for h in reversed(self.hist) if h[0] == int(m["tf_ms"])), None)
        if sent is None:
            return f"执行端用的 TF 时间 {m['tf_ms']} 代理没发过(或太旧)"
        d = math.dist((tf[0], tf[1]), (sent[1], sent[2]))
        a = abs(math.remainder(tf[2] - sent[3], 2 * math.pi))
        if d > TF_MATCH_M or a > TF_MATCH_RAD:
            return f"执行端 TF 里的位姿跟代理发的差 {d:.2f} m / {math.degrees(a):.1f}°"
        return ""

    # ---- 授权

    def grant(self, goal_id: int, task: str, route_digest: str,
              kind: str = "follow_path") -> MA.Grant | MA.Verdict:
        g = self.auth.issue(goal_id=str(goal_id), task_id=task[:60], route_digest=route_digest,
                            kind=kind)
        if isinstance(g, MA.Verdict):
            self._n("grant_refused")
        return g

    def renew(self) -> None:
        """握手新鲜(最近一份核过的回执的 TF 不旧)才给当前授权续期。"""
        g = self.auth.grant
        if g is not None and self.ack_tf_stamp is not None \
                and self.clock() - self.ack_tf_stamp <= TF_MAX_AGE_S:
            self.auth.renew(g.gen)

    def cmd_why(self, vx: float, wz: float, pose: tuple[float, float, float], *,
                cmd_goal: Any, nav_goal: Any, route_digest: str | None) -> str:
        """Nav2 的这一拍能不能下发;能 → ``""``。"""
        self.renew()
        g = self.auth.grant
        gen = g.gen if (g is not None and cmd_goal is not None and cmd_goal == nav_goal
                        and str(nav_goal) == g.goal_id) else -1
        kind = "controller_sample" if vx >= 0 else "retreat"
        if vx == 0 and wz != 0:
            kind = "rotate"
        if g is not None and kind != g.kind and g.kind == "follow_path" and kind == "rotate":
            kind = "controller_sample"                    # 跟路时控制器原地转也是控制器采样
        v = self.auth.check_velocity(
            MA.Velocity(gen, vx, 0.0, wz, self.ack_tf_stamp if self.ack_tf_stamp is not None
                        else -math.inf, kind), pose, route_digest=route_digest)
        if not v.ok:
            self._n("cmd_refused")
            return v.why
        return ""

    def cancel(self) -> None:
        self.auth.cancel()

    def stopped(self) -> None:
        """执行端确认停下(目标终态回来、而且速度是零):之后才签新授权。"""
        if self.auth.cancelling is not None:
            self.auth.confirm_stopped(self.auth.cancelling)

    def sweep_why(self, pose: tuple[float, float, float], vx: float, wz: float,
                  kind: str) -> str:
        if vx == 0 and wz == 0:
            return ""
        ok, why = self.sweep.check(pose, vx, wz, kind)
        if not ok:
            self._n("sweep_refused")
        return "" if ok else why


def classifier(base: Any, view: Any, here: Any, odom_now: tuple[float, float, float] | None
               ) -> SW.Classified | None:
    """地图墙(``base`` = (blocked, res, origin))∪ 实时障碍记忆(``view.lookup``,按带子规矩;看不见的
    算未知)→ 扫掠验证器用的来源。没有地图 → None(不放行)。"""
    if base is None or here is None:
        return None
    blocked, res, (ox, oy) = base
    h, w = blocked.shape
    hx, hy, hyaw = float(here.x), float(here.y), float(here.yaw)
    c, s = math.cos(hyaw), math.sin(hyaw)

    def f(xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        i = np.floor((ys - oy) / res).astype(np.int64)
        j = np.floor((xs - ox) / res).astype(np.int64)
        out = (i < 0) | (j < 0) | (i >= h) | (j >= w)
        st = np.full(xs.shape, 3, dtype=np.int8)
        ok = ~out
        st[ok] = np.where(blocked[i[ok], j[ok]], 1, 0)
        if view is not None and odom_now is not None and ok.any():
            free = np.flatnonzero(st == 0)
            if free.size:
                dx, dy = xs[free] - hx, ys[free] - hy
                u, v = c * dx + s * dy, -s * dx + c * dy          # 此刻机身系
                occ_i, unk_i = view.lookup(list(zip(u.tolist(), v.tolist(), strict=True)),
                                           odom_now)
                st[free[np.asarray(unk_i, dtype=np.int64)]] = 2
                st[free[np.asarray(occ_i, dtype=np.int64)]] = 1
        return st, i * 1_000_003 + j

    return SW.Classified(f, res)
