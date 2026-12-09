"""D85(第 7A.1 阶段):扫掠区域的**独立观测覆盖**核验接口 + 一个**只给台架用**的覆盖模型。

D85 严格模式下一拍非零速度要两样都过:D76 车体扫掠在授权区域里,**而且**扫掠新占的地方
(``S \\ B0``)每一点都被**当前**观测证明是空的。没观测到 = 不放行(未知不当空)。

:class:`BenchFovCoverage` 是台架上**明确声明**的可见覆盖模型(一个前向扇形雷达:量程、视场、
被障碍挡住的看不见),障碍是台架世界里摆的。它**不是**生产观测,也不是 D1 Max 的真实传感器配置,
只用来在台架 ODD 里构造合法正例(指令 7A.1 §8)。生产观测接口要等 D88 / R76 / R83。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol


class Coverage(Protocol):
    version: int

    def covered_free(self, pose: tuple[float, float, float],
                     pts: Sequence[tuple[float, float]], now: float) -> tuple[bool, str]: ...


@dataclass
class BenchFovCoverage:
    """台架覆盖模型(BENCH ONLY)。``obstacles`` = 圆 (x, y, r);``version`` 每次观测更新加一。"""
    sensor_xy: tuple[float, float] = (0.30, 0.0)     # 机身系
    range_m: float = 5.0
    half_fov_rad: float = math.radians(70.0)
    obstacles: list[tuple[float, float, float]] = field(default_factory=list)
    version: int = 0
    max_age_s: float = 0.3
    observed_at: float | None = None

    def observe(self, now: float) -> int:
        """台架每拍「看一眼」:观测版本加一、记时刻。"""
        self.version += 1
        self.observed_at = now
        return self.version

    def covered_free(self, pose: tuple[float, float, float],
                     pts: Sequence[tuple[float, float]], now: float) -> tuple[bool, str]:
        if self.observed_at is None or now - self.observed_at > self.max_age_s:
            return False, "观测太旧或没有"
        c, s = math.cos(pose[2]), math.sin(pose[2])
        sx = pose[0] + c * self.sensor_xy[0] - s * self.sensor_xy[1]
        sy = pose[1] + s * self.sensor_xy[0] + c * self.sensor_xy[1]
        for (x, y) in pts:
            dx, dy = x - sx, y - sy
            d = math.hypot(dx, dy)
            if d > self.range_m:
                return False, f"({x:.2f}, {y:.2f}) 超出量程:未知"
            if abs(math.remainder(math.atan2(dy, dx) - pose[2], math.tau)) > self.half_fov_rad:
                return False, f"({x:.2f}, {y:.2f}) 不在视场里:未知"
            for (ox, oy, r) in self.obstacles:
                if math.hypot(x - ox, y - oy) <= r:
                    return False, f"({x:.2f}, {y:.2f}) 有障碍"
                if _seg_hits(sx, sy, x, y, ox, oy, r):
                    return False, f"({x:.2f}, {y:.2f}) 被障碍挡住:未知"
        return True, ""

    def cell_state(self, pose: tuple[float, float, float], pt: tuple[float, float],
                   now: float) -> str:
        """规划用的三态:``free`` / ``occ``(看见了障碍)/
        ``unknown``(视场外、量程外、被挡、观测旧)。"""
        ok, why = self.covered_free(pose, [pt], now)
        if ok:
            return "free"
        return "occ" if why.endswith("有障碍") else "unknown"


def _seg_hits(ax: float, ay: float, bx: float, by: float, ox: float, oy: float, r: float) -> bool:
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((ox - ax) * dx + (oy - ay) * dy) / L2))
    return math.hypot(ax + t * dx - ox, ay + t * dy - oy) <= r
