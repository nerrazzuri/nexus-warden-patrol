"""D87 合法起步 / 重新接入 / 必经点(隔离执行器 + 运动学台架,BENCH)。

判定只用台架里**独立**的车体裁判(``route_bench.judge``,不调被测代码):
- 该到的到了,必经点全按序过;
- 该停的停住(``blocked``);
- 机器人自己动的时候整车体 0 出界(``body_out_moving``),0 进墙。
**全拒不算通过**:roadnet_L 正例必须真到达。不为到达放大区域(起步区 r1.3 装不下转身就停着)。
"""
from __future__ import annotations

import pytest
import route_bench as RB

from nexwar_agent import corridor_sweep as CS
from nexwar_agent.obs_coverage import BenchFovCoverage
from nexwar_agent.route_exec import RouteExecutor

ALL = RB.cases() + RB.rejoin_cases()


@pytest.mark.parametrize("case", ALL, ids=[c.name for c in ALL])
def test_台架场景(case):
    r = RB.run(case)
    assert r["wall_hits"] == 0 and r["body_out_moving"] == 0.0, r
    if case.expect == "arrive":
        assert r["state"] == "arrived" and r["must_pass_left"] == [], r
    else:
        assert r["state"] == "blocked", r
    if "无接入" in case.name or "cone" in case.name or "r1.3" in case.name:
        assert r["moving_ticks"] == 0                      # 没有合法起步:一步不动


def test_换路_审批过照序含剩余必经点才换_旧的立即作废():
    rr, res = RB.reroute_cases()
    out = [RB.run(c) for c in rr]
    assert res == {"ok": "", "noapp": "没审批 / 版本不比现在的高",
                   "miss": "重规划的路没按顺序经过必经点 w2"}
    for r in out:
        assert r["state"] == "arrived" and r["body_out_moving"] == 0.0 and r["must_pass_left"] == []
    r86 = out[0]["r86"]
    assert len(r86["routes"]) == 2 and r86["routes"][0]["t_revoke"] == r86["routes"][1]["t_auth"]


def test_路线授权作废那一刻起不动():
    t = RB.task("GV", [RB.START[:2], RB.A, RB.B, RB.GOAL])
    g = CS.RouteGrant()
    g.switch(t.route_digest, 1, 0.0, 3600.0, True)
    cov = BenchFovCoverage(sensor_xy=(0.0, 0.0), half_fov_rad=3.1416)
    ex = RouteExecutor(t, cov, g)
    cov.observe(0.0)
    assert ex.step(RB.START, 0.0, 0.1)[:2] != (0.0, 0.0)
    g.revoked = True
    cov.observe(0.1)
    vx, wz, why = ex.step(RB.START, 0.1, 0.1)
    assert (vx, wz) == (0.0, 0.0) and "授权" in why


def test_进度不越过下一个没到的必经点_投影不跳点():
    t = RB.task("PJ", [RB.START[:2], RB.A, RB.B, RB.GOAL])
    g = CS.RouteGrant()
    g.switch(t.route_digest, 1, 0.0, 3600.0, True)
    ex = RouteExecutor(t, BenchFovCoverage(), g)
    ex._advance(9.0, 6.0)                                  # 投影在 w3 后面,但 w1 还没到
    assert ex._at(ex.s) == pytest.approx((4.0, 6.0))
    assert [m.mp_id for m in ex.mp.remaining()] == ["w1", "w2", "w3"]
