"""D62:车体扫掠 + 制动余量几何验证(原型)。

独立几何裁判(本文件里的 ``_oracle``):分离轴法精确判「膨胀后的车体矩形」跟每个占用 / 未知格
有没有重叠,沿同样的「延迟 + 匀减速」轨迹按 1 ms 细采样。**不调用被测的采样代码**。
要求:被测放行的,裁判一个碰撞都找不到(零危险放行)。反方向(被测拦了、裁判说没事)只计数,
是保守代价,不算错。
"""

from __future__ import annotations

import math
import random

import numpy as np
import pytest

from nexwar_agent import sweep as S
from nexwar_contract.footprint import BASE_MARGIN, BODY_LEN, BODY_WID

RES = 0.05


def _grid(w=8.0, h=6.0, boxes=(), unknown=()):
    nx, ny = int(w / RES), int(h / RES)
    occ = np.zeros((ny, nx), bool)
    known = np.ones((ny, nx), bool)
    for x0, y0, x1, y1 in boxes:
        occ[int(y0 / RES):int(math.ceil(y1 / RES)), int(x0 / RES):int(math.ceil(x1 / RES))] = True
    for x0, y0, x1, y1 in unknown:
        r0, r1 = int(y0 / RES), int(math.ceil(y1 / RES))
        known[r0:r1, int(x0 / RES):int(math.ceil(x1 / RES))] = False
    return S.Grid.of(occ, known, RES, (0.0, 0.0))


def _v(g):
    return S.GridSweepValidator(lambda: g)


# ---------------- 五种运动 ----------------

def test_空地前进_放行():
    assert _v(_grid()).check((2.0, 3.0, 0.0), 1.0, 0.0)[0]


def test_零速度_永远放行():
    g = _grid(boxes=[(2.0, 2.0, 3.0, 4.0)])
    assert _v(g).check((2.5, 3.0, 0.0), 0.0, 0.0)[0]


def test_没有栅格_不放行():
    ok, why = S.GridSweepValidator(lambda: None).check((1, 1, 0), 0.3, 0.0)
    assert not ok and "栅格" in why


def test_前方墙_快了刹不住_拦_慢了能停_放行():
    g = _grid(boxes=[(3.2, 0.0, 3.4, 6.0)])         # 车头在 2.0+0.465+0.12 ≈ 2.59,离墙 ~0.6 m
    ok, why = _v(g).check((2.0, 3.0, 0.0), 1.0, 0.0)
    assert not ok and "占用" in why and "制动" in why
    assert _v(g).check((2.0, 3.0, 0.0), 0.2, 0.0)[0]


def test_倒车_身后有墙_拦():
    g = _grid(boxes=[(0.8, 0.0, 1.0, 6.0)])
    assert not _v(g).check((2.0, 3.0, 0.0), -0.8, 0.0)[0]
    assert _v(g).check((2.0, 3.0, 0.0), 0.5, 0.0)[0]


def test_原地转_侧边贴着箱子_车角扫到_拦():
    g = _grid(boxes=[(2.0, 3.5, 2.8, 3.8)])         # 车侧 3.0+0.24+0.12=3.36,箱子在 3.5
    ok, why = _v(g).check((2.4, 3.0, 0.0), 0.0, 1.0, "rotate")
    assert not ok and why.startswith("rotate")
    assert _v(_grid()).check((2.4, 3.0, 0.0), 0.0, 1.0, "rotate")[0]


def test_中心只偏一点_但车体扫到障碍_照样拦():
    """D55 要点:不拿离路中心的偏差代替扫掠。"""
    g = _grid(boxes=[(2.9, 3.33, 3.3, 3.6)])
    assert not _v(g).check((2.0, 3.0, 0.0), 0.6, 0.0)[0]


def test_前方未知_按占用_拦():
    g = _grid(unknown=[(3.0, 2.0, 4.0, 4.0)])
    ok, why = _v(g).check((2.0, 3.0, 0.0), 1.0, 0.0)
    assert not ok and "未知" in why


def test_机身底下未知_算空_能走():
    g = _grid(unknown=[(1.5, 2.7, 2.5, 3.3)])        # 机器人自己站着的那块是盲区
    assert _v(g).check((2.0, 3.0, 0.0), 0.3, 0.0)[0]


def test_侧面盲带未知_往前走不拦_原地转不拦_倒车进后方未知拦():
    # 机器人两侧没看过(盲带),前方看过是空的
    g = _grid(unknown=[(1.0, 1.0, 6.0, 2.6), (1.0, 3.4, 6.0, 5.0), (0.0, 2.6, 1.4, 3.4)])
    v = _v(g)
    assert v.check((2.0, 3.0, 0.0), 0.6, 0.0)[0]
    assert v.check((2.0, 3.0, 0.0), 0.0, 1.0)[0]            # 侧面归原守卫的盲带规则
    ok, why = v.check((2.0, 3.0, 0.0), -0.4, 0.0)
    assert not ok and "未知" in why


def test_机身底下占用_照样拦():
    # 起步已碰到的格不再算;往前开进新的占用格要拦
    g2 = _grid(boxes=[(1.9, 2.95, 2.1, 3.05), (2.6, 2.9, 2.7, 3.1)])
    assert not _v(g2).check((2.0, 3.0, 0.0), 0.6, 0.0)[0]


def test_贴墙站着_能离开_往里不行():
    g = _grid(boxes=[(0.0, 3.3, 8.0, 4.5)])         # 北边一堵厚墙,膨胀后的车头已经碰到
    v = _v(g)
    assert v.check((3.0, 3.0, 0.0), 0.0, 0.0)[0]
    assert v.check((3.0, 3.0, -math.pi / 2), 0.3, 0.0)[0], "背着墙走开"
    assert not v.check((3.0, 3.0, math.pi / 2), 0.3, 0.0)[0], "往墙里走"


def test_出图_拦():
    assert not _v(_grid()).check((7.3, 3.0, 0.0), 1.0, 0.0)[0]


# ---------------- 独立裁判对拍:零危险放行 ----------------

def _rect(x, y, th, hl, hw):
    c, s = math.cos(th), math.sin(th)
    return [(x + c * u - s * v, y + s * u + c * v) for u, v in ((hl, hw), (-hl, hw), (-hl, -hw),
                                                                 (hl, -hw))]


def _sat(a, b):
    for poly in (a, b):
        for k in range(len(poly)):
            p, q = poly[k], poly[(k + 1) % len(poly)]
            nx, ny = q[1] - p[1], p[0] - q[0]
            pa = [nx * x + ny * y for x, y in a]
            pb = [nx * x + ny * y for x, y in b]
            if max(pa) < min(pb) - 1e-9 or max(pb) < min(pa) - 1e-9:
                return False
    return True


def _ahead(pose, vx, corners):
    """格子整个在此刻机身前沿(倒车:后沿)以外。"""
    if vx == 0:
        return False
    c, s_ = math.cos(pose[2]), math.sin(pose[2])
    us = [c * (x - pose[0]) + s_ * (y - pose[1]) for x, y in corners]
    return min(us) > BODY_LEN / 2 if vx > 0 else max(us) < -BODY_LEN / 2


def _oracle(g, pose, vx, wz):
    """独立:1 ms 细采样 + 分离轴精确重叠;占用 / 图外算挡,未知只有整格在行进方向前方才算;
    起步已碰到的格不算。"""
    infl = S.PARAMS["loc_err_m"] + S.PARAMS["margin_m"]
    hl, hw = BODY_LEN / 2 + BASE_MARGIN + infl, BODY_WID / 2 + BASE_MARGIN + infl
    p = dict(S.PARAMS, dt=0.001)
    traj = S.trajectory(pose, vx, wz, p)
    blocked = [(i, j) for i in range(g.occ.shape[0]) for j in range(g.occ.shape[1])
               if g.occ[i, j] or g.unknown[i, j]]

    def cell(i, j):
        x0, y0 = j * RES, i * RES
        return [(x0, y0), (x0 + RES, y0), (x0 + RES, y0 + RES), (x0, y0 + RES)]
    r0 = _rect(*pose, hl, hw)
    already = {c for c in blocked if _sat(r0, cell(*c))}
    for _, x, y, th in traj[1:]:
        r = _rect(x, y, th, hl, hw)
        if not (0 <= min(px for px, _ in r) and max(px for px, _ in r) <= g.occ.shape[1] * RES
                and 0 <= min(py for _, py in r) and max(py for _, py in r) <= g.occ.shape[0] * RES):
            return True
        for c in blocked:
            if c in already:
                continue
            if g.unknown[c] and not _ahead(pose, vx, cell(*c)):
                continue
            if _sat(r, cell(*c)):
                return True
    return False


@pytest.mark.parametrize("seed", range(6))
def test_对拍_被测放行的_独立裁判找不到碰撞(seed):
    rng = random.Random(seed)
    boxes = [(x, y, x + rng.uniform(0.05, 0.4), y + rng.uniform(0.05, 0.4))
             for x, y in ((rng.uniform(0.5, 3.0), rng.uniform(0.5, 3.0)) for _ in range(6))]
    g = _grid(4.0, 4.0, boxes=boxes, unknown=[(3.3, 0.0, 4.0, 1.0)])
    v = _v(g)
    passed = cons = 0
    for _ in range(25):
        pose = (rng.uniform(1.0, 3.0), rng.uniform(1.0, 3.0), rng.uniform(-math.pi, math.pi))
        vx, wz = rng.choice([(rng.uniform(-0.6, 1.0), 0.0), (0.0, rng.uniform(-1.2, 1.2)),
                             (rng.uniform(-0.5, 1.0), rng.uniform(-1.0, 1.0))])
        ok, _ = v.check(pose, vx, wz)
        bad = _oracle(g, pose, vx, wz)
        if ok:
            passed += 1
            assert not bad, (seed, pose, vx, wz)
        elif not bad:
            cons += 1
    assert passed > 0
