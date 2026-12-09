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

**三类空间(7A.1 中期评审决定)**:

1. 正常走廊(任务中心线两侧 ``half_w``);
2. 站点**预先批准**的绕行区域(``Zone(kind="bypass")``,有到期):沿线走不通时,执行器**在
   走廊 ∪ 没过期的批准区域里自己规划绕行**(:mod:`nexwar_agent.bypass_plan`,位姿格运动基元 A*);
   规划只是挑路,每拍照样过「整车体扫掠在区域里 + 新扫的地方被观测证明是空的」两道核验;
3. 站点划的**禁止区**(:class:`~nexwar_agent.corridor_sweep.Keepout`):优先级最高,不过期。

执行器**不能自己扩大授权区域**:区域只从任务路线来,或者经 :meth:`RouteExecutor.approve_zone`
(要站点批准、同一任务、同一路线版本);换路不能去掉禁止区。安全余量沿用 D76 的未标定值,没调。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from nexwar_agent import bypass_plan as BP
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
    zones: tuple[CS.Zone, ...] = ()                # 站点显式批准的起步 / 观察 / 脱困 / 绕行区域
    actions: frozenset[str] = frozenset({"forward", "rotate"})
    goal_tol: float = 0.2
    keepouts: tuple[CS.Keepout, ...] = ()          # 站点划的禁止区(优先级最高)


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
    plan_margin: float = 1.0                       # 绕行区半径外这么远就开始按规划走
    plan_q: list | None = None                     # 绕行计划 [(基元, 终点位姿)];None = 没有
    plan_left: float = 0.0                         # 当前基元剩下的执行时长

    def __post_init__(self) -> None:
        self._install(self.task)
        self.mp = CS.MustPassProgress(list(self.task.must_pass))

    def _install(self, task: TaskRoute) -> None:
        bad = [z.kind for z in task.zones if z.kind not in CS.ZONE_KINDS]
        if bad:
            raise ValueError(f"区域种类不认识:{bad}")
        self.task = task
        self.region = CS.Region(list(task.line), task.half_w, list(task.zones),
                                list(task.keepouts))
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
        reasons: list[str] = []
        if self._near_bypass(pose, now):
            got = self._bypass_step(pose, now, dt, reasons)
            if got is not None:
                return got
        else:
            if self.plan_q is not None:
                self.log.append({"t": now, "kind": "detour_end", "s": round(self.s, 2)})
            self.plan_q = None
            got = self._try(pose, self._candidates(pose), now, reasons)
            if got is not None:
                return got
        return self._stop(dt, reasons[0] if reasons else "任务不允许需要的动作种类")

    def _try(self, pose, cands, now: float, reasons: list[str], tag: str = ""
             ) -> tuple[float, float, str] | None:
        for vx, wz, kind in cands:
            why = self._ok(pose, vx, wz, now)
            if not why:
                self.stuck_s = 0.0
                if self.state == "start":
                    self.state = "follow"
                    self.log.append({"t": now, "kind": "start", "act": kind})
                return vx, wz, tag + kind
            reasons.append(f"{tag}{kind}({vx:.2f},{wz:.2f}) {why}")
        return None

    def _stop(self, dt: float, why: str) -> tuple[float, float, str]:
        self.stuck_s += dt
        self.why = why
        if self.stuck_s >= self.block_after_s and self.state != "blocked":
            self.state = "blocked"
            self.log.append({"kind": "blocked", "why": why})
        return 0.0, 0.0, why

    # ------------------------------------------------------------ 批准区域内绕行
    def _near_bypass(self, pose, now: float) -> list[CS.Zone]:
        """车在哪些没过期的绕行区附近(区域半径 + ``plan_margin`` 以内)。"""
        return [z for z in self.region.zones if z.kind == "bypass" and now <= z.until
                and math.hypot(pose[0] - z.cx, pose[1] - z.cy) <= z.r + self.plan_margin]

    def _progress(self, x: float, y: float, lim: float) -> tuple[float, float, float]:
        """(进度, 离线距离, 那段线的方向):只在当前段 … 上限之间投影,上限封顶(不跳必经点)。"""
        best = None
        for i in range(self._seg_of_s(self.s), self._seg_of_s(lim) + 1):
            a, b = self.task.line[i], self.task.line[i + 1]
            t, d = _proj((x, y), a, b)
            if best is None or d < best[1] - 1e-9:
                best = (min(lim, self._cum[i] + t), d, math.atan2(b[1] - a[1], b[0] - a[0]))
        return best if best is not None else (self.s, 0.0, 0.0)

    def _replan(self, pose, now: float) -> str:
        zs = self._near_bypass(pose, now)
        lim = self._s_limit()
        s_far = None
        k = 1
        while self.s + k * 0.1 <= lim:                       # 前面的线上落在绕行区里的最远进度
            px, py = self._at(self.s + k * 0.1)
            if any(math.hypot(px - z.cx, py - z.cy) <= z.r for z in zs):
                s_far = self.s + k * 0.1
            k += 1
        if s_far is None:
            self.plan_q = []
            return "前面的线上没有绕行区:照线走"
        s_goal = min(lim, s_far + 0.3)
        m = self.plan_margin
        bounds = (min([pose[0]] + [z.cx - z.r for z in zs]) - m,
                  max([pose[0]] + [z.cx + z.r for z in zs]) + m,
                  min([pose[1]] + [z.cy - z.r for z in zs]) - m,
                  max([pose[1]] + [z.cy + z.r for z in zs]) + m)
        free: dict[tuple[int, int], bool] = {}
        tri = getattr(self.coverage, "cell_state", None)

        def known_free(x: float, y: float) -> bool:
            # 覆盖模型给三态时:规划把「未知」当能走(阴影背后),只避开看见的障碍 —— 执行时每拍
            # 新扫的地方照样要被证明是空的。只给二态的覆盖模型:未知当不能走(保守)。
            kk = (round(x / 0.05), round(y / 0.05))
            if kk not in free:
                free[kk] = (tri(pose, (x, y), now) != "occ" if tri is not None
                            else self.coverage.covered_free(pose, [(x, y)], now)[0])
            return free[kk]

        v_plan = 0.3
        stop_d = v_plan * self.dyn.latency_s + v_plan * v_plan / (2 * self.dyn.decel)
        got = BP.plan(tuple(pose), half=self.body.half(), v=v_plan, inflate=stop_d,
                      region_out=lambda x, y: self.region.out(x, y, now), known_free=known_free,
                      progress=lambda x, y: self._progress(x, y, lim), s_goal=s_goal,
                      actions=self.task.actions, bounds=bounds)
        if got is None:
            self.plan_q = None
            return "批准区域里找不到能走的绕行路(按当前观测)"
        self.plan_q = list(got)
        self.plan_left = self.plan_q[0][0].dur if self.plan_q else 0.0
        self.log.append({"t": now, "kind": "detour", "n": len(got), "s_goal": round(s_goal, 2)})
        return ""

    def _bypass_step(self, pose, now: float, dt: float, reasons: list[str]):
        if not self.plan_q:
            why = self._replan(pose, now)
            if why:
                if self.plan_q == []:                        # 用不着绕:照线走
                    return self._try(pose, self._candidates(pose), now, reasons)
                reasons.append("bypass:" + why)
                return None
        pr, end = self.plan_q[0]
        for f in (1.0, 1.0 / 3.0):                           # 计划速度,不行就 1/3
            vx, wz = pr.vx * f, pr.wz * f
            why = self._ok(pose, vx, wz, now)
            if not why:
                self.stuck_s = 0.0
                if self.state == "start":
                    self.state = "follow"
                    self.log.append({"t": now, "kind": "start", "act": pr.kind})
                self.plan_left -= dt * f
                if self.plan_left <= 1e-6:
                    self.plan_q.pop(0)
                    err = math.hypot(pose[0] + vx * math.cos(pose[2]) * dt - end[0],
                                     pose[1] + vx * math.sin(pose[2]) * dt - end[1])
                    if self.plan_q and err <= 0.1:
                        self.plan_left = self.plan_q[0][0].dur
                    else:
                        self.plan_q = None                   # 走完 / 偏了:下一拍重规划
                return vx, wz, "bypass:" + pr.kind
            reasons.append(f"bypass:{pr.kind}({vx:.2f},{wz:.2f}) {why}")
        self.plan_q = None                                   # 核验不过:停这一拍,下一拍重规划
        return None

    # ------------------------------------------------------------ 换路 / 重新接入
    def switch_route(self, new: TaskRoute, *, approved: bool, now: float, ttl: float) -> str:
        """原子换路:审批 + 版本更高 + 按顺序包含剩下的必经点。空串 = 换了。"""
        if new.task_id != self.task.task_id:
            return "不是同一个任务"
        why = self.mp.path_why(_densify(new.line))
        if why:
            return why
        kept = {k.keepout_id for k in new.keepouts}
        dropped = [k.keepout_id for k in self.task.keepouts if k.keepout_id not in kept]
        if dropped:
            return f"新路线去掉了禁止区 {dropped}:不换"
        if not self.grant.switch(new.route_digest, new.revision, now, ttl, approved):
            return "没审批 / 版本不比现在的高"
        rem = self.mp.remaining()
        self._install(new)
        self.mp = CS.MustPassProgress(list(rem))                     # 已到的不算两次,剩下的照序
        self.s, self.state, self.stuck_s, self.plan_q = 0.0, "follow", 0.0, None
        self.log.append({"t": now, "kind": "switched", "digest": new.route_digest,
                         "line": list(new.line), "half_w": new.half_w})
        return ""

    def approve_zone(self, z: CS.Zone, *, approved: bool, task_id: str, revision: int) -> str:
        """站点显式批准的区域(脱困 / 观察 / 绕行)。空串 = 收下。没过期才算(CorridorSweep 每拍核)。

        只收站点批准、同一任务、**当前**路线版本的;执行器自己没有别的加区域的路子。禁止区照样
        盖过它(Region.out)。"""
        if not approved:
            return "没有站点批准:不收"
        if task_id != self.task.task_id or revision != self.task.revision:
            return "不是当前任务 / 路线版本:不收"
        if z.kind not in CS.ZONE_KINDS:
            return f"区域种类 {z.kind!r} 不认识:不收"
        self.task = TaskRoute(**{**self.task.__dict__, "zones": (*self.task.zones, z)})
        self.region.zones.append(z)
        self.log.append({"kind": "zone_approved", "zone": z.kind, "grant": z.grant_id})
        if self.state == "blocked":
            self.state, self.stuck_s = "follow", 0.0
        return ""


def _densify(line, step: float = 0.1) -> list[tuple[float, float]]:
    out = []
    for a, b in zip(line, line[1:], strict=False):
        n = max(1, int(math.hypot(b[0] - a[0], b[1] - a[1]) / step))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(n)]
    return out + [tuple(line[-1])]
