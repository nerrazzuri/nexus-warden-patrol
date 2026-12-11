"""3D-D05:四级定位生命周期(只决定**影子**要不要问三维、怎么问;不改生产定位)。

1. **known** 已知位置(已提交、可信):默认,不问三维;
2. **tracking** 连续跟踪:保留 Super-LIO,不问三维;
3. **local** 局部重定位(优先):有候选 / 先验 / 最近可信位姿 → 三维只在它附近筛候选、先验本身当种子;
4. **global** 全局(最后手段):什么都没有时才全图搜。

三维的结果只是 Super-LIO 的候选初值 / Shadow 证据:仍要 Super-LIO 收敛、MapFit、生产核对;不覆盖
权威位姿、不签发许可(worker 回的 ``seed.authoritative`` 永远是 False)。半径、时限是影子用的搜索
范围,不是生产阈值。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

LEVELS = ("known", "tracking", "local", "global")
#: 影子搜索范围(不是生产阈值)
LOCAL_BASE_M = 3.0
LAST_TRUSTED_MAX_AGE_S = 30.0
LAST_TRUSTED_MAX_MOVED_M = 5.0
LOCAL_MAX_M = 10.0


@dataclass(frozen=True)
class Plan:
    level: str
    query_3d: bool
    prior_deg: tuple[float, float, float] | None   # x, y, 航向(度)
    radius_m: float | None
    why: str


def classify(*, committed: bool, tracking: bool,
             candidate: tuple[float, float, float] | None = None,
             last_trusted: tuple[tuple[float, float, float], float, float] | None = None
             ) -> Plan:
    """``candidate`` / ``last_trusted`` 的位姿是 (x, y, 航向弧度);
    ``last_trusted`` = (位姿, 多久前 s, 之后里程走了多远 m)。"""
    if committed and tracking:
        return Plan("tracking", False, None, None, "连续跟踪:保留 Super-LIO,不问三维")
    if committed:
        return Plan("known", False, None, None, "位置已知(已提交):不问三维")
    if candidate is not None and all(math.isfinite(v) for v in candidate):
        x, y, w = candidate
        return Plan("local", True, (x, y, math.degrees(w)), LOCAL_BASE_M,
                    "有候选:局部优先,三维只在候选附近筛")
    if last_trusted is not None:
        (x, y, w), age, moved = last_trusted
        if (math.isfinite(age) and math.isfinite(moved) and 0 <= age <= LAST_TRUSTED_MAX_AGE_S
                and 0 <= moved <= LAST_TRUSTED_MAX_MOVED_M):
            return Plan("local", True, (x, y, math.degrees(w)),
                        min(LOCAL_MAX_M, LOCAL_BASE_M + moved),
                        f"最近可信位姿 {age:.0f} s 前、之后走了 {moved:.1f} m:局部")
    return Plan("global", True, None, None, "没有候选 / 先验 / 新近可信位姿:全局(最后手段)")
