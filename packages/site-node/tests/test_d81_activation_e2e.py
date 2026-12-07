"""D81 端到端(仿真代理 + 站点派单):激活控制器接进代理(隔离开关)。设备发现是替身,不是真 M10。"""
from __future__ import annotations

import dataclasses

import pytest
from test_site_dispatcher import target, 台子

from nexwar_agent import backend_activation as A
from nexwar_agent import backend_select as B
from nexwar_contract.backend_manifest import BackendHello, MapManifest

M10 = B.SensorProfile(
    sensor_id="top", model="wheeltec-m10", kind="2d", driver="nexwar_d1edu.n10p",
    device=(("usb_path", "port-2"), ("vid_pid", "1a86:55d4")), topic="/scan",
    msg_type=B.MSG_SCAN, frame_id="laser", rate_hz=(9.0, 11.0), per_rev=(900, 1000),
    rings=(1, 1), mount=(0.1, 0.0, 0.35, 0.0, 0.0, 0.0), calibration_id="cal-2d-fake",
    identity_source="install_registration")
CFG = B.SupportedConfig("edu-m10", frozenset({("top", "wheeltec-m10")}), "nav2d", True)


class 替身:
    def __init__(self, map_id: str, map_ver: str):
        self.plugged = True
        self.still = False
        self.man = MapManifest(map_id, map_ver, "2d", "nav2d", "tree_sha256/v1", "aa",
                               ("cal-2d-fake",))
        self.hello = None
        self.ev = None

    def snapshot(self, now):
        obs = (B.Observation("top", M10.driver, M10.device, M10.topic, M10.msg_type,
                             M10.frame_id, 10.0, 984, 1, 0.0, M10.mount, now),) \
            if self.plugged else ()
        return A.Snapshot(obs, self.man, False, self.hello, self.ev, None, ("tf",), self.still)

    def start(self, backend, gen, cal):
        self.hello = BackendHello(backend, "2d", gen, cal[0])
        self.ev = B.BackendEvidence(backend, gen, self.man.map_id, self.man.version, "L1",
                                    0.05, 0.02, None, "derived", 0.0, True)

    def stop_all(self):
        self.hello = self.ev = None


async def _台(tmp_path, monkeypatch, d74=""):
    monkeypatch.setenv("NEXWAR_D81_SELECT", "isolated")
    if d74:
        monkeypatch.setenv("NEXWAR_D74_GATE", d74)
    else:
        monkeypatch.delenv("NEXWAR_D74_GATE", raising=False)
    t = 台子(tmp_path)
    await t.start()
    return t


def _attach(t):
    m = t.agent.loaded_map
    f = 替身(m[0], m[1])
    c = A.ActivationController(B.BackendSelector(B.RobotProfile("x", (CFG,)), {"top": M10}),
                               f, f, lambda *_: None)
    t.agent.attach_backend_activation(c)
    return c, f


async def test_开着但没接激活控制器_一步不走(tmp_path, monkeypatch):
    t = await _台(tmp_path, monkeypatch)
    try:
        await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        await t.run(60)
        assert abs((await t.dog.odometry()).x) < 0.02
    finally:
        await t.close()


async def test_2D替身_READY以后照常到达(tmp_path, monkeypatch):
    t = await _台(tmp_path, monkeypatch)
    try:
        c, _ = _attach(t)
        r = await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        assert r["ack"]["result"] == "accepted"
        await t.run(200)
        assert c.allows_autonomy
        assert (await t.dog.odometry()).x == pytest.approx(1.0, abs=0.15)
    finally:
        await t.close()


async def test_走到一半拔雷达_撤销停车_D74授权全撤_不续旧任务(tmp_path, monkeypatch):
    t = await _台(tmp_path, monkeypatch, d74="audit")
    try:
        c, f = _attach(t)
        await t.send(t.site.goto("A", target(3.0), 0.8, issued_by="alice"))
        await t.run(40)
        x0 = (await t.dog.odometry()).x
        assert x0 > 0.05
        f.plugged = False
        await t.run(60)
        x1 = (await t.dog.odometry()).x
        await t.run(60)
        x2 = (await t.dog.odometry()).x
        assert c.selector.state == B.REVOKE_AND_STOP
        assert x1 - x0 < 0.2 and abs(x2 - x1) < 0.02 and x2 < 2.5   # 拔了就停、没走到终点
        assert t.agent.d81_revocations and "雷达变了" in t.agent.d81_revocations[0]
        mg = t.agent._mgate
        assert any(e["kind"] == "revoke_all" and "D81" in e["why"] for e in mg.events)
        f.plugged, f.still = True, True                        # 插回去、实测停稳
        await t.run(60)
        assert (await t.dog.odometry()).x == pytest.approx(x2, abs=0.02)   # 旧任务不自动续
    finally:
        await t.close()


async def test_关着_行为不变(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXWAR_D81_SELECT", raising=False)
    t = 台子(tmp_path)
    await t.start()
    try:
        assert t.agent._d81_mode == "" and t.agent._d81 is None
        await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
        await t.run(200)
        assert (await t.dog.odometry()).x == pytest.approx(1.0, abs=0.15)
    finally:
        await t.close()


def test_替身观测字段完整():
    f = 替身("m", "1")
    o = f.snapshot(1.0).obs[0]
    assert dataclasses.asdict(o)["sensor_id"] == "top"
