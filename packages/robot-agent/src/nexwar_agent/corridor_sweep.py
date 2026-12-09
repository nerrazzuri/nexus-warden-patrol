"""D76(第 7A 阶段):任务走廊 + 完整车体扫掠 —— 隔离原型(默认不接线;没接进导航桥)。

两件事分开:

- **业务约束**(D61 语义保留):任务的中心折线、必经点(有序)和运行进度。重规划只能接着**剩下**的
  必经点走;进度只靠**真的经过**(车体中心进了必经点半径)往前,不因投影跳过,不回退。
- **物理授权区域**:车体(含外伸腿 / 上装)在任何时刻能占的地方 = 中心线两侧各 ``half_w`` 的走廊
  ∪ 显式授权的区域(起步 / 观测 / 恢复 / 绕行,各有种类和到期时刻)**减去站点划的禁止区**
  (7A.1 D87:禁止区优先级最高,走廊和批准区域都盖不过它)。**没有授权的起步区就不能进**;
  不再有 D61 那种默认 1.5 m 起步圆。

扫掠:车体矩形 + 外伸 + 定位位置误差 + 朝向误差(按半对角线折算)+ 余量,沿「控制延迟 → 线 / 角
制动」轨迹采样(倒车、原地转都算),每个采样位姿的车体**边界和内部**都要在区域里。

线路版本:授权绑定路线摘要;换路要新授权,原子替换(旧的立即作废)。

参数全部 PROVISIONAL(0.93×0.48 m、半宽 0.75 m 都是 LAB 暂定),**不能**据此扩大客户权限。
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from nexwar_contract import footprint as FP

Pose = tuple[float, float, float]


ZONE_KINDS = frozenset({"start", "observe", "recovery", "bypass"})


@dataclass(frozen=True)
class Zone:
    kind: str                       # start / observe / recovery / bypass(预先批准的绕行区域)
    cx: float
    cy: float
    r: float
    until: float                    # 授权到期(本模块调用方的单调钟)
    grant_id: str


@dataclass(frozen=True)
class Body:
    length: float = FP.BODY_LEN     # 车身尺寸只从 footprint 取(PROVISIONAL,LAB)
    width: float = FP.BODY_WID
    out_front: float = 0.0          # 外伸(腿 / 上装)
    out_rear: float = 0.0
    out_side: float = 0.0
    pose_err: float = 0.05
    yaw_err: float = math.radians(2.0)
    margin: float = 0.02

    def half(self) -> tuple[float, float, float]:
        """(前, 后, 侧) 半尺寸,含外伸、位置误差、朝向误差折算、余量。"""
        diag = math.hypot(self.length / 2 + self.out_front, self.width / 2 + self.out_side)
        yaw_pad = diag * math.sin(self.yaw_err)
        pad = self.pose_err + yaw_pad + self.margin
        return (self.length / 2 + self.out_front + pad, self.length / 2 + self.out_rear + pad,
                self.width / 2 + self.out_side + pad)


@dataclass(frozen=True)
class Dyn:
    latency_s: float = 0.15         # PROVISIONAL
    decel: float = 0.6
    ang_decel: float = 1.5
    dt: float = 0.02


def _seg(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


@dataclass(frozen=True)
class Keepout:
    """站点划的禁止区(多边形)。不过期,执行器不能删;车体任何一点都不能进。"""
    keepout_id: str
    poly: tuple[tuple[float, float], ...]

    def depth(self, x: float, y: float) -> float:
        """> 0 = 在禁止区里(离边界多深);≤ 0 = 在外面(负的离边界距离)。"""
        n = len(self.poly)
        d = min(_seg((x, y), self.poly[i], self.poly[(i + 1) % n]) for i in range(n))
        inside = False
        for i in range(n):
            (ax, ay), (bx, by) = self.poly[i], self.poly[(i + 1) % n]
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
        return d if inside else -d


@dataclass
class Region:
    """物理授权区域。``line`` = 冻结的中心折线(出发 → 必经 → 终点)。"""
    line: list[tuple[float, float]]
    half_w: float = 0.75            # PROVISIONAL(LAB)
    zones: list[Zone] = field(default_factory=list)
    keepouts: list[Keepout] = field(default_factory=list)

    def corridor_out(self, x: float, y: float) -> float:
        d = min(_seg((x, y), a, b) for a, b in zip(self.line, self.line[1:], strict=False))
        return d - self.half_w

    def out(self, x: float, y: float, now: float, *, zones: bool = True) -> float:
        """点在区域外多远(≤ 0 = 在里面)。过期的区域不算。"""
        o = self.corridor_out(x, y)
        if zones:
            for z in self.zones:
                if now <= z.until:
                    o = min(o, math.hypot(x - z.cx, y - z.cy) - z.r)
        for k in self.keepouts:                     # 禁止区盖过一切(不管 zones 开没开)
            o = max(o, k.depth(x, y))
        return o


def body_points(body: Body, step: float = 0.04) -> list[tuple[float, float]]:
    """机身系的采样点:边界(含四角)+ 内部网格。"""
    f, r, s = body.half()
    xs = [-r + i * step for i in range(int((f + r) / step) + 1)] + [f]
    ys = [-s + j * step for j in range(int(2 * s / step) + 1)] + [s]
    return [(x, y) for x in xs for y in ys]


def trajectory(pose: Pose, vx: float, wz: float, dyn: Dyn) -> list[Pose]:
    """从 ``pose`` 按 (vx, wz) 先走 ``latency`` 再各自制动到 0 的采样位姿(含起点)。"""
    x, y, th = pose
    out = [pose]
    t, v, w = 0.0, vx, wz
    while True:
        if t >= dyn.latency_s:
            v = math.copysign(max(0.0, abs(v) - dyn.decel * dyn.dt), v) if v else 0.0
            w = math.copysign(max(0.0, abs(w) - dyn.ang_decel * dyn.dt), w) if w else 0.0
        if v == 0.0 and w == 0.0 and t >= dyn.latency_s:
            break
        x += v * math.cos(th) * dyn.dt
        y += v * math.sin(th) * dyn.dt
        th += w * dyn.dt
        t += dyn.dt
        out.append((x, y, th))
        if t > 30.0:
            break
    return out


@dataclass
class CorridorSweep:
    region: Region
    body: Body = field(default_factory=Body)
    dyn: Dyn = field(default_factory=Dyn)
    route_digest: str = ""
    step: float = 0.04                          # 车体采样间距(台架可放粗;越粗越不保守)
    _pts: list[tuple[float, float]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._pts = body_points(self.body, self.step)

    def check(self, pose: Pose, vx: float, wz: float, now: float) -> tuple[bool, str]:
        if vx == 0.0 and wz == 0.0:
            return True, ""
        worst, at = 0.0, None
        for (x, y, th) in trajectory(pose, vx, wz, self.dyn):
            c, s = math.cos(th), math.sin(th)
            for (bx, by) in self._pts:
                o = self.region.out(x + c * bx - s * by, y + s * bx + c * by, now)
                if o > worst:
                    worst, at = o, (x + c * bx - s * by, y + s * bx + c * by)
        if worst > 1e-9 and at is not None:
            return False, (f"车体扫掠在 ({at[0]:.2f}, {at[1]:.2f}) 出授权区域 {worst:.2f} m")
        return True, ""

    def swept_new(self, pose: Pose, vx: float, wz: float) -> list[tuple[float, float]]:
        """D85 / D88:扫掠区域 S 减去**当前**车体 B0(B0 是车体自己占着的地方,不是「自由」的证据,
        也不用观测去证)。S\\B0 的每一点都要有独立的观测覆盖。B0 按闭集算(边界是车体自己);
        车体动出去哪怕一点,新占的地方都要证 —— 不额外扣任何余量(没有死区)。"""
        f, r, sd = self.body.half()
        c0, s0 = math.cos(pose[2]), math.sin(pose[2])
        out: list[tuple[float, float]] = []
        seen: set[tuple[int, int]] = set()
        for (x, y, th) in trajectory(pose, vx, wz, self.dyn):
            c, s = math.cos(th), math.sin(th)
            for (bx, by) in self._pts:
                wx, wy = x + c * bx - s * by, y + s * bx + c * by
                dx, dy = wx - pose[0], wy - pose[1]
                lx, ly = c0 * dx + s0 * dy, -s0 * dx + c0 * dy        # 当前车体系
                e = 1e-9                                               # 只容浮点误差
                if -r - e <= lx <= f + e and -sd - e <= ly <= sd + e:  # B0 闭集(含边界)才扣
                    continue
                key = (round(wx / 0.04), round(wy / 0.04))
                if key not in seen:
                    seen.add(key)
                    out.append((wx, wy))
        return out

    def validate(self, pose: Pose, vx: float, wz: float, now: float) -> tuple[str, bool]:
        """给 D74 闸的核验结论:(验证器名, 通过?)。"""
        return ("corridor_sweep", self.check(pose, vx, wz, now)[0])


# ---------------------------------------------------------------- 必经点 / 进度 / 线路版本


@dataclass(frozen=True)
class MustPass:
    mp_id: str
    x: float
    y: float
    r: float


@dataclass
class MustPassProgress:
    """有序必经点;``next`` 只在车体中心真进了下一个必经点的半径时 +1(不跳、不回退)。"""
    items: list[MustPass]
    next: int = 0
    passed_at: list[float] = field(default_factory=list)

    def update(self, x: float, y: float, now: float) -> None:
        if self.next < len(self.items):
            m = self.items[self.next]
            if math.hypot(x - m.x, y - m.y) <= m.r:
                self.next += 1
                self.passed_at.append(now)

    def remaining(self) -> list[MustPass]:
        return self.items[self.next:]

    def path_why(self, path: Sequence[Sequence[float]]) -> str:
        """重规划出来的路:必须**按顺序**经过剩下的每一个必经点。"""
        k = 0
        rem = self.remaining()
        for p in path:
            if k < len(rem) and math.hypot(p[0] - rem[k].x, p[1] - rem[k].y) <= rem[k].r:
                k += 1
        if k < len(rem):
            return f"重规划的路没按顺序经过必经点 {rem[k].mp_id}"
        return ""


@dataclass
class RouteGrant:
    """路线授权:绑定路线摘要 + 版本;换路 = 新授权原子替换,旧的立即作废。"""
    route_digest: str | None = None
    revision: int = 0
    revoked: bool = False
    expires: float = 0.0

    def switch(self, new_digest: str, revision: int, now: float, ttl: float,
               approved: bool) -> bool:
        if not approved or revision <= self.revision:
            return False
        self.route_digest, self.revision = new_digest, revision
        self.revoked, self.expires = False, now + ttl
        return True

    def valid_for(self, digest: str, now: float) -> bool:
        return (not self.revoked and digest == self.route_digest and now <= self.expires)


def measure(traj: Sequence[Pose], region: Region, body: Body, *, now: float = 0.0
            ) -> dict[str, float]:
    """两种口径(给报告):中心点 / 整车体,各有 / 无区域豁免,出走廊的最大值(m,≤0 记 0)。"""
    pts = body_points(Body(body.length, body.width, body.out_front, body.out_rear,
                           body.out_side, 0.0, 0.0, 0.0))
    res = {"center_zones": 0.0, "center_nozones": 0.0, "body_zones": 0.0, "body_nozones": 0.0}
    for (x, y, th) in traj:
        for z, key in ((True, "zones"), (False, "nozones")):
            res["center_" + key] = max(res["center_" + key], region.out(x, y, now, zones=z))
        c, s = math.cos(th), math.sin(th)
        for (bx, by) in pts:
            px, py = x + c * bx - s * by, y + s * bx + c * by
            for z, key in ((True, "zones"), (False, "nozones")):
                res["body_" + key] = max(res["body_" + key], region.out(px, py, now, zones=z))
    return {k: round(max(0.0, v), 3) for k, v in res.items()}
