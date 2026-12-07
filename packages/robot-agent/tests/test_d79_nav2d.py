"""D79:2D 后端接口 + 离线适配(合成扫描 = 代理数据,标 derived;不冒充 M10 实测)。
同一代理自动选 2D 后端 → 起 → 已知位姿核对 → READY;负例拒。"""
from __future__ import annotations

import math

import numpy as np
import pytest
from test_d71_backend_select import CFG2, CFG3, M10, MAP2, MAP3, ob, sel

from nexwar_agent import backend_select as B
from nexwar_agent.nav2d import CAPS_2D, Grid2D, KnownPoseCheck2D, Offline2DBackend, Scan2D

RES = 0.05


def room(w=8.0, h=6.0, inner=True):
    g = np.zeros((int(h / RES), int(w / RES)), dtype=bool)
    g[0, :] = g[-1, :] = True
    g[:, 0] = g[:, -1] = True
    if inner:                                       # 不对称的隔墙 + 柱子:位置唯一
        g[int(2.0 / RES):int(4.0 / RES), int(5.0 / RES)] = True
        g[int(1.0 / RES):int(1.4 / RES), int(2.0 / RES):int(2.4 / RES)] = True
    return Grid2D(g, RES, (0.0, 0.0))


def corridor():
    g = np.zeros((int(2.0 / RES), int(20.0 / RES)), dtype=bool)
    g[0, :] = g[-1, :] = True                       # 两面平行长墙,两头在量程外
    return Grid2D(g, RES, (0.0, 0.0))


def cast(grid, pose, n=360, rmax=8.0, seq=1):
    x, y, th = pose
    rs = []
    for k in range(n):
        a = -math.pi + k * 2 * math.pi / n
        r = 0.0
        while r < rmax:
            r += RES / 2
            px, py = x + r * math.cos(th + a), y + r * math.sin(th + a)
            i, j = int(py / RES), int(px / RES)
            if not (0 <= i < grid.occ.shape[0] and 0 <= j < grid.occ.shape[1]):
                r = math.inf
                break
            if grid.occ[i, j]:
                break
        rs.append(r if r < rmax else math.inf)
    return Scan2D(stamp=float(seq), frame_id="laser", angle_min=-math.pi,
                  angle_increment=2 * math.pi / n, range_min=0.1, range_max=rmax,
                  ranges=tuple(rs), seq=seq, identity="derived")


TRUE = (3.0, 3.0, 0.3)


def backend(grid=None):
    return Offline2DBackend(KnownPoseCheck2D(grid or room()))


def test_能力声明_没有高度证据_只看扫描平面():
    c = backend().capabilities()
    assert c == CAPS_2D and c["height_evidence"] is False and "glass" in c["blind"]


def test_同一代理自动选2D后端_已知位姿核对过了才READY_证据没有高度():
    s = sel(CFG2, CFG3)
    d = s.evaluate([ob(M10)], MAP2, 100.0)
    assert d.state == B.START_BACKEND and d.backend == "nav2d"
    be = backend()
    be.start(MAP2, d.gen)
    assert s.backend_started(be.name, d.gen).state == B.VERIFY_LOCALIZATION
    be.seed((TRUE[0] + 0.2, TRUE[1] - 0.15, TRUE[2] + math.radians(5)))
    ev = be.on_scan(cast(room(), TRUE), 100.1)
    assert ev is not None and ev.height_m is None and ev.input_identity == "derived"
    assert math.hypot(be.pose[0] - TRUE[0], be.pose[1] - TRUE[1]) <= 0.1
    assert s.localization_verified(ev).state == B.READY
    # 选上 ≠ 运动许可:D71 测试已钉;这里只到 READY


def test_先验错得远_对不上_不交证据():
    be = backend()
    be.start(MAP2, 1)
    be.seed((6.5, 1.0, 2.0))
    assert be.on_scan(cast(room(), TRUE), 1.0) is None and "对不上" in be.why


def test_长走廊_沿走廊方向歧义_拒():
    g = corridor()
    be = backend(g)
    be.start(MAP2, 1)
    be.seed((10.0, 1.0, 0.0))
    assert be.on_scan(cast(g, (10.0, 1.0, 0.0), rmax=4.0), 1.0) is None and "歧义" in be.why


def test_扫描点太少_拒():
    be = backend()
    be.start(MAP2, 1)
    be.seed(TRUE)
    s = cast(room(), TRUE, n=30)
    assert be.on_scan(s, 1.0) is None and "太少" in be.why


def test_旧帧重复帧_不交证据():
    be = backend()
    be.start(MAP2, 1)
    be.seed(TRUE)
    assert be.on_scan(cast(room(), TRUE, seq=5), 1.0) is not None
    assert be.on_scan(cast(room(), TRUE, seq=5), 1.1) is None
    assert be.on_scan(cast(room(), TRUE, seq=4), 1.2) is None


def test_没先验不核_人工位姿只当先验要重新核():
    be = backend()
    be.start(MAP2, 1)
    assert be.on_scan(cast(room(), TRUE), 1.0) is None
    be.seed(TRUE)
    assert be.pose is None


@pytest.mark.parametrize("m", [MAP3])
def test_3D地图配M10_选择器就拦了_不起2D后端(m):
    assert sel(CFG2, CFG3).evaluate([ob(M10)], m, 100.0).state == B.BLOCKED


def test_2D证据带了高度_选择器拒():
    s = sel(CFG2)
    d = s.evaluate([ob(M10)], MAP2, 100.0)
    be = backend()
    be.start(MAP2, d.gen)
    s.backend_started(be.name, d.gen)
    be.seed(TRUE)
    ev = be.on_scan(cast(room(), TRUE), 100.1)
    import dataclasses
    assert s.localization_verified(dataclasses.replace(ev, height_m=0.3)).state == B.BLOCKED


def test_重启后旧一代的证据不认():
    s = sel(CFG2)
    d = s.evaluate([ob(M10)], MAP2, 100.0)
    be = backend()
    be.start(MAP2, d.gen)
    s.backend_started(be.name, d.gen)
    be.seed(TRUE)
    ev = be.on_scan(cast(room(), TRUE), 100.1)
    import dataclasses
    s.localization_verified(dataclasses.replace(ev, gen=d.gen - 1))
    assert s.state != B.READY and s.ignored_late == 1
