"""W78 自动路网(`docs/W78-自动路网-设计.md`):按机器人走过的路、在通道中间生成路网。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from nexwar_contract.routenet import route
from nexwar_contract.routenet_gen import MIN_CLEAR_M, generate

RES = 0.05


def _grid(w_m: float, h_m: float):
    """全是墙的场地;``free[row, col]`` 行从下往上,左下角在 (0, 0)。"""
    return np.zeros((round(h_m / RES), round(w_m / RES)), dtype=bool)


def _open(free, x0, y0, x1, y1):
    """把 [x0, x1] × [y0, y1] 挖成能走的。"""
    free[round(y0 / RES):round(y1 / RES), round(x0 / RES):round(x1 / RES)] = True


def _walk(pts, step=0.5):
    out = []
    for a, b in zip(pts, pts[1:], strict=False):
        n = max(1, math.ceil(math.dist(a, b) / step))
        out += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n)]
    return out + [pts[-1]]


def _gen(free, tracks):
    return generate(free, RES, (0.0, 0.0), tracks, map_id="m", map_version="v1")


def _clear_ok(free, net):
    """每条线每 2.5 cm 一点,离墙(不能走的格)都 ≥ MIN_CLEAR_M。"""
    ys, xs = np.nonzero(~free)
    wall = np.stack([(xs + 0.5) * RES, (ys + 0.5) * RES], axis=1)
    by = {n.id: n for n in net.nodes}
    worst = math.inf
    for a, b in net.edges:
        pa, pb = by[a], by[b]
        k = max(1, math.ceil(math.dist((pa.x, pa.y), (pb.x, pb.y)) / 0.025))
        for i in range(k + 1):
            p = np.array([pa.x + (pb.x - pa.x) * i / k, pa.y + (pb.y - pa.y) * i / k])
            d = np.min(np.hypot(*(wall - p).T)) - RES / 2
            worst = min(worst, d)
    return worst


def _comps(net):
    adj = {n.id: set() for n in net.nodes}
    for a, b in net.edges:
        adj[a].add(b)
        adj[b].add(a)
    seen, n = set(), 0
    for s in adj:
        if s in seen:
            continue
        n += 1
        st = [s]
        while st:
            u = st.pop()
            if u not in seen:
                seen.add(u)
                st += adj[u]
    return n


def _L():
    """1.2 m 宽的 L 形走廊:横的 y∈[1, 2.2]、x∈[1, 9];竖的 x∈[7.8, 9]、y∈[1, 9]。
    中线 y=1.6、x=8.4。"""
    free = _grid(10, 10)
    _open(free, 1.0, 1.0, 9.0, 2.2)
    _open(free, 7.8, 1.0, 9.0, 9.0)
    return free


def test_没有走过的路_不生成():
    net = _gen(_L(), [])
    assert not net.nodes and not net.edges


def test_L形_贴着一边走的_挪到通道中间_连成一条():
    free = _L()
    walk = _walk([(1.5, 1.35), (8.15, 1.35), (8.15, 8.5)])   # 偏中线 0.25 m
    net = _gen(free, [walk])
    assert net.nodes and _comps(net) == 1
    for n in net.nodes:
        if 7.8 <= n.x <= 9.0 and 1.0 <= n.y <= 2.2:
            continue                                # 拐角那一块:走对角也行,离墙够就好(下面查)
        off = abs(n.y - 1.6) if n.x < 7.8 else abs(n.x - 8.4)
        assert off < 0.12, (n, off)
    assert _clear_ok(free, net) >= MIN_CLEAR_M - 1e-6
    via = route(net, (1.6, 1.6), (8.4, 8.4))
    assert via, "沿路网走"


def test_两趟一左一右_并成同一条():
    free = _grid(12, 4)
    _open(free, 1.0, 1.0, 11.0, 2.2)
    a = _walk([(1.5, 1.35), (10.5, 1.35)])
    b = _walk([(10.5, 1.85), (1.5, 1.85)])
    net = _gen(free, [a, b])
    deg = {n.id: 0 for n in net.nodes}
    for u, v in net.edges:
        deg[u] += 1
        deg[v] += 1
    assert _comps(net) == 1 and max(deg.values()) <= 2, "一条,不是两条平行的"
    assert all(abs(n.y - 1.6) < 0.12 for n in net.nodes)


def test_直路_化简成很少几个点():
    free = _grid(32, 4)
    _open(free, 1.0, 1.0, 31.0, 2.2)
    net = _gen(free, [_walk([(1.5, 1.6), (30.5, 1.6)])])
    assert len(net.nodes) <= 3 and _comps(net) == 1
    assert net.length_m() > 27.0


def test_T字路口_有一个三岔的点():
    free = _grid(12, 10)
    _open(free, 1.0, 1.0, 11.0, 2.2)          # 横:中线 y = 1.6
    _open(free, 5.4, 1.0, 6.6, 9.0)           # 竖:中线 x = 6.0
    net = _gen(free, [_walk([(1.5, 1.6), (10.5, 1.6)]),
                      _walk([(6.0, 8.5), (6.0, 1.6)])])
    deg = {n.id: 0 for n in net.nodes}
    for u, v in net.edges:
        deg[u] += 1
        deg[v] += 1
    hub = [n for n in net.nodes if deg[n.id] >= 3]
    assert len(hub) == 1 and math.dist((hub[0].x, hub[0].y), (6.0, 1.6)) < 0.4
    assert _comps(net) == 1


def test_太窄的一段不进路网():
    """中间 2 m 只有 0.7 m 宽(不到 2 × 0.39):路网在那里断开,不经过。"""
    free = _grid(14, 4)
    _open(free, 1.0, 1.0, 5.0, 2.2)
    _open(free, 5.0, 1.25, 7.0, 1.95)
    _open(free, 7.0, 1.0, 13.0, 2.2)
    net = _gen(free, [_walk([(1.5, 1.6), (12.5, 1.6)])])
    assert net.nodes
    assert not any(5.0 < n.x < 7.0 for n in net.nodes)
    by = {n.id: n for n in net.nodes}
    for a, b in net.edges:
        lo, hi = sorted((by[a].x, by[b].x))
        assert not (lo < 6.0 < hi), "没有线跨过窄段"
    assert _clear_ok(free, net) >= MIN_CLEAR_M - 1e-6


def test_碎的一小段去掉():
    free = _grid(14, 8)
    _open(free, 1.0, 1.0, 13.0, 2.2)
    _open(free, 1.0, 5.0, 3.0, 6.2)            # 一个小房间,只走了 1.5 m
    net = _gen(free, [_walk([(1.5, 1.6), (12.5, 1.6)]), _walk([(1.4, 5.6), (2.6, 5.6)])])
    assert all(n.y < 3.0 for n in net.nodes)


def test_绕来绕去的长路_点数不超上限():
    free = _grid(60, 60)
    _open(free, 1.0, 1.0, 59.0, 59.0)
    rng = np.random.default_rng(3)
    pts = [(30.0, 30.0)]
    for _ in range(3000):                       # 随机游走,约 3 km
        x, y = pts[-1]
        a = rng.uniform(0, 2 * math.pi)
        pts.append((min(57.0, max(3.0, x + math.cos(a))), min(57.0, max(3.0, y + math.sin(a)))))
    net = _gen(free, [pts])
    assert 0 < len(net.nodes) <= 500 and len(net.edges) <= 1000


@pytest.mark.parametrize("bad", [[(1.0,)], [("x", 1.0)], [(math.nan, 1.0)]])
def test_轨迹写错就拒(bad):
    with pytest.raises(ValueError):
        _gen(_L(), [bad])
