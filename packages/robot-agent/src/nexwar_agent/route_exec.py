"""D87(第 7A.1 阶段):合法起步、路网重新接入、必经点 —— 隔离的任务路线执行器(没接进导航桥)。

替掉 7A 起步时未经授权的「先直走 1.2 m 看清再倒回」(D76 量到车头出走廊 0.92–0.99 m):

- **停在原地算**:每拍按从快到慢挑候选命令(前进带转向 / 原地转 / 倒车 —— 只挑任务允许的动作种类),
  每个候选都要 **D76 整车体扫掠在授权区域里**(走廊 ∪ 站点显式批准、没过期的区域)**而且**
  **扫掠新占的地方(S\\B0)被当前观测证明是空的**。都不过 → 停着,报原因。
- **任务中心线(业务)和物理允许区域分开**:中心线只决定往哪走、进度;能不能动只看物理区域 + 观测。
  起步 / 观察 / 脱困的额外区域只认任务里站点批准的 :class:`~nexwar_agent.corridor_sweep.Zone`
  (种类、圆心半径、到期、授权号);**没有**统一的 1.5 m 起步豁免。接入段(起点 → 路网)
  要由站点写进任务路线本身。
- **必经点**是任务协议字段:进度只在车体中心真进了下一个必经点的半径才往前(不投影跳点、不回退);
  跟线的投影只在「当前段 … 下一个没到的必经点所在段」之间找,不会跳过必经点。
- **换路**:新路线要审批、版本更高、按顺序包含剩下的必经点,:class:`RouteGrant` 原子替换;
  旧路线立即作废。路线授权失效的那一刻起不动。
- **重新接入**:车被推离 / 绕行后不在走廊里,扫掠本身就出区域 → 停着;站点显式批准脱困区域以后才在
  区域里回到路线(最近点只在剩余段里找)。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from nexwar_agent import corridor_sweep as CS

ACTIONS = frozenset({"forward", "rotate", "reverse"})


@dataclass(frozen=True)
class TaskRoute:
    task_id: str
    route_digest: str
    revision: int
    line: tuple[tuple[float, float], ...]          # 冻结中心折线(含站点批准的接入段)
    half_w: float
    must_pass: tuple[CS.MustPass, ...] = ()
    zones: tuple[CS.Zone, ...] = ()                # 站点显式批准的起步 / 观察 / 脱困区域
    actions: frozenset[str] = frozenset({"forward", "rotate"})
    goal_tol: float = 0.2


def _proj(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
          ) -> tuple[float, float]:
    """投影到线段:回 (到 a 的弧长, 距离)。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 1e-9:
        return 0.0, math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(L, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return t, math.hypot(a[0] + dx / L * t - p[0], a[1] + dy / L * t - p[1])


@dataclass
class RouteExecutor:
    task: TaskRoute
    coverage: Any                                  # obs_coverage.Coverage
    grant: CS.RouteGrant
    body: CS.Body = field(default_factory=CS.Body)
    dyn: CS.Dyn = field(default_factory=CS.Dyn)
    v_max: float = 0.6
    w_max: float = 0.8
    lookahead: float = 0.6
    sample: float = 0.08                           # 车体采样(台架放粗;越粗越不保守)
    state: str = "start"                           # start / follow / arrived / blocked
    s: float = 0.0                                 # 沿线弧长进度(只往前)
    why: str = ""
    log: list[dict] = field(default_factory=list)
    stuck_s: float = 0.0
    block_after_s: float = 3.0

    def __post_init__(self) -> None:
        self._install(self.task)
        self.mp = CS.MustPassProgress(list(self.task.must_pass))

    def _install(self, task: TaskRoute) -> None:
        self.task = task
        self.region = CS.Region(list(task.line), task.half_w, list(task.zones))
        self.sweep = CS.CorridorSweep(self.region, self.body, self.dyn, task.route_digest,
                                      step=self.sample)
        self._cum = [0.0]
        for a, b in zip(task.line, task.line[1:], strict=False):
            self._cum.append(self._cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))

    # ------------------------------------------------------------ 路线几何
    def _seg_of_s(self, s: float) -> int:
        for i in range(len(self._cum) - 1):
            if s <= self._cum[i + 1] + 1e-9:
                return i
        return len(self._cum) - 2

    def _s_limit(self) -> float:
        """进度上限:下一个没到的必经点在线上的弧长(不许投影跳过它)。"""
        rem = self.mp.remaining()
        if not rem:
            return self._cum[-1]
        m = rem[0]
        best = None
        for i, (a, b) in enumerate(zip(self.task.line, self.task.line[1:], strict=False)):
            t, d = _proj((m.x, m.y), a, b)
            if best is None or d < best[0]:
                best = (d, self._cum[i] + t)
        return best[1]

    def _at(self, s: float) -> tuple[float, float]:
        i = self._seg_of_s(s)
        a, b = self.task.line[i], self.task.line[i + 1]
        L = max(1e-9, self._cum[i + 1] - self._cum[i])
        f = max(0.0, min(1.0, (s - self._cum[i]) / L))
        return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f

    def _advance(self, x: float, y: float) -> None:
        """进度:只在当前段到上限之间找最近点,只往前。"""
        lim = self._s_limit()
        i0 = self._seg_of_s(self.s)
        best = None
        for i in range(i0, self._seg_of_s(lim) + 1):
            a, b = self.task.line[i], self.task.line[i + 1]
            t, d = _proj((x, y), a, b)
            s = min(lim, max(self.s, self._cum[i] + t))
            if best is None or d < best[0] - 1e-9:
                best = (d, s)
        if best is not None:
            self.s = max(self.s, best[1])

    # ------------------------------------------------------------ 候选与核验
    def _ok(self, pose, vx: float, wz: float, now: float) -> str:
        ok, why = self.sweep.check(pose, vx, wz, now)
        if not ok:
            return "region:" + why
        ok, why = self.coverage.covered_free(pose, self.sweep.swept_new(pose, vx, wz), now)
        return "" if ok else "obs:" + why

    def _candidates(self, pose) -> list[tuple[float, float, str]]:
        x, y, th = pose
        lim = self._s_limit()
        tx, ty = self._at(min(lim, self.s + self.lookahead))
        if math.hypot(tx - x, ty - y) < 0.05:                       # 已经在目标点
            tx, ty = self._at(min(self._cum[-1], self.s + self.lookahead + 0.3))
        e = math.remainder(math.atan2(ty - y, tx - x) - th, math.tau)
        out: list[tuple[float, float, str]] = []
        acts = self.task.actions
        if abs(e) > 0.35:
            if "rotate" in acts:
                out += [(0.0, math.copysign(w, e), "rotate") for w in (self.w_max, 0.4, 0.2)]
            if "reverse" in acts and abs(e) > 2.6:
                out += [(-v, 0.0, "reverse") for v in (0.2, 0.1)]
        elif "forward" in acts:
            for v in (self.v_max, 0.6 * self.v_max, 0.3 * self.v_max, 0.1):
                out.append((v, max(-self.w_max, min(self.w_max, 1.5 * e)), "forward"))
        return out

    # ------------------------------------------------------------ 一拍
    def step(self, pose, now: float, dt: float) -> tuple[float, float, str]:
        x, y, _ = pose
        self.mp.update(x, y, now)
        self._advance(x, y)
        if self.state in ("arrived", "blocked"):
            return 0.0, 0.0, self.state
        if not self.grant.valid_for(self.task.route_digest, now):
            return self._stop(dt, "路线授权无效 / 已作废:不动")
        gx, gy = self.task.line[-1]
        if not self.mp.remaining() and math.hypot(gx - x, gy - y) <= self.task.goal_tol:
            self.state = "arrived"
            self.log.append({"t": now, "kind": "arrived"})
            return 0.0, 0.0, "arrived"
        cands = self._candidates(pose)
        reasons = []
        for vx, wz, kind in cands:
            why = self._ok(pose, vx, wz, now)
            if not why:
                self.stuck_s = 0.0
                if self.state == "start":
                    self.state = "follow"
                    self.log.append({"t": now, "kind": "start", "act": kind})
                return vx, wz, kind
            reasons.append(f"{kind}({vx:.2f},{wz:.2f}) {why}")
        return self._stop(dt, reasons[0] if reasons else "任务不允许需要的动作种类")

    def _stop(self, dt: float, why: str) -> tuple[float, float, str]:
        self.stuck_s += dt
        self.why = why
        if self.stuck_s >= self.block_after_s and self.state != "blocked":
            self.state = "blocked"
            self.log.append({"kind": "blocked", "why": why})
        return 0.0, 0.0, why

    # ------------------------------------------------------------ 换路 / 重新接入
    def switch_route(self, new: TaskRoute, *, approved: bool, now: float, ttl: float) -> str:
        """原子换路:审批 + 版本更高 + 按顺序包含剩下的必经点。空串 = 换了。"""
        if new.task_id != self.task.task_id:
            return "不是同一个任务"
        why = self.mp.path_why(_densify(new.line))
        if why:
            return why
        if not self.grant.switch(new.route_digest, new.revision, now, ttl, approved):
            return "没审批 / 版本不比现在的高"
        rem = self.mp.remaining()
        self._install(new)
        self.mp = CS.MustPassProgress(list(rem))                     # 已到的不算两次,剩下的照序
        self.s, self.state, self.stuck_s = 0.0, "follow", 0.0
        self.log.append({"t": now, "kind": "switched", "digest": new.route_digest,
                         "line": list(new.line), "half_w": new.half_w})
        return ""

    def approve_zone(self, z: CS.Zone) -> None:
        """站点显式批准的区域(脱困 / 观察)。没过期才算(CorridorSweep 每拍核)。"""
        self.task = TaskRoute(**{**self.task.__dict__, "zones": (*self.task.zones, z)})
        self.region.zones.append(z)
        if self.state == "blocked":
            self.state, self.stuck_s = "follow", 0.0


def _densify(line, step: float = 0.1) -> list[tuple[float, float]]:
    out = []
    for a, b in zip(line, line[1:], strict=False):
        n = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / step))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(n)]
    return out + [tuple(line[-1])]
