"""D86 端到端(隔离):执行端重启 → 停车 → 站点恢复服务独立签新授权 → 新任务在 D85 严格闸下完成。

报文在站点恢复服务和代理之间走 JSON 往返(``to_wire`` → ``json`` → ``parse_*``),**没有**接 MQTT
主题(派单那条链是真的:``Dispatcher.goto`` 走 MemoryBroker)。台架契约,不是真机许可。
"""
from __future__ import annotations

import json

import pytest
from test_d85_strict_e2e import _台, _裁判, _跑
from test_site_dispatcher import SITE, target

from nexwar_agent import corridor_sweep as CS
from nexwar_agent.recovery_client import RecoveryClient
from nexwar_contract import ed25519
from nexwar_contract.recovery import RecoveryGrant, parse_grant, parse_request
from nexwar_site.recovery_auth import RecoveryAuthority

HEALTH = {"loc": True, "map": True, "tf": True, "control": True}


def _wire(x):
    return json.loads(json.dumps(x.to_wire()))


async def _重启(tmp_path, monkeypatch, goal=2.0):
    t, cov, region = await _台(tmp_path, monkeypatch, goal=goal)
    seed = ed25519.new_seed()
    auth = RecoveryAuthority(tmp_path / "recovery.db", SITE, seed, now=lambda: t.clock.mono)
    cl = RecoveryClient(SITE, "A", ed25519.public_key(seed), lambda: t.clock.mono)
    t.agent.attach_d86(cl)
    await t.send(t.site.goto("A", target(goal), 0.6, issued_by="alice"))
    await _跑(t, cov, 25)
    assert (await t.dog.odometry()).x > 0.05
    t.dog.exec_epoch = "bench-exec-2"
    await _跑(t, cov, 1)
    return t, cov, region, auth, cl, seed


def _申请(t, auth, *, active=True, channel="A", health=HEALTH):
    r = t.agent.d86_request(health)
    assert r is not None
    return r, auth.decide(parse_request(_wire(r)), channel_robot=channel, task_active=active)


async def test_重启_停车_站点新授权_新任务在严格闸下到达_授权前非零为零(tmp_path, monkeypatch):
    t, cov, region, auth, cl, _ = await _重启(tmp_path, monkeypatch)
    try:
        _, d0 = _申请(t, auth)
        assert d0.code == "not_still"                              # 刚重启:停稳证据不够
        await _跑(t, cov, 30)
        n_before = len(t.dog.executed)
        x_stop = (await t.dog.odometry()).x
        _, g = _申请(t, auth)
        assert isinstance(g, RecoveryGrant), g
        assert cl.accept(parse_grant(_wire(g)), t.agent._mgate) == ""
        await _跑(t, cov, 20)                                      # 正常重连 ≠ 授权:没派单不动
        assert len(t.dog.executed) == n_before
        assert (await t.dog.odometry()).x == pytest.approx(x_stop, abs=0.02)
        r = await t.send(t.site.goto("A", target(2.0), 0.6, issued_by="alice",
                                     task_id=g.task_id))
        assert r["ack"]["result"] == "accepted"
        await _跑(t, cov, 250)
        assert (await t.dog.odometry()).x == pytest.approx(2.0, abs=0.15)
        mg = t.agent._mgate
        assert any(e["kind"] == "reauth_accepted" and e["task_id"] == g.task_id
                   for e in mg.events)
        j = _裁判(t, CS.Region([(0.0, 0.0), (2.0, 0.0)], 0.75))
        assert j["unauthorized"] == 0 and j["body_out_m"] == 0.0
        rows = auth.audit_rows()
        assert [x["decision"] for x in rows] == ["refused", "granted"]
    finally:
        await t.close()


async def test_重连后直接派别的新任务号_没有站点授权_不动(tmp_path, monkeypatch):
    t, cov, *_ = await _重启(tmp_path, monkeypatch)
    try:
        await _跑(t, cov, 30)
        n = len(t.dog.executed)
        await t.send(t.site.goto("A", target(2.0), 0.6, issued_by="alice", task_id="task-x1"))
        await _跑(t, cov, 60)
        assert len(t.dog.executed) == n                            # 换任务号也绕不过重授权
        assert any(e["kind"] == "issue_refused" for e in t.agent._mgate.events)
    finally:
        await t.close()


async def test_授权以后执行端又重启_授权作废_不动(tmp_path, monkeypatch):
    t, cov, region, auth, cl, _ = await _重启(tmp_path, monkeypatch)
    try:
        await _跑(t, cov, 30)
        _, g = _申请(t, auth)
        assert cl.accept(g, t.agent._mgate) == ""
        t.dog.exec_epoch = "bench-exec-3"
        await _跑(t, cov, 30)
        assert cl.held == {}
        n = len(t.dog.executed)
        await t.send(t.site.goto("A", target(2.0), 0.6, issued_by="alice", task_id=g.task_id))
        await _跑(t, cov, 60)
        assert len(t.dog.executed) == n
    finally:
        await t.close()


async def test_授权过期_不动(tmp_path, monkeypatch):
    t, cov, region, auth, cl, _ = await _重启(tmp_path, monkeypatch)
    try:
        auth.ttl_s = 2.0
        await _跑(t, cov, 30)
        _, g = _申请(t, auth)
        assert cl.accept(g, t.agent._mgate) == ""
        await _跑(t, cov, 40)                                      # 4 s 过去
        n = len(t.dog.executed)
        await t.send(t.site.goto("A", target(2.0), 0.6, issued_by="alice", task_id=g.task_id))
        await _跑(t, cov, 40)
        assert len(t.dog.executed) == n
    finally:
        await t.close()


async def test_站点侧拒_重放_身份错_任务已取消_健康不全_拒过不许重试(tmp_path, monkeypatch):
    t, cov, region, auth, cl, _ = await _重启(tmp_path, monkeypatch)
    try:
        await _跑(t, cov, 30)
        r, d = _申请(t, auth, channel="B")
        assert d.code == "identity"
        assert auth.decide(r, channel_robot="A", task_active=True).code == "replay"
        _, d = _申请(t, auth, active=False)
        assert d.code == "task_closed"
        _, d = _申请(t, auth, active=False)
        assert d.code == "refused_before"                          # 同一状态,不许重试绕过
        _, d = _申请(t, auth, health={**HEALTH, "tf": False})
        assert d.code == "health"
    finally:
        await t.close()


async def test_致命故障锁存_站点只能拒_管理员也不走这条路(tmp_path, monkeypatch):
    t, cov, region, auth, cl, _ = await _重启(tmp_path, monkeypatch)
    try:
        await _跑(t, cov, 30)
        t.agent._mgate.set_fault("fatal")
        _, d = _申请(t, auth)
        assert d.code == "manual_only"
    finally:
        await t.close()


async def test_站点重启_旧申请号重放仍拒_新申请照常(tmp_path, monkeypatch):
    t, cov, region, auth, cl, seed = await _重启(tmp_path, monkeypatch)
    try:
        await _跑(t, cov, 30)
        r, g = _申请(t, auth)
        assert isinstance(g, RecoveryGrant)
        auth.close()
        auth2 = RecoveryAuthority(tmp_path / "recovery.db", SITE, seed, now=lambda: t.clock.mono)
        assert auth2.site_instance != auth.site_instance
        assert auth2.decide(r, channel_robot="A", task_active=True).code == "replay"
        _, g2 = _申请(t, auth2)
        assert isinstance(g2, RecoveryGrant) and g2.site_instance == auth2.site_instance
    finally:
        await t.close()


async def test_代理本地核_改过的授权_别人的申请_用过的nonce_都拒(tmp_path, monkeypatch):
    t, cov, region, auth, cl, _ = await _重启(tmp_path, monkeypatch)
    try:
        await _跑(t, cov, 30)
        _, g = _申请(t, auth)
        mg = t.agent._mgate
        forged = RecoveryGrant(**{**g.body(), "actions": g.actions, "task_id": "task-evil",
                                  "sig": g.sig})
        assert "签名" in cl.accept(forged, mg)
        other = RecoveryGrant(**{**g.body(), "actions": g.actions, "request_id": "rq-other"}
                              ).signed(ed25519.new_seed())
        assert "签名" in cl.accept(other, mg)
        assert cl.accept(g, mg) == ""
        assert "不是在等的申请" in cl.accept(g, mg)                  # 同一份再来
    finally:
        await t.close()
