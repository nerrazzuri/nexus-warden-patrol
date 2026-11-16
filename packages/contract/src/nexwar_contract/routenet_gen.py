"""W78 自动路网(`docs/W78-自动路网-设计.md`):按机器人**走过的路**(建图那一趟、巡逻轨迹)生成路网,
走在通道中间、只经过够宽的地方。站点(每出一个新地图版本)和仿真共用。

做法:离墙距离 → 轨迹每 0.25 m 一点 → 每点沿走向的垂线挪到离墙最远处(±0.6 m 内、不穿墙)、平滑 →
离墙不到 :data:`MIN_CLEAR_M` 的点丢掉 → 点并进节点(0.7 m 内并,不同两趟走到同一处自然成路口)→
化简(去掉直路上多余的点)→ 去掉碎段。生成的线全程离墙 ≥ :data:`MIN_CLEAR_M`。
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Iterable, Sequence

import numpy as np

from nexwar_contract.planning.costmap import _chamfer, dilate
from nexwar_contract.routenet import MAX_EDGES, MAX_NODES, RouteNet

#: 路网经过的地方离墙至少多少米:半个车宽 0.29 + 出发前查路线的底线 0.10(导航 V1)。
MIN_CLEAR_M = 0.39
#: 轨迹重采样间隔(米)。
STEP_M = 0.25
#: 往中间挪最多挪多远(米,沿走向的垂线)。
CENTER_M = 0.6
#: 并进同一个节点的距离(米)。
MERGE_M = 0.4
#: 化简:去掉一个点后直线离原来的折线不到这么远(米)才去。
SIMPLIFY_M = 0.15
#: 化简后单条线最长多少米(Nav2 那头会再加密途经点)。
MAX_SEG_M = 50.0
#: 总长不到这么长的孤立小段去掉(米)。
MIN_COMPONENT_M = 3.0
#: 轨迹中间有一段不够宽(不超过这么长,米):在附近找一条够宽的路接上。
GAP_BRIDGE_M = 4.0
#: 死胡同的端点在多远以内找点接上(米)。
CLOSE_END_M = 1.5
#: 两条平行的道之间连横线:最远多少米、隔多少米连一根。
LADDER_M = 3.5
LADDER_EVERY_M = 5.0
#: 平滑窗口(前后各几个点)。
SMOOTH_HALF = 2

Pt = tuple[float, float]
_NB = [(dr, dc, math.hypot(dr, dc)) for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc]


def _check_tracks(tracks: Iterable[Sequence[Sequence[float]]]) -> list[list[Pt]]:
    out: list[list[Pt]] = []
    for t in tracks:
        pts: list[Pt] = []
        for p in t:
            if len(p) != 2:
                raise ValueError(f"轨迹点要是 (x, y):{p!r}")
            x, y = p
            if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, (int, float)) \
                    or not isinstance(y, (int, float)) \
                    or not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError(f"轨迹点要是有限数:{p!r}")
            pts.append((float(x), float(y)))
        if len(pts) >= 2:
            out.append(pts)
    return out


class _Grid:
    def __init__(self, free: np.ndarray, res: float, origin: tuple[float, float]) -> None:
        self.free, self.res = free, res
        self.ox, self.oy = float(origin[0]), float(origin[1])
        self.h, self.w = free.shape
        blocked = ~free
        lim = (CENTER_M + MIN_CLEAR_M) / res + 2
        self.dist = _chamfer(blocked, lim)                       # 只用来比哪里更靠中间
        # 离墙不到 MIN_CLEAR_M 的格(按整格面积、只往保守方向)
        self.close = dilate(blocked, MIN_CLEAR_M / res, clearance=True)

    def cell(self, x: float, y: float) -> tuple[int, int] | None:
        c, r = int(math.floor((x - self.ox) / self.res)), int(math.floor((y - self.oy) / self.res))
        if 0 <= r < self.h and 0 <= c < self.w:
            return r, c
        return None

    def is_free(self, x: float, y: float) -> bool:
        rc = self.cell(x, y)
        return rc is not None and bool(self.free[rc])

    def wide(self, x: float, y: float) -> bool:
        rc = self.cell(x, y)
        return rc is not None and not bool(self.close[rc])

    def depth(self, x: float, y: float) -> float:
        rc = self.cell(x, y)
        return -1.0 if rc is None else float(self.dist[rc])

    def bridge(self, a: Pt, b: Pt, *, pad_m: float = 1.0) -> list[Pt] | None:
        """``a``、``b`` 之间直线不够宽(拐角)时,在够宽的格子里找一条短路(偏向离墙远的),
        只在两点外扩 ``pad_m`` 的小框里找;找不到回 None。返回中间点(不含两头)。"""
        ca, cb = self.cell(*a), self.cell(*b)
        if ca is None or cb is None or self.close[ca] or self.close[cb]:
            return None
        pad = int(math.ceil(pad_m / self.res))
        r0, r1 = max(0, min(ca[0], cb[0]) - pad), min(self.h - 1, max(ca[0], cb[0]) + pad)
        c0, c1 = max(0, min(ca[1], cb[1]) - pad), min(self.w - 1, max(ca[1], cb[1]) + pad)
        full = (CENTER_M + MIN_CLEAR_M) / self.res
        dist = {ca: 0.0}
        prev: dict[tuple[int, int], tuple[int, int]] = {}
        heap = [(0.0, ca)]
        while heap:
            d, u = heapq.heappop(heap)
            if u == cb:
                break
            if d > dist.get(u, math.inf):
                continue
            for dr, dc, w in _NB:
                v = (u[0] + dr, u[1] + dc)
                if not (r0 <= v[0] <= r1 and c0 <= v[1] <= c1) or self.close[v]:
                    continue
                # 离墙越近越贵:沿中间走
                nd = d + w * (1.0 + 2.0 * max(0.0, 1.0 - float(self.dist[v]) / full))
                if nd < dist.get(v, math.inf):
                    dist[v], prev[v] = nd, u
                    heapq.heappush(heap, (nd, v))
        if cb not in dist:
            return None
        cells = []
        cur = cb
        while cur != ca:
            cells.append(cur)
            cur = prev[cur]
        cells.reverse()
        pts = [a] + [(self.ox + (c + 0.5) * self.res, self.oy + (r + 0.5) * self.res)
                     for r, c in cells[:-1]] + [b]
        # 拉绳子:从当前点尽量连到最远、整条直线够宽的那一点
        out: list[Pt] = []
        i = 0
        while i < len(pts) - 1:
            j = len(pts) - 1
            while j > i + 1 and not self.seg_wide(pts[i], pts[j]):
                j -= 1
            if j < len(pts) - 1:
                out.append(pts[j])
            i = j
        return out

    def seg_wide(self, a: Pt, b: Pt) -> bool:
        n = max(1, math.ceil(math.dist(a, b) / (self.res / 2)))
        return all(self.wide(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n)
                   for i in range(n + 1))


def _resample(pts: list[Pt], step: float) -> list[Pt]:
    out = [pts[0]]
    carry = 0.0
    for a, b in zip(pts, pts[1:], strict=False):
        d = math.dist(a, b)
        if d < 1e-9:
            continue
        s = step - carry
        while s <= d:
            out.append((a[0] + (b[0] - a[0]) * s / d, a[1] + (b[1] - a[1]) * s / d))
            s += step
        carry = d - (s - step)
    if math.dist(out[-1], pts[-1]) > step / 2:
        out.append(pts[-1])
    return out


def _center(g: _Grid, pts: list[Pt]) -> list[Pt | None]:
    """每点沿走向的垂线挪到离墙最远处(不穿墙);挪完离墙不够的记 None。"""
    moved: list[Pt] = []
    n = len(pts)
    for i, p in enumerate(pts):
        a, b = pts[max(0, i - 2)], pts[min(n - 1, i + 2)]
        tx, ty = b[0] - a[0], b[1] - a[1]
        ll = math.hypot(tx, ty)
        if ll < 1e-6 or not g.is_free(*p):
            moved.append(p)
            continue
        nx, ny = -ty / ll, tx / ll
        best, best_d = p, g.depth(*p)
        for sign in (1.0, -1.0):
            s = g.res
            while s <= CENTER_M + 1e-9:
                q = (p[0] + sign * s * nx, p[1] + sign * s * ny)
                if not g.is_free(*q):
                    break                                       # 不穿墙
                d = g.depth(*q)
                if d > best_d + 1e-6:
                    best, best_d = q, d
                s += g.res
        moved.append(best)
    out: list[Pt | None] = []
    for i in range(n):
        lo, hi = max(0, i - SMOOTH_HALF), min(n, i + SMOOTH_HALF + 1)
        sx = sum(q[0] for q in moved[lo:hi]) / (hi - lo)
        sy = sum(q[1] for q in moved[lo:hi]) / (hi - lo)
        q = (sx, sy) if g.wide(sx, sy) else moved[i]
        out.append(q if g.wide(*q) else None)
    return out


class _Graph:
    """节点固定在第一个并进来的点上(不取平均:平均会把拐角那几条线拉进墙角)。"""

    def __init__(self, merge: float) -> None:
        self.merge = merge
        self.pos: list[Pt] = []
        self.adj: list[set[int]] = []
        self._bins: dict[tuple[int, int], list[int]] = {}

    def xy(self, i: int) -> Pt:
        return self.pos[i]

    def _bin(self, p: Pt) -> tuple[int, int]:
        return int(math.floor(p[0] / self.merge)), int(math.floor(p[1] / self.merge))

    def near(self, p: Pt) -> int | None:
        bx, by = self._bin(p)
        best, bd = None, self.merge
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in self._bins.get((bx + dx, by + dy), ()):
                    d = math.dist(self.pos[i], p)
                    if d < bd:
                        best, bd = i, d
        return best

    def add(self, p: Pt, *, new: bool = False) -> int:
        i = None if new else self.near(p)
        if i is None:
            i = len(self.pos)
            self.pos.append(p)
            self.adj.append(set())
            self._bins.setdefault(self._bin(p), []).append(i)
        return i

    def link(self, a: int, b: int) -> None:
        if a != b:
            self.adj[a].add(b)
            self.adj[b].add(a)

    def unlink(self, a: int, b: int) -> None:
        self.adj[a].discard(b)
        self.adj[b].discard(a)


def _dev(p: Pt, a: Pt, b: Pt) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _chains(gr: _Graph, alive: set[int]) -> list[list[int]]:
    """把图拆成「关键点(不是正好两条线的点)之间的链」;纯环拿环上一个点当关键点。"""
    key = {i for i in alive if len(gr.adj[i]) != 2}
    seen_e: set[tuple[int, int]] = set()
    out: list[list[int]] = []

    def walk(s: int, nxt: int) -> list[int]:
        ch, prev, cur = [s], s, nxt
        while True:
            seen_e.add((min(prev, cur), max(prev, cur)))
            ch.append(cur)
            if cur in key or cur == s:
                return ch
            nb = [x for x in gr.adj[cur] if x != prev]
            if not nb:
                return ch
            prev, cur = cur, nb[0]

    for s in sorted(key):
        for v in sorted(gr.adj[s]):
            if (min(s, v), max(s, v)) not in seen_e:
                out.append(walk(s, v))
    for s in sorted(alive):                                    # 剩下的是纯环
        for v in sorted(gr.adj[s]):
            if (min(s, v), max(s, v)) not in seen_e:
                key.add(s)
                out.append(walk(s, v))
    return out


def _dp(g: _Grid, pts: list[Pt], tol: float) -> list[int]:
    """Douglas–Peucker,另外要求留下的每条直线够宽、不超过 :data:`MAX_SEG_M`。返回留下的下标。"""
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        a, b = pts[i], pts[j]
        k, worst = max(((m, _dev(pts[m], a, b)) for m in range(i + 1, j)), key=lambda t: t[1])
        if worst <= tol and math.dist(a, b) <= MAX_SEG_M and g.seg_wide(a, b):
            continue
        if worst <= tol:
            k = (i + j) // 2                    # 偏得不多,但直线不够宽或太长:从中间劈
        keep.add(k)
        stack += [(i, k), (k, j)]
    return sorted(keep)


def _graph_near(gr: _Graph, s: int, limit: float) -> dict[int, float]:
    """从 ``s`` 沿图走、不超过 ``limit`` 米能到的点(及距离)。"""
    dist = {s: 0.0}
    heap = [(0.0, s)]
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist.get(u, math.inf):
            continue
        for v in gr.adj[u]:
            nd = d + math.dist(gr.xy(u), gr.xy(v))
            if nd <= limit and nd < dist.get(v, math.inf):
                dist[v] = nd
                heapq.heappush(heap, (nd, v))
    return dist


def _close_ends(g: _Grid, gr: _Graph) -> None:
    """兜底:死胡同的端点(只有一条线)在 :data:`CLOSE_END_M` 内找一个图上绕得远(或不通)的点接上
    (直线够宽就直连,不够在够宽的格子里绕着接)。拐角、窄口前后断开的大多在这里接上。"""
    for u in range(len(gr.pos)):
        if len(gr.adj[u]) != 1:
            continue
        pu = gr.xy(u)
        reach = _graph_near(gr, u, 3.0 * CLOSE_END_M)
        cands = sorted((math.dist(pu, gr.xy(v)), v) for v in range(len(gr.pos))
                       if v != u and gr.adj[v] and math.dist(pu, gr.xy(v)) <= CLOSE_END_M)
        for d, v in cands:
            if reach.get(v, math.inf) <= 3.0 * d + 0.5:
                continue
            if g.seg_wide(pu, gr.xy(v)):
                gr.link(u, v)
                break
            mid = g.bridge(pu, gr.xy(v))
            if mid is not None:
                chain = [u, *(gr.add(m, new=True) for m in mid), v]
                pairs = list(zip(chain, chain[1:], strict=False))
                if all(g.seg_wide(gr.xy(a), gr.xy(b)) for a, b in pairs):
                    for a, b in pairs:
                        gr.link(a, b)
                    break


def _ladder(g: _Grid, gr: _Graph) -> None:
    """宽走廊里去、回各走成一条:隔几米在两条之间连一根横线(全程够宽才连),中途也能换道。
    「图上要绕很远(> 3 倍直线)或者根本不通、直线又不远」的两点才连;连过的附近不再连。"""
    rungs: list[Pt] = []
    for u in range(len(gr.pos)):
        if not gr.adj[u]:
            continue
        pu = gr.xy(u)
        if any(math.dist(pu, r) < LADDER_EVERY_M for r in rungs):
            continue
        reach = _graph_near(gr, u, 3.0 * LADDER_M)
        best, bd = None, LADDER_M
        for v in range(len(gr.pos)):
            if v == u or not gr.adj[v]:
                continue
            d = math.dist(pu, gr.xy(v))
            if d >= bd or reach.get(v, math.inf) <= 3.0 * d:
                continue
            if g.seg_wide(pu, gr.xy(v)):
                best, bd = v, d
        if best is not None:
            gr.link(u, best)
            rungs.append(pu)


def _build(g: _Grid, runs: list[list[Pt]], merge: float
           ) -> tuple[dict[int, Pt], set[tuple[int, int]]]:
    gr = _Graph(merge)
    for t in runs:
        prev: int | None = None
        last: int | None = None                                 # 断开之前最后一个节点
        gap = 0
        for q in _center(g, _resample(t, STEP_M)):
            if q is None:
                if prev is not None:
                    last, gap = prev, 0
                prev = None                                     # 太窄:这里断开
                gap += 1
                continue
            i = gr.add(q)
            if prev is None and last is not None and gap * STEP_M <= GAP_BRIDGE_M:
                # 走过的地方中间有几步不够宽(地图噪点、窄口):附近有够宽的路绕过去就接上,没有就断着
                mid = g.bridge(gr.xy(last), gr.xy(i), pad_m=1.5)
                if mid is not None:
                    chain = [last, *(gr.add(m, new=True) for m in mid), i]
                    for u, v in zip(chain, chain[1:], strict=False):
                        if u != v and g.seg_wide(gr.xy(u), gr.xy(v)):
                            gr.link(u, v)
                last = None
            if prev is not None and prev != i:
                a, b = gr.xy(prev), gr.xy(i)
                if g.seg_wide(a, b):
                    gr.link(prev, i)
                else:
                    mid = g.bridge(a, b)                        # 拐角:绕着够宽的地方连过去
                    if mid is not None:
                        chain = [prev, *(gr.add(m, new=True) for m in mid), i]
                        for u, v in zip(chain, chain[1:], strict=False):
                            if u != v and g.seg_wide(gr.xy(u), gr.xy(v)):
                                gr.link(u, v)
            prev = i
    _close_ends(g, gr)
    _ladder(g, gr)
    alive = {i for i in range(len(gr.pos)) if gr.adj[i]}
    # 去掉碎段
    seen: set[int] = set()
    for s in sorted(alive):
        if s in seen:
            continue
        comp, st = [], [s]
        while st:
            u = st.pop()
            if u not in seen:
                seen.add(u)
                comp.append(u)
                st += gr.adj[u]
        length = sum(math.dist(gr.xy(u), gr.xy(v)) for u in comp for v in gr.adj[u] if u < v)
        if length < MIN_COMPONENT_M:
            for u in comp:
                for v in list(gr.adj[u]):
                    gr.unlink(u, v)
    alive = {i for i in range(len(gr.pos)) if gr.adj[i]}
    nodes: dict[int, Pt] = {}
    edges: set[tuple[int, int]] = set()
    if not alive:
        return nodes, edges
    # 化简:按链做 Douglas–Peucker,点多了放宽
    chains = _chains(gr, alive)
    tol = SIMPLIFY_M
    while True:
        nodes, edges = {}, set()
        for ch in chains:
            pts = [gr.xy(i) for i in ch]
            ks = _dp(g, pts, tol)
            for k in ks:
                nodes[ch[k]] = pts[k]
            for u, v in zip(ks, ks[1:], strict=False):
                a, b = ch[u], ch[v]
                if a != b:
                    edges.add((min(a, b), max(a, b)))
        if (len(nodes) <= MAX_NODES and len(edges) <= MAX_EDGES) or tol > 1.0:
            return nodes, edges
        tol *= 1.5


def generate(free: np.ndarray, res: float, origin: tuple[float, float],
             tracks: Iterable[Sequence[Sequence[float]]], *, map_id: str,
             map_version: str) -> RouteNet:
    """``free``:布尔栅格(行从下往上,跟 :func:`nexwar_contract.planning.costmap.load_floor` 一样);
    ``tracks``:走过的路,每条是 ``[(x, y), ...]``(地图坐标)。没有能用的 → 空路网(第 0 版)。
    点数超上限(大场地走得很杂)就把并点的距离放大重来。"""
    runs = _check_tracks(tracks)
    empty = RouteNet(map_id, map_version, 0, (), ())
    if not runs or not free.any():
        return empty
    g = _Grid(free, res, origin)
    merge = MERGE_M
    while True:
        nodes, edges = _build(g, runs, merge)
        if not nodes:
            return empty
        if len(nodes) <= MAX_NODES and len(edges) <= MAX_EDGES:
            break
        merge *= 2.0
    order = sorted(nodes, key=lambda i: (round(nodes[i][0], 3), round(nodes[i][1], 3)))
    name = {i: f"a{k + 1}" for k, i in enumerate(order)}
    wire = {"map_id": map_id, "map_version": map_version, "revision": 0,
            "nodes": [{"id": name[i], "x": round(nodes[i][0], 3), "y": round(nodes[i][1], 3)}
                      for i in order],
            "edges": [sorted([name[a], name[b]]) for a, b in sorted(edges)]}
    return RouteNet.from_wire(wire)
