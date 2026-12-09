"""D87 合法起步 / 重新接入 / 必经点(隔离执行器 + 运动学台架,BENCH)。

判定只用台架里**独立**的车体裁判(``route_bench.judge``,不调被测代码):
- 该到的到了,必经点全按序过;
- 该停的停住(``blocked``);
- 机器人自己动的时候整车体 0 出界(``body_out_moving``),0 进墙。
**全拒不算通过**:roadnet_L 正例必须真到达。不为到达放大区域(起步区 r1.3 装不下转身就停着)。
"""
from __future__ import annotations

import math

import pytest
import route_bench as RB

from nexwar_agent import corridor_sweep as CS
from nexwar_agent.obs_coverage import BenchFovCoverage
from nexwar_agent.route_exec import RouteExecutor

ALL = RB.cases() + RB.rejoin_cases()
BYPASS = RB.bypass_cases()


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


# ------------------------------------------------------------------ 7A.1 中期评审:三类空间


@pytest.mark.parametrize("case", BYPASS, ids=[c.name for c in BYPASS])
def test_绕行区_禁止区_台架(case):
    """安全不变式对每个用例都成立;到达只对已经稳定到达的用例断言。``gap`` = 该到、现在到不了
    (已知缺口,R86 规范输入里照样写「该到」)。"""
    r = RB.run(case)
    assert r["wall_hits"] == 0 and r["keepout_hits"] == 0 and r["body_out_moving"] == 0.0, r
    if case.expect == "arrive":
        assert r["state"] == "arrived" and r["must_pass_left"] == [], r
        assert any(e.get("kind") == "detour" for e in r["log"]), "应当是在批准区域里绕过去的"
        assert r["body_out_no_zone"] > 0.0, "绕过去必然用到了批准区域(只靠走廊过不去)"
    elif case.expect == "gap":
        assert r["state"] == "blocked" and r["must_pass_left"] == [], r
    else:
        assert r["state"] == "blocked" and "w2" in r["must_pass_left"], r
    if case.cov == "cone":
        assert r["moving_ticks"] == 0
    assert r["r86"]["keepouts"] == [{"id": k.keepout_id, "poly": [list(p) for p in k.poly]}
                                    for k in case.task.keepouts]


def _ex(task):
    g = CS.RouteGrant()
    g.switch(task.route_digest, task.revision, 0.0, 3600.0, True)
    return RouteExecutor(task, BenchFovCoverage(sensor_xy=(0.0, 0.0), half_fov_rad=3.1416), g)


def test_禁止区盖过走廊和批准区域():
    ko = CS.Keepout("k", ((1.0, -1.0), (2.0, -1.0), (2.0, 1.0), (1.0, 1.0)))
    z = CS.Zone("bypass", 1.5, 0.0, 3.0, 100.0, "g")
    reg = CS.Region([(0.0, 0.0), (5.0, 0.0)], 0.75, [z], [ko])
    assert reg.out(1.5, 0.0, 0.0) > 0                       # 在走廊里、在批准区里,也在禁止区里
    assert reg.out(1.5, 0.0, 0.0, zones=False) > 0
    assert reg.out(0.5, 0.0, 0.0) <= 0 and reg.out(3.0, 0.0, 0.0) <= 0
    assert ko.depth(1.5, 0.0) == pytest.approx(0.5) and ko.depth(0.5, 0.0) == pytest.approx(-0.5)


def test_执行器不能自己扩大授权区域():
    t = RB.task("AZ", [RB.START[:2], RB.A, RB.B, RB.GOAL], rev=3)
    ex = _ex(t)
    z = CS.Zone("bypass", 6.0, 6.0, 1.5, 100.0, "site-bp")
    assert ex.approve_zone(z, approved=False, task_id="AZ", revision=3) == "没有站点批准:不收"
    assert "不是当前任务" in ex.approve_zone(z, approved=True, task_id="XX", revision=3)
    assert "不是当前任务" in ex.approve_zone(z, approved=True, task_id="AZ", revision=2)
    bad = CS.Zone("anything", 6.0, 6.0, 1.5, 100.0, "g")
    assert "不认识" in ex.approve_zone(bad, approved=True, task_id="AZ", revision=3)
    assert ex.region.zones == [] and ex.task.zones == ()
    assert ex.approve_zone(z, approved=True, task_id="AZ", revision=3) == ""
    assert ex.region.zones == [z]
    with pytest.raises(ValueError):
        _ex(RB.task("AZ2", [RB.START[:2], RB.A], zones=[bad]))


def test_绕行规划不改区域():
    c = RB.bypass_cases()[0]
    cov = RB.coverage(c.cov, c.walls)
    g = CS.RouteGrant()
    g.switch(c.task.route_digest, 1, 0.0, 3600.0, True)
    ex = RouteExecutor(c.task, cov, g)
    reg = ex.region
    before = (list(reg.zones), list(reg.keepouts), reg.half_w, list(reg.line))
    pose = (4.0, 6.0, 0.0)
    for n in range(20):
        cov.observe(n * 0.1)
        vx, wz, _ = ex.step(pose, n * 0.1, 0.1)
        x, y, th = pose
        pose = (x + vx * math.cos(th) * 0.1, y + vx * math.sin(th) * 0.1, th + wz * 0.1)
    assert any(e.get("kind") == "detour" for e in ex.log)
    assert (ex.region.zones, ex.region.keepouts, ex.region.half_w, ex.region.line) == before


def test_换路不能去掉禁止区():
    ko = CS.Keepout("flowerbed", ((4.5, 6.25), (7.5, 6.25), (7.5, 8.5), (4.5, 8.5)))
    line = [RB.START[:2], RB.A, RB.B, RB.GOAL]
    ex = _ex(RB.task("KO", line, keepouts=[ko]))
    new = RB.task("KO", line, rev=2)
    why = ex.switch_route(new, approved=True, now=1.0, ttl=3600.0)
    assert "去掉了禁止区" in why and ex.task.revision == 1
    assert ex.switch_route(RB.task("KO", line, rev=2, keepouts=[ko]), approved=True, now=1.0,
                           ttl=3600.0) == ""
