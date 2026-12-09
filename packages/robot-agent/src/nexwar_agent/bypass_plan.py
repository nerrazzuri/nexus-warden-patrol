"""D87(7A.1 中期评审后):批准绕行区里的局部规划 —— 位姿(x, y, 朝向)格上的运动基元 A*。

- 只在「走廊 ∪ 没过期的批准区域 − 禁止区」里找(用执行器同一个 :class:`Region`),**不改区域**;
- 车体按 D76 同一个带余量的矩形(边界采样),每个基元沿途核两次:每个采样点在区域里,而且
  ``known_free``(调用方决定未知怎么算:三态覆盖 → 未知算能走、只避开看见的障碍;否则未知算不能走;
  当前车体 B0 占的格除外:那是车自己);
- 基元:前进直线 / 圆弧(曲率 0、±1、±2 /m,0.2 m 一段),任务允许时原地转 ±22.5°、直线倒车;
- 目标:沿线进度 ≥ ``s_goal``、离线 ≤ 0.1 m、朝向跟线方向差 ≤ 22.5°;到了就回到沿线跟随。
- **滚动**:到不了目标时(比如未知算不能走),回到「能走的地方里进度最大」的那个位姿的路(进度要比
  起点多 ≥ 0.2 m),走到那里看清了再规划;
- 区域 / 已知空闲先按 0.05 m 格算一遍(格心离区域边界 ≥ 半格对角线才算在里面,只对规划偏保守)。

规划只是**挑路**:执行时每拍照样过执行器的两道核验(整车体扫掠在区域里 + 新扫的地方被观测证明是空的),
过不去就停、下一拍重规划。BENCH:开环按基元执行,真机跟踪误差没建模。
"""
from __future__ import annotations

import heapq
import math
from collections.abc import Callable
from dataclasses import dataclass

Pose = tuple[float, float, float]


@dataclass(frozen=True)
class Prim:
    kind: str          # forward / reverse / rotate
    vx: float          # 执行时的线速度(m/s,带符号)
    wz: float          # 执行时的角速度(rad/s)
    dur: float         # 执行时长(s)


def _body_edge(half: tuple[float, float, float], step: float = 0.1) -> list[tuple[float, float]]:
    f, r, s = half
    nx, ny = max(1, math.ceil((f + r) / step)), max(1, math.ceil(2 * s / step))
    pts = []
    for i in range(nx + 1):
        x = -r + (f + r) * i / nx
        pts += [(x, -s), (x, s)]
    for j in range(1, ny):
        y = -s + 2 * s * j / ny
        pts += [(-r, y), (f, y)]
    return pts


def _arc(p: Pose, d: float, k: float) -> Pose:
    x, y, th = p
    if abs(k) < 1e-9:
        return x + d * math.cos(th), y + d * math.sin(th), th
    th2 = th + d * k
    return (x + (math.sin(th2) - math.sin(th)) / k, y - (math.cos(th2) - math.cos(th)) / k, th2)


def plan(start: Pose, *, half: tuple[float, float, float], region_out: Callable[[float, float],
         float], known_free: Callable[[float, float], bool],
         progress: Callable[[float, float], tuple[float, float, float]], s_goal: float,
         actions: frozenset[str], bounds: tuple[float, float, float, float],
         v: float = 0.3, w: float = 0.6, step: float = 0.2, res: float = 0.1, nth: int = 16,
         max_expand: int = 4000, min_gain: float = 0.2, inflate: float = 0.0
         ) -> list[tuple[Prim, Pose]] | None:
    """回 [(基元, 基元终点位姿)];找不到(连往前 ``min_gain`` 的路都没有)→ None。
    ``progress(x, y)`` → (进度, 离线, 线方向)。``inflate``:计划速度下的停车距离。
    执行时每拍核验扫的是
    「车体沿停车轨迹」,只往运动方向伸长 —— 所以前进基元把车体轮廓**往前**延长这么多,倒车往后,
    侧面不加(四周都加会把窄处堵死)。"""
    edge = _body_edge(half, 0.12)
    edge_f = _body_edge((half[0] + inflate, half[1], half[2]), 0.12)
    edge_r = _body_edge((half[0], half[1] + inflate, half[2]), 0.12)
    c0, s0 = math.cos(start[2]), math.sin(start[2])
    f, r, sd = half
    g_res = 0.05
    gx0, gx1, gy0, gy1 = bounds
    gnx, gny = int((gx1 - gx0) / g_res) + 1, int((gy1 - gy0) / g_res) + 1
    half_diag = g_res * math.sqrt(0.5)

    def in_b0(px: float, py: float) -> bool:
        dx, dy = px - start[0], py - start[1]
        lx, ly = c0 * dx + s0 * dy, -s0 * dx + c0 * dy
        return -r <= lx <= f and -sd <= ly <= sd

    grid: dict[tuple[int, int], bool] = {}

    def cell_ok(i: int, j: int) -> bool:
        k_ = (i, j)
        if k_ not in grid:
            if not (0 <= i < gnx and 0 <= j < gny):
                grid[k_] = False
            else:
                cx, cy = gx0 + i * g_res, gy0 + j * g_res
                grid[k_] = (region_out(cx, cy) <= -half_diag
                            and (in_b0(cx, cy) or known_free(cx, cy)))
        return grid[k_]

    cache: dict[tuple, bool] = {}

    def pose_ok(p: Pose, kind: str = "") -> bool:
        key = (round(p[0] / 0.02), round(p[1] / 0.02), round(p[2] / 0.02), kind)
        if key in cache:
            return cache[key]
        c, s = math.cos(p[2]), math.sin(p[2])
        good = True
        for bx, by in (edge_f if kind == "forward" else edge_r if kind == "reverse" else edge):
            if not cell_ok(round((p[0] + c * bx - s * by - gx0) / g_res),
                           round((p[1] + s * bx + c * by - gy0) / g_res)):
                good = False
                break
        cache[key] = good
        return good

    prims: list[tuple[Prim, Callable[[Pose, float], Pose], int]] = []
    if "forward" in actions:
        for k in (0.0, 1.0, -1.0, 2.0, -2.0):
            prims.append((Prim("forward", v, v * k, step / v),
                          lambda p, f_, k=k: _arc(p, step * f_, k), 2))
    if "reverse" in actions:
        prims.append((Prim("reverse", -v, 0.0, step / v),
                      lambda p, f_: _arc(p, -step * f_, 0.0), 2))
    if "rotate" in actions:
        da = math.pi / 8
        for sgn in (1.0, -1.0):
            prims.append((Prim("rotate", 0.0, sgn * w, da / w),
                          lambda p, f_, sgn=sgn: (p[0], p[1], p[2] + sgn * da * f_), 2))

    def key(p: Pose) -> tuple[int, int, int]:
        return (round(p[0] / res), round(p[1] / res),
                round(math.remainder(p[2], math.tau) / (math.tau / nth)) % nth)

    def goal(p: Pose) -> bool:
        s_, d_, th_ = progress(p[0], p[1])
        return (s_ >= s_goal and d_ <= 0.1
                and abs(math.remainder(p[2] - th_, math.tau)) <= math.pi / 8 + 1e-6)

    def h(p: Pose) -> float:
        return max(0.0, s_goal - progress(p[0], p[1])[0])

    cost_of = {"forward": 1.0, "reverse": 2.5, "rotate": 0.6}
    k0 = key(start)
    best = {k0: 0.0}
    parent: dict[tuple[int, int, int], tuple[tuple[int, int, int], Prim, Pose] | None] = {k0: None}
    poses = {k0: start}
    pq = [(h(start), 0.0, k0)]
    n = 0
    s_start = progress(start[0], start[1])[0]
    far_k, far_key = None, None

    def back(kc: tuple[int, int, int]) -> list[tuple[Prim, Pose]]:
        out = []
        while parent[kc] is not None:
            kp, pr, pe = parent[kc]
            out.append((pr, pe))
            kc = kp
        return out[::-1]

    while pq and n < max_expand:
        _, g, kc = heapq.heappop(pq)
        if g > best[kc] + 1e-9:
            continue
        p = poses[kc]
        if goal(p) and kc != k0:
            return back(kc)
        s_p, d_p, _ = progress(p[0], p[1])
        fk = (round(s_p, 1), -round(d_p, 1), -g)
        if kc != k0 and (far_key is None or fk > far_key):
            far_k, far_key = kc, fk
        n += 1
        for pr, fn, ns in prims:
            ok = True
            for i in range(0, ns + 1):
                if not pose_ok(fn(p, i / ns), pr.kind):
                    ok = False
                    break
            if not ok:
                continue
            q = fn(p, 1.0)
            kq = key(q)
            gq = g + step * cost_of[pr.kind] + (0.05 if pr.wz else 0.0)
            if gq < best.get(kq, math.inf) - 1e-9:
                best[kq], poses[kq], parent[kq] = gq, q, (kc, pr, q)
                heapq.heappush(pq, (gq + h(q), gq, kq))
    if far_k is not None and far_key[0] >= s_start + min_gain:
        return back(far_k)                     # 滚动:先到能证明的地方里进度最大的位姿
    return None
