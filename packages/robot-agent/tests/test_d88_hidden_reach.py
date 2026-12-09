"""D88 候选 H(隔离)合成自检:SYN,不是物理检出能力。正例和保守拒绝都报;未知放行 = FAIL。

独立裁判在 ``h_world.judge``(连续几何,不调被测代码)。批量矩阵见 ``tools/d88_h_selftest.py``。
"""
from __future__ import annotations

import numpy as np
import pytest
from h_world import GRID, NEED, Box, World, body_cells, run, sweep

from nexwar_agent import hidden_reach as H

P = H.HParams(v_h=0.75, lat_sense_s=0.0, lat_cmd_s=0.1, ttl_s=30.0, gap_s=0.3, pose_jump_m=0.2,
              pose_err_m=0.05)
BAND = (0.0, 0.6)
POSE = (3.0, 2.5, 0.0)


def _h(p=P, bands=(BAND,)):
    return H.HiddenReach(GRID, p, list(bands))


def _obs(i, t, free, *, occ=None, session=1, epoch="e1", t_rx=None, band=BAND, mp="m"):
    occ = np.zeros(GRID.shape, bool) if occ is None else occ
    return H.Obs(f"o{i}", "lidar", epoch, band, t, t if t_rx is None else t_rx, free, occ, mp,
                 session)


ALL = np.ones(GRID.shape, bool)
NONE = np.zeros(GRID.shape, bool)


def _ok_now(h, t):
    return h.check(body_cells(POSE), sweep(POSE, 0.3, 0.0, 0.1), t, NEED)


def test_edt_精确():
    m = np.zeros((7, 9), bool)
    m[3, 4] = True
    d = H.edt(m)
    assert d[3, 4] == 0 and d[3, 7] == 3 and d[0, 0] == pytest.approx(5.0)
    assert np.isinf(H.edt(np.zeros((3, 3), bool))).all()


def test_参数不给_一律BLOCKED_不自己拍数():
    h = _h(H.HParams())
    assert h.observe(_obs(0, 0.0, ALL)) == "blocked"
    assert _ok_now(h, 0.0).code == "blocked"


def test_全看见是空_能走_零速永远允许():
    h = _h()
    h.observe(_obs(0, 0.0, ALL))
    assert _ok_now(h, 0.05).ok
    assert h.check(body_cells(POSE), [], 0.05, NEED).ok


def test_B0死区修好_任何移动都有要查的新格_蠕行也查():
    sw = sweep(POSE, 0.02, 0.0, 0.1)
    assert any((m & ~body_cells(POSE)).any() for m, _ in sw)    # 扫掠轮廓 = 车体 + INFL + 半格
    h = _h()
    free = ALL.copy()
    i, j = GRID.ij(POSE[0] + 0.45, POSE[1])                    # 紧挨车头一格没看见
    free[i, j] = False
    h.observe(_obs(0, 0.0, free))
    v = h.check(body_cells(POSE), sw, 0.05, NEED)
    assert not v.ok and v.code in ("unobserved", "hidden_reachable")


def test_二维平面_车体高度范围一律UNKNOWN_不拿适用域声明冒充():
    h = _h(bands=((0.3, 0.3),))
    h.observe(_obs(0, 0.0, ALL, band=(0.3, 0.3)))
    v = _ok_now(h, 0.05)
    assert not v.ok and v.code == "out_of_plane"


@pytest.mark.parametrize("bad", ["rollback", "gap", "epoch", "session", "map", "jump"])
def test_作废事件_证据全废_回冷启动(bad):
    h = _h()
    h.observe(_obs(0, 1.0, ALL))
    assert _ok_now(h, 1.05).ok
    kw = {"rollback": {"t_rx": 0.5}, "gap": {"t_rx": 2.0}, "epoch": {"epoch": "e2"},
          "session": {"session": 2}, "map": {"mp": "m2"}}.get(bad)
    if bad == "jump":
        h.pose_event(0.5)
    else:
        t = kw.pop("t_rx", 1.1)
        h.observe(_obs(1, t, NONE, t_rx=t, **kw))
    assert any(e["kind"] == "cold" and e["why"] != "init" for e in h.events)
    assert not _ok_now(h, 2.1).ok


def test_小跳变在预算内_不作废():
    h = _h()
    h.observe(_obs(0, 1.0, ALL))
    h.pose_event(0.1)
    assert _ok_now(h, 1.05).ok


def test_旧会话的观测不用_同一帧重复引用不续期():
    h = _h()
    h.observe(_obs(0, 0.0, ALL, session=2))
    assert h.observe(_obs(1, 0.1, ALL, session=1)) == "旧会话的观测:不用"
    h2 = _h()
    o = _obs(0, 0.0, ALL)
    h2.observe(o)
    assert h2.observe(o) == "重复引用:不续期"
    assert not h2.check(body_cells(POSE), sweep(POSE, 0.3, 0.0, 0.1), 40.0, NEED).ok


def test_TTL只是附加失效门_过期就拒():
    h = _h(H.HParams(**{**P.__dict__, "ttl_s": 1.0, "v_h": 0.0001}))
    h.observe(_obs(0, 0.0, ALL))
    assert _ok_now(h, 0.5).ok
    v = _ok_now(h, 1.5)
    assert not v.ok and v.code == "hidden_reachable"


def test_晚到的帧只加占用_不拿旧证据减可达域():
    h = _h()
    h.observe(_obs(0, 1.0, NONE))
    assert h.observe(_obs(1, 0.5, ALL, t_rx=1.05)) == "晚到:只加占用"
    assert not _ok_now(h, 1.1).ok


def test_时戳不可信时按接收时刻倒推():
    h = _h(H.HParams(**{**P.__dict__, "lat_sense_s": 0.5}))
    h.observe(_obs(0, 1.0, ALL, t_rx=1.0))                   # 自称 1.0 采集,1.0 收到
    assert h.t == pytest.approx(0.5)


def test_速度整形只用同一个判据():
    h = _h()
    free = ALL.copy()
    i, j = GRID.ij(POSE[0] + 1.3, POSE[1])
    free[i - 2:i + 3, j:j + 3] = False                        # 前方 1.3 m 处有一块没看见
    h.observe(_obs(0, 0.0, free))
    opts = [(v, sweep(POSE, v, 0.0, 0.1)) for v in (1.0, 0.6, 0.3, 0.15)]
    v, verd = H.shape(h, body_cells(POSE), opts, 0.05, NEED)
    assert 0 < v < 1.0 and verd.ok
    for vv, sw in opts:
        if vv > v:
            assert not h.check(body_cells(POSE), sw, 0.05, NEED).ok


# ------------------------------------------------------------ 合成场景(独立裁判)

def test_ring360_遮挡后冒出_vtrue不超过vh_零危险且能走_严格版S有危险():
    tot_h = tot_s = pass_h = 0
    for aim in (0.0, 0.4):
        for trig in (3.0, 3.6):
            r = run(World(v_true=0.75, aim=aim, trigger_x=trig), "H", v_h=0.75)
            s = run(World(v_true=0.75, aim=aim, trigger_x=trig), "S")
            tot_h += r["danger"]
            pass_h += r["pass"]
            tot_s += s["danger"]
    assert tot_h == 0 and pass_h > 0
    assert tot_s > 0                                          # 只看此刻不够


def test_vtrue超过vh_证明不成立_裁判看得见危险():
    r = run(World(v_true=3.0, aim=0.0, trigger_x=3.0), "H", v_h=0.75)
    assert r["danger"] > 0                                    # 前提的边界,不是通过


def test_时延_时戳不可信不补偿有危险_按时延上界补偿归零():
    w = dict(v_true=0.75, aim=0.0, trigger_x=3.0, lat=1.0, stamp_ok=False)
    assert run(World(**w), "H", lat_sense=0.0)["danger"] > 0
    assert run(World(**w), "H", lat_sense=1.0)["danger"] == 0


def test_cone2_无解_一步不放_保留阻塞():
    r = run(World(sensor="cone2"), "H")
    assert r["pass"] == 0 and r["danger"] == 0


def test_低矮障碍_二维全拒_三维看见停住_严格版二维会撞():
    low = [Box(6.0, 1.7, 6.3, 2.3, z=(0.0, 0.1))]
    kw = dict(intruder=False, pillars=[], low=low)
    r2 = run(World(dim="2d", **kw), "H")
    assert r2["pass"] == 0 and r2["codes"] == {"out_of_plane": r2["eval"]}
    r3 = run(World(dim="3d", **kw), "H")
    assert r3["pass"] > 0 and r3["danger"] == 0 and r3["x_end"] < 6.0
    assert run(World(dim="2d", **kw), "S")["danger"] > 0


def test_原地转_旁边有人_拒_人走远了可以转():
    near = World(intruder=True, pillars=[], hide=(1.0, 2.55), trigger_x=99)
    r = run(near, "H", wz=0.8, ticks=30)
    assert r["danger"] == 0 and r["pass"] == 0
    far = World(intruder=True, pillars=[], hide=(1.0, 3.8), trigger_x=99)
    assert run(far, "H", wz=0.8, ticks=30)["pass"] > 0
    assert run(World(sensor="cone2", pillars=[], intruder=False), "H", wz=0.8,
               ticks=30)["pass"] == 0
