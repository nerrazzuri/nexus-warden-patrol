"""定位实施 Phase 6(评审 P5-I1):安全余量接上空间证据(近场量的两侧、前后空距)。

生产那一份必须有空间证据:没有、过期、不是有限数一律拒签;前后空距扣掉纵向的位置、地图、感知误差和
车头余量才跟停车距离比,前进、后退各算各的;转向按停车期间多转的角 × 力臂、横向放得下反解上限。"""

from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
import pytest

from nexwar_agent import safety_margin as SM
from nexwar_agent.motion_permit import ErrorBound, MotionArbiter, PermitIssuer

M = ("estate-1", "7")
B = ErrorBound("calibrated", 0.1, 0.02, applicable=True)


def _已标定(**kw):
    v = {"swept_half_width_m": 0.3, "heading_lever_m": 0.5, "map_error_m": 0.05,
         "perception_error_m": 0.05, "stop_latency_s": 0.2, "brake_decel_mps2": 1.5,
         "max_speed_mps": 1.0, "max_yaw_rate_rps": 1.0, "front_margin_m": 0.1,
         "yaw_decel_rps2": 2.0}
    v.update(kw)
    return SM.MarginModel({k: SM.Param(x, True, "测试") for k, x in v.items()})


def _空(side=1.0, front=3.0, back=3.0, at=10.0):
    return SM.Space(side_m=side, front_m=front, back_m=back, at=at, body_half_m=0.25)


def test_生产那一份必须有空间证据_生产代码里没有关掉的():
    # (测试环境的 PRODUCTION_MARGIN 被 conftest 换成了替身:按源码和类的默认值查)
    assert SM.MarginModel({}).require_space
    text = Path(SM.__file__).read_text(encoding="utf-8")
    assert re.search(r"^PRODUCTION_MARGIN = MarginModel\(\{k: Param\(\) for k in PARAMS\}\)$",
                     text, re.M)
    src = Path(SM.__file__).resolve().parent
    for f in src.rglob("*.py"):
        assert not re.search(r"require_space\s*=\s*False", f.read_text(encoding="utf-8")), f


def test_参数都标定了_没有空间证据_也不签():
    m = _已标定()
    assert "没有空间证据" in m.caps(B, space=None, now=10.0).why


@pytest.mark.parametrize("sp,now,want", [
    (_空(at=9.0), 10.0, "过期"),
    (_空(at=10.5), 10.0, "过期"),                      # 量的时刻在未来:钟不对
    (_空(front=math.inf), 10.0, "有限"),
    (_空(side=math.nan), 10.0, "有限"),
    (_空(back=-0.1), 10.0, "有限"),
])
def test_空间证据过期_或者不是有限数_不签(sp, now, want):
    assert want in _已标定().caps(B, space=sp, now=now).why


def test_两侧放不下_不签():
    # 要:扫掠半宽 0.3 + 位置 0.1 + 朝向 sin(0.02)·0.5 + 地图 0.05 + 感知 0.05 ≈ 0.51;
    # 可用:机身半宽 0.25 + 一侧 0.2 = 0.45
    assert "横向余量不够" in _已标定().caps(B, space=_空(side=0.2), now=10.0).why


def test_前方空距扣掉纵向误差和车头余量_前进后退各算各的():
    m = _已标定()
    long_err = 0.1 + 0.05 + 0.05 + 0.1
    c = m.caps(B, space=_空(front=long_err, back=3.0), now=10.0)
    assert not c.why and c.speed_mps == 0.0, "前面的空只够误差:不许往前"
    assert c.reverse_mps > 0.5, "后面空着:可以退"
    c = m.caps(B, space=_空(front=long_err + 0.5, back=3.0), now=10.0)
    assert m.stop_distance_m(c.speed_mps) == pytest.approx(0.5, abs=1e-6)


def test_转向_侧面窄_停车多转的角乘力臂放不下_转向上限压低():
    m = _已标定()
    wide = m.caps(B, space=_空(side=2.0), now=10.0)
    tight = m.caps(B, space=_空(side=0.32), now=10.0)
    assert wide.yaw_rate_rps == 1.0 and 0 < tight.yaw_rate_rps < 1.0
    room = 0.25 + 0.32 - m.lateral_m(0.1, 0.0)
    ang = 0.02 + m.stop_angle_rad(tight.yaw_rate_rps)
    assert math.sin(ang) * 0.5 <= room + 1e-6


def test_许可带后退上限_仲裁器后退按它查():
    from nexwar_contract.hal import VelocityCommand
    c = [10.0]
    arb = MotionArbiter(lambda: c[0])

    class 定位:
        why, latched, session, map_ref, sigma_xy, sigma_yaw = "", "", 1, M, 0.1, 0.02

        def why_not(self, odom_ok):
            return ""

        def degraded(self, odom_ok):
            return ""

    class 界:
        def bound(self, a, odom_ok):
            return B
    iss = PermitIssuer(定位(), arb, lambda: c[0], bounds=界(), margin=_已标定(),
                       space=lambda: _空(front=3.0, back=0.4, at=c[0]))
    arb.switch(1)
    assert iss.tick(True) == ""
    p = arb.permit
    assert p.max_reverse_mps is not None and p.max_reverse_mps < p.max_speed_mps

    def cmd(vx):
        return VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=vx, vy=0.0, wz=0.0,
                               origin="nav", session=1)
    assert arb.check(cmd(0.8), M) == ("", "")
    assert arb.check(cmd(-0.8), M)[0] == "permit_speed"


def test_降级时不进窄道_不接新任务():
    c = [10.0]
    arb = MotionArbiter(lambda: c[0])
    st = {"deg": ""}

    class 定位:
        why, latched, session, map_ref, sigma_xy, sigma_yaw = "", "", 1, M, 0.1, 0.02

        def why_not(self, odom_ok):
            return ""

        def degraded(self, odom_ok):
            return st["deg"]

    class 界:
        def bound(self, a, odom_ok):
            return B
    iss = PermitIssuer(定位(), arb, lambda: c[0], bounds=界(), margin=_已标定(),
                       space=lambda: _空(side=0.35, at=c[0]), degraded_mps=0.3)
    arb.switch(1)
    assert iss.tick(True) == "" and iss.new_task_why(True) == ""
    st["deg"] = "在拿里程推算"
    assert "不进窄道" in iss.tick(True)
    assert "不接新任务" in iss.new_task_why(True) or "不进窄道" in iss.new_task_why(True)


def test_近场栅格量空距_两侧前后_扣掉采集后挪过的距离():
    from nexwar_agent.obstacles import ObstacleView, _Frame
    t = [100.0]
    v = ObstacleView(monotonic=lambda: t[0])
    n, res = 40, 0.1                                     # 4 m × 4 m,机器人在中间
    occ = np.zeros((n, n), dtype=np.uint8)
    c = (np.arange(n) - n / 2 + 0.5) * res
    occ[np.argmin(abs(c - 1.25)), np.argmin(abs(c - 0.0))] = 1   # 前方 1.25 m
    occ[np.argmin(abs(c - 0.05)), np.argmin(abs(c - 0.75))] = 1  # 左边 0.75 m
    v.frames.appendleft(_Frame(at=100.0, pose=(0.0, 0.0, 0.0), occ=occ.ravel(),
                               known=np.ones(n * n, dtype=np.uint8), size=n, res=res))
    v.note_odom(0.0, 0.0, 0.0)
    side, front, back, at = v.space(0.4, 0.15)
    assert side == pytest.approx(0.75 - 0.15, abs=0.06)
    assert front == pytest.approx(1.25 - 0.4, abs=0.06)
    assert back == pytest.approx(2.0 - 0.4, abs=0.01), "后面没有挡:按栅格边沿"
    v.note_odom(0.3, 0.0, 0.0)                           # 采集以后往前挪了 0.3 m
    side2, front2, _, _ = v.space(0.4, 0.15)
    assert front2 == pytest.approx(front - 0.3, abs=1e-6) and side2 == pytest.approx(side - 0.3)
    t[0] += 5.0
    assert v.space(0.4, 0.15) is None, "帧不新鲜:没有空间证据"


@pytest.mark.parametrize("band", ["legacy", "sealed", "strict"])
def test_看不见的格子按挡算_跟守卫的盲带规矩无关(band):
    """真机缺省 legacy(盲带当没人)是守卫降速放行的取舍;空间证据只认看得见的空。"""
    from nexwar_agent.obstacles import ObstacleView, _Frame
    t = [100.0]
    v = ObstacleView(monotonic=lambda: t[0], band_policy=band)
    n, res = 40, 0.1
    c = (np.arange(n) - n / 2 + 0.5) * res
    known = np.ones((n, n), dtype=np.uint8)
    rows = np.abs(c) <= 0.4
    known[np.ix_(rows, np.abs(c) > 0.15)] = 0            # 机身两侧盲带看不见
    v.frames.appendleft(_Frame(at=100.0, pose=(0.0, 0.0, 0.0),
                               occ=np.zeros(n * n, dtype=np.uint8), known=known.ravel(),
                               size=n, res=res))
    v.note_odom(0.0, 0.0, 0.0)
    side, front, back, _ = v.space(0.4, 0.15)
    assert side < 0.06, "盲带看不见:两侧没有空"
    assert front == pytest.approx(2.0 - 0.4, abs=0.01)
    v.frames[0] = _Frame(at=100.0, pose=(0.0, 0.0, 0.0), occ=np.zeros(n * n, dtype=np.uint8),
                         known=None, size=n, res=res)
    assert v.space(0.4, 0.15)[:3] == (0.0, 0.0, 0.0)
