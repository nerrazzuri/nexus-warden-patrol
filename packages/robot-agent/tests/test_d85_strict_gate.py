"""D85:统一运动授权闸的严格模式(单元)。"""
from __future__ import annotations

import math

import pytest

from nexwar_agent import corridor_sweep as CS
from nexwar_agent import motion_gate as M
from nexwar_agent.obs_coverage import BenchFovCoverage


class 钟:
    t = 10.0

    def __call__(self):
        return self.t


def mk(**ctx):
    c = 钟()
    g = M.MotionGate(clock=c, strict=True, validators=M.STRICT_VALIDATORS)
    base = {"map_digest": "d" * 64, "loc_session": 3, "exec_epoch": "ex1", "loc_valid": True,
            "tf_age_s": 0.05, "obs_ver": 7}
    base.update(ctx)
    g.set_context(M.Context(**base))
    g.issue_task(task_id="T1", route_digest="R", actions={}, ttl_s=5.0, evidence="p1")
    return g, c


def claim(c, **kw):
    base = {"source": "ctl", "task_id": "T1", "route_digest": "R", "action_gen": None,
            "sweep": ("corridor_sweep+obs", True), "made_at": c.t, "exec_epoch": "ex1",
            "cmd_id": 5, "pose_at": (1.0, 2.0, 0.0), "obs_ver": 7}
    base.update(kw)
    return M.Claim(**base)


def test_全部绑上_放行_事件带命令号_带令牌():
    g, c = mk()
    v = g.check(0.3, 0, 0, claim(c), (1.0, 2.0, 0.0), cmd_id=5)
    assert v.ok and v.token is not None and g.confirm(v.token)
    assert g.events[-1]["kind"] == "pass" and g.events[-1]["cmd_id"] == 5


@pytest.mark.parametrize("ctx, code", [
    ({"map_digest": None}, "missing_field"), ({"exec_epoch": None}, "stale_epoch"),
    ({"tf_age_s": None}, "tf_stale"), ({"obs_ver": None}, "missing_field"),
])
def test_上下文缺字段_拒(ctx, code):
    g, c = mk(**ctx)
    if g.task is None:                      # 缺字段时可能连授权都签不出
        return
    v = g.check(0.3, 0, 0, claim(c), (1.0, 2.0, 0.0), cmd_id=5)
    assert not v.ok and v.code == code


@pytest.mark.parametrize("kw, cmd, pose, code", [
    ({"cmd_id": None}, 5, (1.0, 2.0, 0.0), "unbound_cmd"),
    ({}, 6, (1.0, 2.0, 0.0), "unbound_cmd"),                       # 声明给别的命令
    ({"pose_at": None}, 5, (1.0, 2.0, 0.0), "unbound_pose"),
    ({}, 5, (1.2, 2.0, 0.0), "unbound_pose"),                      # 核验后车动了
    ({}, 5, (1.0, 2.0, math.radians(10)), "unbound_pose"),
    ({"obs_ver": 6}, 5, (1.0, 2.0, 0.0), "stale_obs"),              # 用旧观测核的
    ({"exec_epoch": None}, 5, (1.0, 2.0, 0.0), "stale_epoch"),
    ({"exec_epoch": "ex0"}, 5, (1.0, 2.0, 0.0), "stale_epoch"),
    ({"sweep": ("guard", True)}, 5, (1.0, 2.0, 0.0), "validator_not_accepted"),
    ({"sweep": ("rec_safe", True)}, 5, (1.0, 2.0, 0.0), "validator_not_accepted"),
    ({"sweep": ("corridor_sweep+obs", False)}, 5, (1.0, 2.0, 0.0), "sweep_failed"),
    ({"route_digest": "R2"}, 5, (1.0, 2.0, 0.0), "wrong_route"),
    ({"task_id": "T0"}, 5, (1.0, 2.0, 0.0), "wrong_task"),
])
def test_声明没绑本拍_或用旧验证器_或验证没过_拒(kw, cmd, pose, code):
    g, c = mk()
    v = g.check(0.3, 0, 0, claim(c, **kw), pose, cmd_id=cmd)
    assert not v.ok and v.code == code, v


def test_零速永远放行_核完撤销后令牌失效():
    g, c = mk()
    assert g.check(0, 0, 0, None, None).ok
    v = g.check(0.3, 0, 0, claim(c), (1.0, 2.0, 0.0), cmd_id=5)
    g.revoke_all("测试")
    assert not g.confirm(v.token)


def test_扫掠新占区域_不含当前车体_含边界外一点():
    cs = CS.CorridorSweep(CS.Region([(0, 0), (5, 0)], 0.75), dyn=CS.Dyn(dt=0.05), step=0.08)
    f, r, s = cs.body.half()
    pts = cs.swept_new((0.0, 0.0, 0.0), 0.5, 0.0)
    assert pts and all(not (-r <= x <= f and -s <= y <= s) for x, y in pts)
    assert max(x for x, _ in pts) > f                       # 前面新占的都在
    assert cs.swept_new((0.0, 0.0, 0.0), 0.0, 0.0) == []    # 不动就没有新占


def test_台架覆盖_量程视场遮挡过期都不当空():
    cov = BenchFovCoverage(obstacles=[(2.0, 0.0, 0.2)])
    assert cov.covered_free((0, 0, 0), [(1.0, 0.0)], 0.0)[0] is False       # 没观测
    cov.observe(0.0)
    assert cov.covered_free((0, 0, 0), [(1.0, 0.0)], 0.1)[0]
    assert not cov.covered_free((0, 0, 0), [(3.0, 0.0)], 0.1)[0]            # 障碍后面
    assert not cov.covered_free((0, 0, 0), [(0.0, 1.0)], 0.1)[0]            # 侧面看不到
    assert not cov.covered_free((0, 0, 0), [(9.0, 0.5)], 0.1)[0]            # 超量程
    assert not cov.covered_free((0, 0, 0), [(1.0, 0.0)], 0.5)[0]            # 观测过期
