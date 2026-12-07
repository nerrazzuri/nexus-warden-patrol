"""D74 端到端(仿真代理 + 站点派单):统一授权闸开在审计 / 强制两种模式。
直线导航桥没有任何障碍核验 —— 闸照实拒(这是要报的缺口,不是放宽的理由)。"""
from __future__ import annotations

import pytest
from test_site_dispatcher import target, 台子

from nexwar_contract.hal import VelocityCommand


async def _台(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("NEXWAR_D74_GATE", mode)
    t = 台子(tmp_path)
    await t.start()
    return t


async def test_审计模式_直线桥照走_每拍记缺核验_没有未知来源(tmp_path, monkeypatch):
    t = await _台(tmp_path, monkeypatch, "audit")
    try:
        r = await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        assert r["ack"]["result"] == "accepted"
        await t.run(200)
        assert (await t.dog.odometry()).x == pytest.approx(1.0, abs=0.15)
        mg = t.agent._mgate
        assert any(e["kind"] == "issue_task" for e in mg.events)
        assert mg.counts.get("no_validator", 0) > 0 and "unknown_source" not in mg.counts
    finally:
        await t.close()


async def test_强制模式_直线桥没有核验_一步不走(tmp_path, monkeypatch):
    t = await _台(tmp_path, monkeypatch, "enforce")
    try:
        await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        await t.run(60)
        assert abs((await t.dog.odometry()).x) < 0.02
        assert t.agent._mgate.counts.get("no_validator", 0) >= 1
    finally:
        await t.close()


async def test_强制模式_没声明来源的非零速度_拒(tmp_path, monkeypatch):
    t = await _台(tmp_path, monkeypatch, "enforce")
    try:
        await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        await t.run(5)
        got = await t.agent.hal.set_velocity(VelocityCommand(
            seq=999, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
            session=t.agent.arbiter.session))
        assert got.rejected and got.reason.startswith("d74_")
        assert abs((await t.dog.odometry()).x) < 0.02
    finally:
        await t.close()


async def test_关着_行为不变(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXWAR_D74_GATE", raising=False)
    t = 台子(tmp_path)
    await t.start()
    try:
        assert t.agent._mgate is None
        await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        await t.run(200)
        assert (await t.dog.odometry()).x == pytest.approx(1.0, abs=0.15)
    finally:
        await t.close()
