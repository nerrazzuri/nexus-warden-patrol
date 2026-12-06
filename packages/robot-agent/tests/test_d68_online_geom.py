"""D68 在线高程几何隔离原型:状态语义、因果、作废、能力判断层。合成点云;真包 smoke 见
``tools/d68_replay_smoke.py``。"""
from __future__ import annotations

import math

import numpy as np
import pytest

from nexwar_agent import geom3d as G
from nexwar_agent import geom3d_online as O

PROF = O.Profile("test-only", step_m=0.10, slope_deg=20.0, rough_m=0.05, provisional=True)
Q0 = (0.0, 0.0, 0.0, 1.0)


def _ground(z=-0.5, box=None, span=3.0, step=0.05):
    xs = np.arange(-span, span, step)
    g = np.array([(x, y, z) for x in xs for y in xs])
    if box is not None:                                 # (x0, x1, y0, y1, 高)
        x0, x1, y0, y1, hb = box
        m = (g[:, 0] >= x0) & (g[:, 0] < x1) & (g[:, 1] >= y0) & (g[:, 1] < y1)
        g[m, 2] = z + hb
    return g


def _add(e, t, pts, pos=(0.0, 0.0, 0.5), q=Q0, sess=1, mref=("m", "1"), fid="odom"):
    return e.add(t=t, frame_id=fid, pos=pos, quat=q, pts=pts, loc_session=sess, map_ref=mref)


def test_平地_已观测_高度对_没有档案一律UNKNOWN():
    e = O.OnlineElevation()
    f = _add(e, 1.0, _ground())
    assert f is not None and f.frame_id == "odom" and f.loc_session == 1
    assert f.source.startswith("online:") and f.proxy
    c = f.cell(1.0, 1.0)
    assert f.state[c] == G.OBSERVED and f.height[c] == pytest.approx(0.0, abs=1e-6)
    assert O.judge(f, 1.0, 1.0, None) == O.UNKNOWN          # 没有能力档案:不给结论
    assert O.judge(f, 1.0, 1.0, PROF) == O.TRAVERSABLE


def test_台阶_档案下判不能走_没观测的格子UNKNOWN_没有UPPER_BOUND():
    e = O.OnlineElevation()
    f = _add(e, 1.0, _ground(box=(1.0, 2.0, -0.5, 0.5, 0.3)))
    assert O.judge(f, 1.0, 0.0, PROF) == O.NON_TRAVERSABLE   # 台阶边上落差 0.3
    assert O.judge(f, -3.9, -3.9, PROF) == O.UNKNOWN          # 出了点云范围:没观测
    assert not (f.state == G.UPPER_BOUND).any()               # 本原型不产上界(如实)


def test_头顶以上的点不当地面():
    e = O.OnlineElevation(ceiling_m=0.5)
    pts = np.vstack([_ground(), [[1.0, 1.0, 1.5]] * 10])      # 门框:比雷达高 1.5 m
    f = _add(e, 1.0, pts)
    assert f.height[f.cell(1.0, 1.0)] == pytest.approx(0.0, abs=1e-6)


def test_因果_帧时刻倒退或重复_丢():
    e = O.OnlineElevation()
    assert _add(e, 2.0, _ground()) is not None
    assert _add(e, 2.0, _ground()) is None and _add(e, 1.5, _ground()) is None
    assert e.stats["dropped_old"] == 2


def test_定位跳变_整张清空_这一帧不出():
    e = O.OnlineElevation(jump_m=0.5)
    _add(e, 1.0, _ground())
    assert _add(e, 1.1, _ground(), pos=(2.0, 0.0, 0.5)) is None
    assert e.stats["invalidated_jump"] == 1 and e._cells == {}
    f = _add(e, 1.2, _ground(), pos=(2.05, 0.0, 0.5))          # 之后照常重新累积
    assert f is not None


def test_转角跳变也作废():
    e = O.OnlineElevation(jump_deg=15.0)
    _add(e, 1.0, _ground())
    a = math.radians(40) / 2
    assert _add(e, 1.1, _ground(), q=(0.0, 0.0, math.sin(a), math.cos(a))) is None


@pytest.mark.parametrize("kw", [{"sess": 2}, {"mref": ("m", "2")}])
def test_换会话或换图_旧累积作废(kw):
    e = O.OnlineElevation()
    _add(e, 1.0, _ground(box=(1.0, 2.0, -0.5, 0.5, 0.3)))
    f = _add(e, 1.1, np.zeros((0, 3)), **kw)
    assert e.stats["invalidated_session"] == 1
    assert not (f.state == G.OBSERVED).any()


def test_参考系不对_拒():
    e = O.OnlineElevation(frame_id="odom")
    assert _add(e, 1.0, _ground(), fid="map") is None and e.stats["rejected_frame"] == 1


def test_出窗口的旧格子_掉出去():
    e = O.OnlineElevation(window_s=1.0)
    _add(e, 1.0, _ground(span=1.0))
    f = _add(e, 3.0, np.zeros((0, 3)))
    assert not (f.state == G.OBSERVED).any()


def test_跟D59存放_换会话作废_过期不给():
    e = O.OnlineElevation(ttl_s=1.0)
    s = G.GeomStore()
    s.set_localization(1, ("m", "1"))
    f = _add(e, 10.0, _ground())
    assert s.put(f) and s.get(10.5) is f and s.get(11.5) is None
    s.set_localization(2, ("m", "1"))
    assert s.get(10.5) is None


def test_档案必须标暂定_judge不会把不确定判成能走():
    assert PROF.provisional
    e = O.OnlineElevation(min_pts=1000)                      # 点不够:全没观测
    f = _add(e, 1.0, _ground())
    assert O.judge(f, 1.0, 1.0, PROF) == O.UNKNOWN
