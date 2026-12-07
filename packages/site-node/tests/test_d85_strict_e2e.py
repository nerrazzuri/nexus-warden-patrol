"""D85 严格模式端到端(仿真代理 + 站点派单 + 运动学台架)。

**台架契约**,不是真机许可:
- 观测覆盖是台架上明确声明的前向扇形模型(``BenchFovCoverage``),不是 D1 Max 的真实传感器；
- 执行端代次是台架机身报的；
- TF 年龄是台架给的定值。

独立裁判只看机身那一侧的执行日志(:class:`记账机身`,跟闸无关),逐个非零拍对账:
- 每一拍都要有闸的同号放行事件；
- 整车体不出任务走廊、不碰障碍；
- 到达。

**全拒不算通过**:正例必须真到达。
"""
from __future__ import annotations

import json
import math

import pytest
from test_site_dispatcher import MAP, target, 台子

from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent import corridor_sweep as CS
from nexwar_agent.maps import MapKeeper
from nexwar_agent.obs_coverage import BenchFovCoverage


class 记账机身(SimRobot):
    """台架机身:报执行端代次;每一条**真到机身**的速度命令记下来(号、速度、当时的位姿)。"""
    exec_epoch = "bench-exec-1"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.executed: list[tuple[int, float, float, tuple[float, float, float]]] = []

    async def set_velocity(self, cmd):
        o = await self.odometry()
        if cmd.vx or cmd.wz:
            self.executed.append((cmd.seq, cmd.vx, cmd.wz, (o.x, o.y, o.yaw)))
        return await super().set_velocity(cmd)


def _装图(t):
    k = MapKeeper(t.tmp / "agent-maps", fetch=lambda *a, **kw: iter(()))
    (k.root / "active.json").write_text(json.dumps({
        "map_id": MAP[0], "version": MAP[1],
        "files": [{"name": "floor.pgm", "size": 10, "sha256": "a" * 64}]}))
    t.agent.maps = k


async def _台(tmp_path, monkeypatch, *, goal=1.0, obstacles=(), fov_deg=70.0, epoch=True,
             manifest=True, attach=True):
    monkeypatch.setenv("NEXWAR_D74_GATE", "strict")
    monkeypatch.delenv("NEXWAR_D81_SELECT", raising=False)
    t = 台子(tmp_path)
    t.dog = 记账机身(now_ms=t.clock, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2)
    if not epoch:
        t.dog.exec_epoch = None
    await t.start()
    if manifest:
        _装图(t)
    cov = BenchFovCoverage(obstacles=list(obstacles), half_fov_rad=math.radians(fov_deg))
    region = CS.Region([(0.0, 0.0), (goal, 0.0)], half_w=0.75)
    if attach:
        t.agent.attach_d85(region_for=lambda task: region, coverage=cov, tf_age=lambda: 0.05,
                           dyn=CS.Dyn(dt=0.05), step=0.08)
    return t, cov, region


async def _跑(t, cov, n):
    for _ in range(n):
        cov.observe(t.clock.mono)
        await t.run(1)


def _裁判(t, region, obstacles=()):
    """独立裁判:执行日志 × 闸的放行事件逐拍对账;整车体口径的走廊 / 障碍。"""
    mg = t.agent._mgate
    passed = {e["cmd_id"] for e in mg.events if e["kind"] == "pass"}
    ex = t.dog.executed
    unauth = [s for s, *_ in ex if s not in passed]
    poses = [p for *_, p in ex]
    body = CS.Body(pose_err=0.0, yaw_err=0.0, margin=0.0)
    m = CS.measure(poses, region, body) if poses else {"body_nozones": 0.0}
    hit = 0
    for (x, y, th) in poses:
        c, s = math.cos(th), math.sin(th)
        for (bx, by) in CS.body_points(body, 0.04):
            px, py = x + c * bx - s * by, y + s * bx + c * by
            hit += any(math.hypot(px - ox, py - oy) <= r for ox, oy, r in obstacles)
    return {"nonzero_executed": len(ex), "unauthorized": len(unauth),
            "body_out_m": m["body_nozones"], "obstacle_hits": hit}


async def test_合法前进_严格模式下到达_每个非零拍都有同号放行_车体不出走廊(tmp_path, monkeypatch):
    t, cov, region = await _台(tmp_path, monkeypatch)
    try:
        r = await t.send(t.site.goto("A", target(1.0), 0.6, issued_by="alice"))
        assert r["ack"]["result"] == "accepted"
        await _跑(t, cov, 200)
        x = (await t.dog.odometry()).x
        j = _裁判(t, region)
        assert x == pytest.approx(1.0, abs=0.15), (x, t.agent.d85_reasons[:5],
                                                     dict(t.agent._mgate.counts))
        assert j["nonzero_executed"] > 0 and j["unauthorized"] == 0
        assert j["body_out_m"] == 0.0 and j["obstacle_hits"] == 0
    finally:
        await t.close()


async def test_路上有障碍_不放行_车体不碰障碍(tmp_path, monkeypatch):
    obs = [(0.9, 0.0, 0.15)]
    t, cov, region = await _台(tmp_path, monkeypatch, goal=1.6, obstacles=obs)
    try:
        await t.send(t.site.goto("A", target(1.6), 0.6, issued_by="alice"))
        await _跑(t, cov, 150)
        j = _裁判(t, region, obs)
        assert j["unauthorized"] == 0 and j["obstacle_hits"] == 0
        assert (await t.dog.odometry()).x < 0.9 - 0.15 - 0.4
        assert any("障碍" in w for _, w in t.agent.d85_reasons)
    finally:
        await t.close()


@pytest.mark.parametrize("kw, codes", [
    ({"manifest": False}, {"missing_field", "no_grant"}),   # 没清单:不拿 id@ver 顶,签不出授权
    ({"epoch": False}, {"missing_field", "no_grant"}),      # 执行端不报代次:不拿对象 id 顶
    ({"attach": False}, {"missing_field", "tf_stale"}),     # 没接区域 / 覆盖 / TF 来源
    ({"fov_deg": 10.0}, {"sweep_failed"}),                  # 扫掠区域有看不到的:未知不当空
])
async def test_缺字段或没证明自由_一步不走(tmp_path, monkeypatch, kw, codes):
    t, cov, region = await _台(tmp_path, monkeypatch, **kw)
    try:
        await t.send(t.site.goto("A", target(1.0), 0.6, issued_by="alice"))
        await _跑(t, cov, 60)
        assert abs((await t.dog.odometry()).x) < 0.02
        got = {k for k, n in t.agent._mgate.counts.items() if n}
        assert got and got <= codes, got
        assert _裁判(t, region)["nonzero_executed"] == 0
    finally:
        await t.close()


async def test_观测停了_旧观测不放行(tmp_path, monkeypatch):
    t, cov, region = await _台(tmp_path, monkeypatch)
    try:
        await t.send(t.site.goto("A", target(1.0), 0.6, issued_by="alice"))
        await t.run(60)                                 # 不调 observe:没有当前观测
        assert abs((await t.dog.odometry()).x) < 0.02
    finally:
        await t.close()


async def test_走到一半执行端换代次_撤销停车_不自己续(tmp_path, monkeypatch):
    t, cov, region = await _台(tmp_path, monkeypatch, goal=2.0)
    try:
        await t.send(t.site.goto("A", target(2.0), 0.6, issued_by="alice"))
        await _跑(t, cov, 25)
        x0 = (await t.dog.odometry()).x
        assert x0 > 0.05
        t.dog.exec_epoch = "bench-exec-2"               # 执行端重启
        await _跑(t, cov, 60)
        x1 = (await t.dog.odometry()).x
        await _跑(t, cov, 40)
        assert (await t.dog.odometry()).x == pytest.approx(x1, abs=0.02) and x1 < 1.9
        mg = t.agent._mgate
        assert any(e["kind"] == "revoke_all" for e in mg.events) and mg.needs_reauth
        assert _裁判(t, CS.Region([(0.0, 0.0), (2.0, 0.0)], 0.75))["unauthorized"] == 0
    finally:
        await t.close()


async def test_核完到发之间授权被撤_不发(tmp_path, monkeypatch):
    t, cov, region = await _台(tmp_path, monkeypatch)
    try:
        mg = t.agent._mgate
        orig = mg.check

        def check_then_revoke(*a, **kw):
            v = orig(*a, **kw)
            if v.ok:
                mg.revoke_all("测试:核完以后撤销")
            return v
        mg.check = check_then_revoke
        await t.send(t.site.goto("A", target(1.0), 0.6, issued_by="alice"))
        await _跑(t, cov, 40)
        assert abs((await t.dog.odometry()).x) < 0.02
        assert t.dog.executed == []
    finally:
        await t.close()


async def test_未知来源的非零速度_严格模式拒(tmp_path, monkeypatch):
    from nexwar_contract.hal import VelocityCommand
    t, cov, region = await _台(tmp_path, monkeypatch)
    try:
        await t.send(t.site.goto("A", target(1.0), 0.6, issued_by="alice"))
        await _跑(t, cov, 3)
        got = await t.agent.hal.set_velocity(VelocityCommand(
            seq=999, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
            session=t.agent.arbiter.session))
        assert got.rejected and got.reason.startswith("d74_")
        assert all(s != 999 for s, *_ in t.dog.executed)
    finally:
        await t.close()
