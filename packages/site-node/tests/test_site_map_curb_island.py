"""用户 11-29「必须要把路沿都画清楚」:路沿线加深加粗;被路沿整圈围住的绿化岛整块画成灰
(以前岛里面是透明的「未知」,只剩一圈淡灰,看不出是个岛)。只管显示,导航栅格不动。"""

from __future__ import annotations

import numpy as np
from test_site_map_seen_erase import META, _gray_rows
from test_site_map_view import _pgm, _png_ga

from nexwar_site import map_preview as mp

FREE, OCC, UNKNOWN = 1, 0, 2
N = 160                                               # 8 m × 8 m,0.05 m 一格


def _场地(gap: int = 0, inside: int = UNKNOWN):
    """一片地面,中间一个 2 m × 3 m 的岛(行 50–109、列 60–99,里面 ``inside``),外面一圈路沿
    (落在地面上);``gap``:路沿上边开一个多少格宽的口(机器人没扫到的那段)。"""
    g = np.full((N, N), FREE, np.uint8)
    g[52:108, 62:98] = inside
    g[80, 80] = OCC                                   # 岛上一棵树
    curb = np.zeros(g.shape, bool)
    curb[50:110, 60:100] = True
    curb[52:108, 62:98] = False
    if gap:
        curb[50:52, 80 - gap // 2:80 + gap // 2] = False
    return g, curb


def _preview(g, curb):
    png, info = mp.render(_pgm(g), META, curb=curb)
    return _gray_rows(png), info


def _plan(g, curb):
    png, s = mp.render_plan(mp.grid_ranks(_pgm(g), META), curb=curb)
    return _png_ga(png), s


def test_路沿线加深加粗_墙照样是黑的():
    g, curb = _场地()
    rows, info = _preview(g, curb)
    assert info["curb"] is True
    assert mp.CURB_GRAY < 150 and rows[50, 70] == mp.CURB_GRAY
    assert rows[49, 70] == mp.CURB_GRAY, "往外加了一格(原来一格宽的线缩图后几乎看不见)"
    assert rows[47, 70] == 254, "只加一格,再外面还是地面"
    assert rows[80, 80] == 0, "树(墙)照样黑"


def test_路沿整圈围住的岛_预览和平面图上都整块画灰():
    g, curb = _场地()
    rows, _ = _preview(g, curb)
    assert rows[70, 75] == mp.ISLAND_GRAY and rows[100, 90] == mp.ISLAND_GRAY
    assert rows[30, 30] == 254, "岛外面的地面不动"
    px, s = _plan(g, curb)
    on = px[70 * s + s // 2, 75 * s + s // 2]
    assert on[1] == 255 and abs(int(on[0]) - mp.ISLAND_GRAY) <= 2, on
    off = px[30 * s + s // 2, 30 * s + s // 2]
    assert tuple(off) == (255, 255), off


def test_路沿缺一小段_两米以内照样算岛():
    g, curb = _场地(gap=30)                           # 1.5 m 的口
    rows, _ = _preview(g, curb)
    assert rows[70, 75] == mp.ISLAND_GRAY


def test_路沿缺一大段_不算岛_里面照旧是没建图():
    g = np.full((N, N), FREE, np.uint8)
    g[32:128, 32:128] = UNKNOWN                       # 4.8 m 见方
    curb = np.zeros(g.shape, bool)
    curb[30:130, 30:130] = True
    curb[32:128, 32:128] = False
    curb[30:32, 50:110] = False                       # 上边开一个 3 m 的口
    rows, _ = _preview(g, curb)
    assert rows[80, 80] == 205, "围不住的不填(填了就是瞎画)"
    curb[30:32, 50:110] = True                        # 补上就是岛
    rows, _ = _preview(g, curb)
    assert rows[80, 80] == mp.ISLAND_GRAY


def test_窄岛_一米宽也照样填_补缝不把岛吃掉():
    g = np.full((N, N), FREE, np.uint8)
    g[52:108, 72:88] = UNKNOWN                        # 0.8 m 宽
    curb = np.zeros(g.shape, bool)
    curb[50:110, 70:90] = True
    curb[52:108, 72:88] = False
    rows, _ = _preview(g, curb)
    assert rows[80, 80] == mp.ISLAND_GRAY


def test_路沿围住的一片地面不算岛_停车场照旧是白的():
    g, curb = _场地(inside=FREE)
    rows, _ = _preview(g, curb)
    assert rows[70, 75] == 254


def test_没有路沿就没有岛_老图照旧():
    g, _ = _场地()
    rows, info = _preview(g, None)
    assert "curb" not in info and rows[70, 75] == 205
