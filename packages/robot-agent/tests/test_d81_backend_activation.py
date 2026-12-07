"""D81:选择器接进激活流程(隔离)。设备 / 数据全是替身和合成输入,没有 M10 实物 —— 仍是 PROTOTYPE。"""
from __future__ import annotations

import dataclasses
import json

import pytest

from nexwar_agent import backend_activation as A
from nexwar_agent import backend_select as B
from nexwar_contract.backend_manifest import (
    BackendHello,
    MapManifest,
    capability_verdict,
    parse_backend_hello,
    parse_capability,
    parse_map_manifest,
    same_map,
)
from nexwar_contract.errors import ContractError

REG = {
    "schema": A.INSTALL_SCHEMA, "robot_model": "test-robot",
    "sensors": [
        {"sensor_id": "top", "model": "wheeltec-m10", "kind": "2d", "driver": "nexwar_d1edu.n10p",
         "identity_source": "install_registration",
         "device": {"usb_path": "pci-0000:00:14.0-usb-0:2:1.0", "vid_pid": "1a86:55d4"},
         "topic": "/scan", "msg_type": B.MSG_SCAN, "frame_id": "laser", "rate_hz": [9, 11],
         "per_rev": [900, 1000], "rings": [1, 1], "mount": [0.1, 0, 0.35, 0, 0, 0],
         "calibration_id": "cal-2d-fake"},
        {"sensor_id": "front", "model": "rs-airy", "kind": "3d", "driver": "rslidar_sdk",
         "device": {"ip": "192.168.1.200", "serial": "FAKE-AIRY-1"}, "topic": "/front_lidar",
         "msg_type": B.MSG_CLOUD, "frame_id": "front_lidar", "rate_hz": [9, 11],
         "per_rev": [20000, 120000], "rings": [96, 96], "mount": [0.3, 0, 0.1, 0, 0.5, 0],
         "calibration_id": "cal-3d-fake"}],
    "configs": [{"name": "edu-m10", "sensors": ["top"], "backend": "nav2d", "validated": True},
                {"name": "max-airy", "sensors": ["front"], "backend": "nav3d", "validated": True}]}

MAN2 = MapManifest("hall", "1", "2d", "nav2d", "tree_sha256/v1", "aa", ("cal-2d-fake",))
MAN3 = MapManifest("estate", "4", "3d", "nav3d", "tree_sha256/v1", "bb", ("cal-3d-fake",))


def ob(p: B.SensorProfile, **kw) -> B.Observation:
    base = {"sensor_id": p.sensor_id, "driver": p.driver, "device": p.device, "topic": p.topic,
            "msg_type": p.msg_type, "frame_id": p.frame_id, "rate_hz": 10.0,
            "per_rev": 984 if p.kind == "2d" else 50000, "rings": 1 if p.kind == "2d" else 96,
            "z_spread_m": 0.0 if p.kind == "2d" else 3.0, "tf_mount": p.mount, "last_rx": 0.0}
    base.update(kw)
    return B.Observation(**base)


class 替身:
    """发现源 + 后端启动器的替身:测试直接改它的字段模拟设备 / 后端 / 地图。"""

    def __init__(self, sensors: dict[str, B.SensorProfile]):
        self.sensors = sensors
        self.obs: list[B.Observation] = []
        self.manifest: MapManifest | None = None
        self.legacy = False
        self.hello: BackendHello | None = None
        self.evidence: B.BackendEvidence | None = None
        self.tf = ("base_link->laser", "static")
        self.still = False
        self.started: list[tuple[str, int, tuple[str, ...]]] = []
        self.stops = 0
        self.auto_backend = True              # 起后端时自动握手 + 交证据(模拟后端正常)
        self.ev_kw: dict = {}

    def snapshot(self, now: float) -> A.Snapshot:
        obs = tuple(dataclasses.replace(o, last_rx=now) if o.last_rx >= 0 else o
                    for o in self.obs)
        return A.Snapshot(obs, self.manifest, self.legacy, self.hello, self.evidence, None,
                          self.tf, self.still)

    def start(self, backend: str, gen: int, cal: tuple[str, ...]) -> None:
        self.started.append((backend, gen, cal))
        if self.auto_backend:
            kind = "2d" if backend == "nav2d" else "3d"
            self.hello = BackendHello(backend, kind, gen, cal[0])
            m = self.manifest
            base = {"backend": backend, "gen": gen, "map_id": m.map_id,
                    "map_version": m.version, "loc_session": "L1", "xy_sigma_m": 0.05,
                    "yaw_sigma_rad": 0.02, "height_m": None if kind == "2d" else 0.0,
                    "input_identity": "derived", "observed_at": 0.0, "healthy": True}
            base.update(self.ev_kw)
            self.evidence = B.BackendEvidence(**base)

    def stop_all(self) -> None:
        self.stops += 1
        self.hello = None
        self.evidence = None


def mk(reg=REG):
    robot, sensors = A.load_registry(json.dumps(reg))
    t = 替身(sensors)
    revoked: list = []
    c = A.ActivationController(B.BackendSelector(robot, sensors), t, t,
                               lambda why, acts: revoked.append((why, acts)))
    return c, t, sensors, revoked


def run(c, n=5, t0=1.0):
    d = None
    for i in range(n):
        d = c.tick(t0 + i * 0.1)
    return d


# --------------------------------------------------------------------------- 正例


def test_同一个代理_2D替身_自动选nav2d_到READY_能力上报带schema和身份来源():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN2
    assert run(c).state == B.READY and c.allows_autonomy
    assert t.started[0][0] == "nav2d" and t.started[0][2] == ("cal-2d-fake",)
    cap = c.capability()
    w = cap.to_wire()
    assert w["schema"] == "nexwar.backend/1" and w["backend"] == "nav2d" and w["map_kind"] == "2d"
    assert w["identity_sources"] == ["install_registration"]     # 不冒充读到了序列号
    assert parse_capability(json.loads(json.dumps(w))) == cap
    assert capability_verdict(w) == ("ready", "")


def test_同一个代理_3D替身_自动选nav3d():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["front"])], MAN3
    assert run(c).state == B.READY and t.started[0][0] == "nav3d"
    assert c.capability().identity_sources == ("device",)


def test_READY只说后端能用_能力里没有许可():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN2
    run(c)
    assert "permit" not in c.capability().to_wire()


# --------------------------------------------------------------------------- 选之前就拒


def _blocked(c, frag):
    d = run(c)
    assert d.state == B.BLOCKED and frag in d.reason, d
    assert not c.allows_autonomy


@pytest.mark.parametrize("make, frag", [
    (lambda s: [dataclasses.replace(ob(s["top"]), sensor_id="mystery")], "没有登记档案"),
    (lambda s: [ob(s["front"], driver="pointcloud_to_laserscan", msg_type=B.MSG_SCAN, rings=1,
                   z_spread_m=None)], "驱动 / 档案冲突"),                    # 报文类型误导
    (lambda s: [ob(s["top"], rings=16, z_spread_m=1.0)], "数据看着是 3d"),   # 2D 名义、3D 数据
    (lambda s: [ob(s["top"], device=(("usb_path", "other-port"), ("vid_pid", "1a86:55d4")))],
     "换过雷达"),
    (lambda s: [ob(s["top"], tf_mount=(0.3, 0, 0.35, 0, 0, 0))], "TF 跟登记"),
    (lambda s: [ob(s["top"], tf_mount=None)], "查不到 TF"),
    (lambda s: [ob(s["top"]), ob(s["top"])], "多候选冲突"),
    (lambda s: [ob(s["top"]), ob(s["front"])], "混合配置"),
])
def test_未知_误导_冲突_坏TF_都拒(make, frag):
    c, t, s, _ = mk()
    t.obs, t.manifest = make(s), MAN2
    _blocked(c, frag)
    assert t.started == []


def test_缺标定_拒():
    reg = json.loads(json.dumps(REG))
    reg["sensors"][0]["calibration_id"] = None
    c, t, s, _ = mk(reg)
    t.obs, t.manifest = [ob(s["top"])], MAN2
    _blocked(c, "没有标定")


def test_错图_2D雷达配3D图_拒():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN3
    _blocked(c, "是 3d 建的")


def test_图的标定跟现在的雷达标定对不上_拒():
    c, t, s, _ = mk()
    t.obs = [ob(s["top"])]
    t.manifest = dataclasses.replace(MAN2, calibration_ids=("cal-2d-OLD",))
    _blocked(c, "标定")
    assert t.started == []


def test_旧图没有清单_拒_不静默解释():
    c, t, s, _ = mk()
    t.obs, t.legacy = [ob(s["top"])], True
    _blocked(c, "旧格式")


def test_后端证据是旧会话或旧代次_不认():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN2
    t.ev_kw = {"gen": 99}
    d = run(c)
    assert d.state == B.VERIFY_LOCALIZATION and not c.allows_autonomy
    assert c.selector.ignored_late > 0


def test_2D后端证据带了高度_拒():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN2
    t.ev_kw = {"height_m": 0.3}
    _blocked(c, "没有高度证据")


def test_后端用的标定不是选上的_拒():
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN2
    t.auto_backend = False
    c.tick(1.0)
    t.hello = BackendHello("nav2d", "2d", c.selector.gen, "cal-other")
    d = c.tick(1.1)
    assert d.state == B.BLOCKED and "标定" in d.reason and t.stops >= 1


# --------------------------------------------------------------------------- 运行中撤销


def _ready(kind="2d"):
    c, t, s, rv = mk()
    t.obs, t.manifest = ([ob(s["top"])], MAN2) if kind == "2d" else ([ob(s["front"])], MAN3)
    assert run(c).state == B.READY
    return c, t, s, rv


@pytest.mark.parametrize("change, frag", [
    (lambda t, s: setattr(t, "obs", [ob(s["top"], last_rx=-5.0)]), "数据断了"),
    (lambda t, s: setattr(t, "obs", []), "雷达变了"),                          # 拔了
    (lambda t, s: setattr(t, "obs", [ob(s["top"], device=(("usb_path", "x"), ("vid_pid", "y")))]),
     "设备 / 驱动换了"),
    (lambda t, s: setattr(t, "manifest", dataclasses.replace(MAN2, version="2", digest="cc")),
     "换图"),
    (lambda t, s: setattr(t, "manifest",
                          dataclasses.replace(MAN2, digest_alg="other/v9")), "算法变了"),
    (lambda t, s: setattr(t, "tf", ("base_link->laser", "dynamic")), "TF 变了"),
    (lambda t, s: setattr(t, "evidence", dataclasses.replace(t.evidence, loc_session="L2")),
     "定位会话变了"),
    (lambda t, s: setattr(t, "hello", dataclasses.replace(t.hello, gen=t.hello.gen + 5)),
     "代次变了"),
    (lambda t, s: setattr(t, "hello", None), "握手没了"),
])
def test_运行中任何变化_撤销_拆后端_回调撤授权(change, frag):
    c, t, s, rv = _ready()
    change(t, s)
    d = c.tick(5.0)
    assert d.state == B.REVOKE_AND_STOP and frag in d.reason, d
    assert not c.allows_autonomy and t.stops >= 1
    assert rv and "revoke_all_authorizations" in rv[-1][1] and "clear_free_space" in rv[-1][1]
    assert "drop_task_no_resume" in rv[-1][1]


def test_撤销以后_没实测停稳不重新选_停稳了从DISCOVER重核():
    c, t, s, _ = _ready()
    t.obs = []
    c.tick(5.0)
    t.obs = [ob(s["top"])]
    for i in range(5):
        assert c.tick(6.0 + i).state == B.REVOKE_AND_STOP     # 零速指令不算停稳
    t.still = True
    assert c.tick(12.0).state == B.DISCOVER
    t.still = False
    assert run(c, t0=13.0).state == B.READY                    # 重新核过一遍,代次更新
    assert len(t.started) == 2 and t.started[1][1] > t.started[0][1]


def test_3D断了不自动降成2D_剩下的M10配3D图_拒():
    reg = json.loads(json.dumps(REG))
    reg["configs"].append({"name": "both", "sensors": ["top", "front"], "backend": "nav3d",
                           "validated": True})
    c, t, s, _ = mk(reg)
    both = dataclasses.replace(MAN3, calibration_ids=("cal-2d-fake", "cal-3d-fake"))
    t.obs, t.manifest = [ob(s["top"]), ob(s["front"])], both
    assert run(c).state == B.READY and t.started[-1][0] == "nav3d"
    t.obs = [ob(s["top"])]                                     # 3D 掉了
    assert c.tick(5.0).state == B.REVOKE_AND_STOP
    t.still = True
    c.tick(6.0)
    t.still = False
    d = run(c, t0=7.0)
    assert d.state == B.BLOCKED and "3d 建的" in d.reason       # 没有偷偷换成 2D 继续
    assert [b for b, _, _ in t.started] == ["nav3d"]


def test_撤销以后_旧代次迟到的握手和证据不认():
    c, t, s, _ = _ready()
    old_h, old_e = t.hello, t.evidence
    t.obs = []
    c.tick(5.0)
    t.still = True
    c.tick(6.0)
    t.still, t.auto_backend = False, False
    t.obs = [ob(s["top"])]
    c.tick(7.0)                                                # 重新选上,START_BACKEND
    t.hello, t.evidence = old_h, old_e                         # 旧后端的消息迟到
    for i in range(3):
        d = c.tick(8.0 + i)
    assert d.state == B.START_BACKEND and not c.allows_autonomy


# --------------------------------------------------------------------------- 装机登记 / schema


@pytest.mark.parametrize("mut, frag", [
    (lambda r: r.update(schema="nexwar.install/0"), "schema"),
    (lambda r: r["sensors"].append(dict(r["sensors"][0])), "登记了两次"),
    (lambda r: r["sensors"].append({**r["sensors"][0], "sensor_id": "dup"}), "同一个设备身份"),
    (lambda r: r["sensors"][0]["device"].update(serial="MADE-UP"), "不能同时声称"),
    (lambda r: r["sensors"][0].update(rings=[1, 16]), "线数只能是 1"),
    (lambda r: r["configs"].append({"name": "x", "sensors": ["ghost"], "backend": "nav2d",
                                    "validated": True}), "没登记的雷达"),
])
def test_装机登记格式不对或冲突_加载就拒(mut, frag):
    reg = json.loads(json.dumps(REG))
    mut(reg)
    with pytest.raises(A.RegistryError, match=frag):
        A.load_registry(reg)


def test_设备自报身份的档案没登记序列号_拒():
    reg = json.loads(json.dumps(REG))
    reg["sensors"][1]["device"] = {"ip": "192.168.1.200"}
    c, t, s, _ = mk(reg)
    t.obs, t.manifest = [ob(s["front"])], MAN3
    _blocked(c, "没登记序列号")


@pytest.mark.parametrize("mut, frag", [
    (lambda d: d.pop("schema"), "旧格式"),
    (lambda d: d.update(schema="nexwar.backend/9"), "不认识"),
    (lambda d: d.update(extra=1), "不认识的字段"),
    (lambda d: d.update(backend="nav3d"), "对不上"),
    (lambda d: d.update(digest_alg="md5"), "摘要算法"),
    (lambda d: d.update(calibration_ids=[]), "calibration_ids"),
])
def test_地图清单_旧格式_未知schema_多字段_都拒(mut, frag):
    d = MAN2.to_wire()
    assert parse_map_manifest(dict(d)) == MAN2
    mut(d)
    with pytest.raises(ContractError, match=frag):
        parse_map_manifest(d)


def test_不同算法的摘要不直接比():
    other = dataclasses.replace(MAN2, digest_alg="other/v1")
    assert same_map(MAN2, other) is None
    assert same_map(MAN2, dataclasses.replace(MAN2)) is True


def test_后端握手和能力_旧协议明确受限或拒():
    with pytest.raises(ContractError, match="旧格式"):
        parse_backend_hello({"backend": "nav2d", "sensor_kind": "2d", "gen": 1,
                             "calibration_id": "c"})
    with pytest.raises(ContractError, match="对不上"):
        parse_backend_hello({"schema": "nexwar.backend/1", "backend": "nav2d",
                             "sensor_kind": "3d", "gen": 1, "calibration_id": "c"})
    assert capability_verdict(None)[0] == "limited"                    # 旧代理没报
    assert capability_verdict({"schema": "x"})[0] == "reject"
    c, t, s, _ = mk()
    t.obs, t.manifest = [ob(s["top"])], MAN3
    run(c)
    v = capability_verdict(c.capability().to_wire())
    assert v[0] == "limited" and "BLOCKED" in v[1]
