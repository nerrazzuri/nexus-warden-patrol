"""D61(开发第 6 阶段):SF10 路网任务语义。

问题(R55 roadnet_L,12-06 复现):派发时查的路沿着路网,可一旦「走偏 → 停下重查」,重查只按
「此刻位置 → 终点」要路,**路网丢了**,改抄直线;原型自报的 ``unauthorized`` 只比对 Nav2 回报
的路和我们发出的路,从不比对任务,所以是 0。

这里把「任务允许走哪儿」单独定下来,每一条要授权的路(首发、重查、换目标、局部搜索放行的)
都先过这一关:

- **有路网、派发时选了走路网**(``routenet.route`` 给出途经点)→ 这趟任务的合法区域冻结为:
  上路段(出发点 → 第一个途经点)+ 沿途经点的折线 + 下路段(最后一个途经点 → 终点),
  两侧各 :data:`CORRIDOR_M`。在走廊里绕障碍是合法绕行;出走廊 = 要新的任务授权,不派、停下报原因。
  **不是中心线距离**:判的是整条要执行的路(每个位姿)在不在走廊里,不是某个点离中线多远。
- 走过的部分按沿线进度记住(只往前),重查时从此刻的进度起只沿**剩下**的途经点走,不回头、
  不跳过。
- 机器人此刻已经在走廊外(被推开、躲人):离走廊不超过 :data:`REJOIN_M` 的那一小段接回去允许,
  再远就不派。
- 没有路网、或派发时路网不适用(直走更划算,W48 原规矩)→ 这趟没有走廊约束,只照原来的路线检查。

宽度是 PROVISIONAL(台架值),不是 D1 Max 标定。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

#: 走廊半宽(m)。PROVISIONAL:台架上绕开 0.6 m 宽的箱子要 ~0.7 m,取 0.75
CORRIDOR_M = 0.75
#: 位姿容差(压缩路径的三位小数、拐角原地转的抖动)
TOL_M = 0.05
#: 此刻在走廊外时,允许的接回去那一小段最长多远
REJOIN_M = 0.5
#: 起步区半径(m,PROVISIONAL):任务起点周围这么大的圆里,起步动作(盲带先直走看清 1.2 m 再倒回、
#: 原地转到路的方向)合法 —— 机器人本来就站在这儿,只沿自己的朝向前后挪。写明的语义,不是悄悄放宽;
#: 要不要这样定,所有者决定(见 D61 文档)
START_ZONE_M = 1.5
#: 沿线进度往前认的条件:离折线不超过这么远才算「走到了这里」
PROGRESS_NEAR_M = CORRIDOR_M


def _proj(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> tuple[float, float]:
    """点到线段的 (距离, 线段上参数 t∈[0,1])。"""
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 < 1e-12:
        return math.dist((p[0], p[1]), (ax, ay)), 0.0
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.dist((p[0], p[1]), (ax + t * dx, ay + t * dy)), t


@dataclass(slots=True)
class TaskRoute:
    """一趟任务冻结下来的合法走廊。``pts`` = 出发点、途经点…、终点。"""

    pts: list[tuple[float, float]]
    corridor: float = CORRIDOR_M
    start_zone: float = START_ZONE_M
    #: 沿折线已走到的弧长(只往前)
    progress: float = 0.0
    _cum: list[float] = field(default_factory=list)

    @classmethod
    def build(cls, start: Sequence[float], via: Sequence[Sequence[float]],
              goal: Sequence[float], corridor: float = CORRIDOR_M) -> TaskRoute | None:
        """派发时选了走路网才有约束;没途经点 → None(没有走廊约束)。"""
        if not via:
            return None
        pts = [(float(start[0]), float(start[1]))]
        pts += [(float(x), float(y)) for x, y in via]
        pts.append((float(goal[0]), float(goal[1])))
        t = cls(pts, corridor)
        t._cum = [0.0]
        for a, b in zip(pts, pts[1:], strict=False):
            t._cum.append(t._cum[-1] + math.dist(a, b))
        return t

    # ---- 几何 ----
    def dist(self, x: float, y: float) -> float:
        """点离合法折线多远(m)。"""
        return min(_proj((x, y), a, b)[0] for a, b in zip(self.pts, self.pts[1:], strict=False))

    def outside(self, x: float, y: float) -> float:
        """点在合法区域(走廊 ∪ 起步区)外多远;在里面 ≤ 0。"""
        if math.dist((x, y), self.pts[0]) <= self.start_zone:
            return 0.0
        return self.dist(x, y) - self.corridor

    def _along(self, x: float, y: float, near: float) -> float | None:
        """点在折线上的弧长位置:从已走到的进度往后找第一个离折线 ≤ near 的投影;找不到 None。"""
        best = None
        for k, (a, b) in enumerate(zip(self.pts, self.pts[1:], strict=False)):
            if self._cum[k + 1] < self.progress - 1e-6:
                continue
            d, t = _proj((x, y), a, b)
            if d <= near:
                s = self._cum[k] + t * (self._cum[k + 1] - self._cum[k])
                if s >= self.progress - 1e-6 and (best is None or d < best[0]):
                    best = (d, s)
        return None if best is None else best[1]

    # ---- 进度 ----
    def update(self, x: float, y: float) -> None:
        """每拍:机器人在走廊里,就把进度往前推到它的投影(只往前)。"""
        s = self._along(x, y, PROGRESS_NEAR_M)
        if s is not None and s > self.progress:
            self.progress = s

    def remaining_via(self, x: float, y: float) -> list[tuple[float, float]]:
        """从此刻起还要经过的途经点(不含终点):进度之后的那些,离此刻太近(< 0.3 m)的去掉。"""
        self.update(x, y)
        out = []
        for k in range(1, len(self.pts) - 1):
            if self._cum[k] > self.progress + 1e-6 and math.dist((x, y), self.pts[k]) >= 0.3:
                out.append(self.pts[k])
        return out

    # ---- 授权前核对 ----
    def violation(self, path: Sequence[Sequence[float]]) -> str:
        """要执行的这条路违不违反任务;不违反 → ``""``。

        规则:每个位姿都要在走廊里(容差 :data:`TOL_M`);起头允许一小段接回走廊(机器人此刻在
        走廊外时),那一段不超过 :data:`REJOIN_M`;终点要是任务终点。"""
        if not path:
            return "要执行的路是空的"
        k0 = 0
        if self.outside(path[0][0], path[0][1]) > TOL_M:
            run = 0.0
            while k0 < len(path) and self.outside(path[k0][0], path[k0][1]) > TOL_M:
                if k0:
                    run += math.dist(path[k0 - 1][:2], path[k0][:2])
                k0 += 1
            if run > REJOIN_M or k0 == len(path):
                return (f"出发点离任务走廊 {self.outside(path[0][0], path[0][1]):.2f} m,"
                        f"接回去要走 {run:.2f} m(> {REJOIN_M:g} m):要新的任务授权")
        worst, at = 0.0, None
        for p in path[k0:]:
            d = self.outside(p[0], p[1])
            if d > worst:
                worst, at = d, p
        if worst > TOL_M and at is not None:
            return (f"路线在 ({at[0]:.2f}, {at[1]:.2f}) 离开任务走廊 {worst:.2f} m"
                    f"(半宽 {self.corridor:g} m):要新的任务授权")
        if math.dist(path[-1][:2], self.pts[-1]) > self.corridor:
            return "路线终点不是任务终点"
        return ""

    def as_dict(self) -> dict[str, object]:
        return {"pts": [[round(x, 3), round(y, 3)] for x, y in self.pts],
                "corridor_m": self.corridor, "start_zone_m": self.start_zone,
                "progress_m": round(self.progress, 2)}
