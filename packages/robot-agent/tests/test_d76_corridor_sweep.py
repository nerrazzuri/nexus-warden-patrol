"""D76:任务走廊 + 完整车体扫掠。独立裁判 = 测试里自己写的 1 ms / 1 cm 细采样(不调被测逻辑)。
任何被放行、裁判却找到车体出区域的 = FAIL。"""
from __future__ import annotations

import math
import random

import pytest

from nexwar_agent.corridor_sweep import (
    Body,
    CorridorSweep,
    MustPass,
    MustPassProgress,
    Region,
    RouteGrant,
    Zone,
    measure,
)

L = [(0.0, 0.0), (6.0, 0.0), (6.0, 6.0)]           # roadnet_L 形状


def judge_exit(region, body, dyn, pose, vx, wz, now):
    """独立裁判:1 ms 积分 + 1 cm 网格车体(含外伸 + 误差 + 余量,按同一定义自己算半尺寸)。"""
    diag = math.hypot(body.length / 2 + body.out_front, body.width / 2 + body.out_side)
    pad = body.pose_err + diag * math.sin(body.yaw_err) + body.margin
    f = body.length / 2 + body.out_front + pad
    r = body.length / 2 + body.out_rear + pad
    s = body.width / 2 + body.out_side + pad

    def inside(px, py):
        d = min(_seg(px, py, a, b) for a, b in zip(region.line, region.line[1:], strict=False))
        if d <= region.half_w + 1e-9:
            return True
        return any(now <= z.until and math.hypot(px - z.cx, py - z.cy) <= z.r + 1e-9
                   for z in region.zones)

    x, y, th = pose
    v, w, t = vx, wz, 0.0
    dt = 0.001
    grid = [(-r + i * 0.01, -s + j * 0.01) for i in range(int((f + r) / 0.01) + 1)
            for j in range(int(2 * s / 0.01) + 1)]
    while True:
        c, sn = math.cos(th), math.sin(th)
        for bx, by in grid[::7]:
            if not inside(x + c * bx - sn * by, y + sn * bx + c * by):
                return True
        if t >= dyn.latency_s and v == 0 and w == 0:
            return False
        if t >= dyn.latency_s:
            v = math.copysign(max(0.0, abs(v) - dyn.decel * dt), v) if v else 0.0
            w = math.copysign(max(0.0, abs(w) - dyn.ang_decel * dt), w) if w else 0.0
        x += v * math.cos(th) * dt
        y += v * math.sin(th) * dt
        th += w * dt
        t += dt


def _seg(px, py, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / L2))
    return math.hypot(px - a[0] - t * dx, py - a[1] - t * dy)


def cs(**kw):
    return CorridorSweep(Region(list(L), zones=kw.pop("zones", [])), **kw)


def test_正例_走廊中间直走():
    assert cs().check((2.0, 0.0, 0.0), 0.5, 0.0, 0.0)[0]


def test_反例_贴边直走_车体扫掠出界_中心线还在里面():
    ok, why = cs().check((2.0, 0.45, 0.0), 0.5, 0.0, 0.0)
    assert not ok and "车体" in why


def test_反例_急弯角点_转着走车角扫出去():
    assert not cs().check((5.7, -0.2, 0.0), 0.8, 0.5, 0.0)[0]


def test_反例_倒车出走廊起点():
    assert not cs().check((0.0, 0.0, 0.0), -0.8, 0.0, 0.0)[0]


def test_起步_没有显式授权的起步区不能出走廊_有了才行_过期又不行():
    pose = (-0.4, 0.0, 0.0)                            # 站在起点后面(车尾在走廊圆头外)
    assert not cs().check(pose, 0.3, 0.0, 0.0)[0]
    z = Zone("start", 0.0, 0.0, 1.2, until=5.0, grant_id="g-start")
    assert cs(zones=[z]).check(pose, 0.3, 0.0, 0.0)[0]
    assert not cs(zones=[z]).check(pose, 0.3, 0.0, 6.0)[0]


def test_外伸腿和上装_让本来能过的变成不能过():
    assert cs().check((2.0, 0.3, 0.0), 0.4, 0.0, 0.0)[0]
    assert not cs(body=Body(out_side=0.15)).check((2.0, 0.3, 0.0), 0.4, 0.0, 0.0)[0]


def test_零速放行():
    assert cs().check((9.0, 9.0, 0.0), 0.0, 0.0, 0.0)[0]


def test_随机对拍_被放行的独立裁判都找不到出界():
    rnd = random.Random(76)
    v = cs()
    passed = checked = 0
    for _ in range(60):
        pose = (rnd.uniform(-0.5, 6.5), rnd.uniform(-0.6, 0.6), rnd.uniform(-math.pi, math.pi))
        vx, wz = rnd.uniform(-0.5, 1.0), rnd.uniform(-1.2, 1.2)
        ok, _ = v.check(pose, vx, wz, 0.0)
        if ok:
            passed += 1
            assert not judge_exit(v.region, v.body, v.dyn, pose, vx, wz, 0.0), (pose, vx, wz)
        checked += 1
    assert passed >= 3, "随机样本里要有放行的,不然对拍没意义"


def test_必经点_按顺序_不因投影跳过_不回退():
    mp = MustPassProgress([MustPass("A", 6.0, 0.0, 0.4), MustPass("B", 6.0, 5.0, 0.4)])
    mp.update(5.0, 0.0, 1.0)
    assert mp.next == 0                                # 投影过了 A 也不算
    mp.update(6.0, 5.0, 2.0)
    assert mp.next == 0                                # 先到 B 不算(顺序)
    mp.update(5.9, 0.1, 3.0)
    assert mp.next == 1
    mp.update(0.0, 0.0, 4.0)
    assert mp.next == 1                                # 不回退
    assert mp.path_why([(5.9, 0.1), (6.0, 6.0)]) != ""          # 重规划只查此刻→终点:漏 B
    assert mp.path_why([(6.0, 1.0), (6.0, 5.0), (6.0, 6.0)]) == ""


def test_换路_要新授权原子替换_旧路线立即作废():
    g = RouteGrant()
    assert g.switch("r1", 1, now=0.0, ttl=5.0, approved=True)
    assert g.valid_for("r1", 1.0)
    assert not g.switch("r2", 2, now=1.0, ttl=5.0, approved=False)
    assert g.valid_for("r1", 1.0)
    assert g.switch("r2", 2, now=1.5, ttl=5.0, approved=True)
    assert not g.valid_for("r1", 1.6) and g.valid_for("r2", 1.6)
    assert not g.switch("r1", 1, now=2.0, ttl=5.0, approved=True)  # 旧版本回不去
    g.revoked = True
    assert not g.valid_for("r2", 2.0)


@pytest.mark.parametrize("traj, body_out", [
    ([(2.0, 0.0, 0.0), (3.0, 0.0, 0.0)], False),
    ([(2.0, 0.6, 0.0), (3.0, 0.6, 0.0)], True),
])
def test_两种口径_中心与车体_有无区域豁免(traj, body_out):
    z = Zone("start", 0.0, 0.0, 1.5, until=1e9, grant_id="g")
    m = measure(traj, Region(list(L), zones=[z]), Body())
    assert m["center_nozones"] == 0.0
    assert (m["body_nozones"] > 0) == body_out
