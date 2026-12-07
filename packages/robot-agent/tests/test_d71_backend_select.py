"""D71:代理自己识别雷达、选 2D / 3D 后端(隔离原型)。设备、数据全是模拟的,没有 M10 真数据。"""
from __future__ import annotations

import dataclasses

import pytest

from nexwar_agent import backend_select as B

M10 = B.SensorProfile(
    sensor_id="top", model="wheeltec-m10", kind=B.KIND_2D, driver="nexwar_d1edu.n10p",
    device=(("usb", "1a86:55d4"), ("serial", "FAKE-M10-1")), topic="/scan", msg_type=B.MSG_SCAN,
    frame_id="laser", rate_hz=(9.0, 11.0), per_rev=(900, 1000), rings=(1, 1),
    mount=(0.10, 0.0, 0.35, 0.0, 0.0, 0.0), calibration_id="cal-2d-fake")
AIRY = B.SensorProfile(
    sensor_id="front", model="rs-airy", kind=B.KIND_3D, driver="rslidar_sdk",
    device=(("ip", "192.168.1.200"), ("serial", "FAKE-AIRY-1")), topic="/front_lidar",
    msg_type=B.MSG_CLOUD, frame_id="front_lidar", rate_hz=(9.0, 11.0),
    per_rev=(20000, 120000), rings=(96, 96), mount=(0.3, 0.0, 0.1, 0.0, 0.5, 0.0),
    calibration_id="cal-3d-fake")
CFG2 = B.SupportedConfig("edu-m10", frozenset({("top", "wheeltec-m10")}), "nav2d", True)
CFG3 = B.SupportedConfig("max-airy", frozenset({("front", "rs-airy")}), "nav3d", True)
MAP2 = B.MapInfo("hall", "1", B.KIND_2D, "sha256:aa")
MAP3 = B.MapInfo("estate", "4", B.KIND_3D, "sha256:bb")


def ob(p: B.SensorProfile, **kw) -> B.Observation:
    base = {"sensor_id": p.sensor_id, "driver": p.driver, "device": p.device, "topic": p.topic,
            "msg_type": p.msg_type, "frame_id": p.frame_id, "rate_hz": 10.0,
            "per_rev": 984 if p.kind == B.KIND_2D else 50000,
            "rings": 1 if p.kind == B.KIND_2D else 96,
            "z_spread_m": 0.0 if p.kind == B.KIND_2D else 3.0, "tf_mount": p.mount,
            "last_rx": 100.0}
    base.update(kw)
    return B.Observation(**base)


def sel(*cfgs, sensors=(M10, AIRY)) -> B.BackendSelector:
    return B.BackendSelector(B.RobotProfile("x", cfgs), {s.sensor_id: s for s in sensors})


def ev(s: B.BackendSelector, m: B.MapInfo, **kw) -> B.BackendEvidence:
    base = {"backend": s.decision.backend, "gen": s.gen, "map_id": m.map_id,
            "map_version": m.version, "loc_session": "L1", "xy_sigma_m": 0.05,
            "yaw_sigma_rad": 0.02, "height_m": None, "input_identity": "derived",
            "observed_at": 100.0, "healthy": True}
    base.update(kw)
    return B.BackendEvidence(**base)


def ready(s, o, m, backend):
    d = s.evaluate(o, m, 100.0)
    assert d.state == B.START_BACKEND and d.backend == backend, d
    s.backend_started(backend, s.gen)
    return s.localization_verified(ev(s, m, height_m=None if backend == "nav2d" else 0.0))


def test_M10_自动选2D_走完全程才READY_选上不等于许可():
    s = sel(CFG2, CFG3)
    assert ready(s, [ob(M10)], MAP2, "nav2d").state == B.READY
    assert s.autonomy_eligible and s.status()["backend"] == "nav2d"
    assert "permit" not in s.status()                  # 许可归运动许可那一层,这里不签


def test_3D_自动选3D():
    s = sel(CFG2, CFG3)
    assert ready(s, [ob(AIRY)], MAP3, "nav3d").state == B.READY


@pytest.mark.parametrize("o, frag", [
    (lambda: dataclasses.replace(ob(M10), sensor_id="mystery"), "没有登记档案"),
    (lambda: ob(AIRY, driver="pointcloud_to_laserscan", msg_type=B.MSG_SCAN, topic="/front_lidar",
                rings=1, z_spread_m=None), "驱动 / 档案冲突"),
    (lambda: ob(M10, driver="rslidar_sdk"), "驱动 / 档案冲突"),
    (lambda: ob(M10, device=(("usb", "1a86:55d4"), ("serial", "OTHER"))), "换过雷达"),
    (lambda: ob(M10, driver=None), "驱动没报身份"),
], ids=["未知设备", "3D投影成LaserScan", "驱动不对", "序列号不对", "驱动不报身份"])
def test_识别不出来_一律BLOCKED(o, frag):
    s = sel(CFG2, CFG3)
    d = s.evaluate([o()], MAP2, 100.0)
    assert d.state == B.BLOCKED and frag in d.reason, d.reason
    assert not s.autonomy_eligible


def test_2D包成PointCloud2_登记成3D_数据语义拆穿():
    fake3d = dataclasses.replace(AIRY, driver="nexwar_d1edu.n10p", rings=(1, 96))
    s = sel(CFG3, sensors=(fake3d,))
    d = s.evaluate([ob(fake3d, rings=1, z_spread_m=0.0)], MAP3, 100.0)
    assert d.state == B.BLOCKED and "报文类型会骗人" in d.reason


@pytest.mark.parametrize("kw, frag", [
    ({"tf_mount": None}, "查不到 TF"),
    ({"tf_mount": (0.10, 0.0, 0.35, 0.0, 0.0, 0.2)}, "TF 跟登记"),
    ({"rate_hz": 4.0}, "频率"),
    ({"per_rev": 300}, "点数"),
    ({"last_rx": 90.0}, "数据断了"),
    ({"frame_id": "base_scan"}, "坐标系"),
])
def test_核验不过_BLOCKED(kw, frag):
    d = sel(CFG2).evaluate([ob(M10, **kw)], MAP2, 100.0)
    assert d.state == B.BLOCKED and frag in d.reason, d.reason


def test_缺标定_BLOCKED():
    p = dataclasses.replace(M10, calibration_id=None)
    d = sel(CFG2, sensors=(p,)).evaluate([ob(p)], MAP2, 100.0)
    assert d.state == B.BLOCKED and "没有标定" in d.reason


def test_混合配置没登记_BLOCKED_登记了但没验证也BLOCKED():
    d = sel(CFG2, CFG3).evaluate([ob(M10), ob(AIRY)], MAP3, 100.0)
    assert d.state == B.BLOCKED and "混合配置" in d.reason
    mix = B.SupportedConfig("mix", frozenset({("top", "wheeltec-m10"), ("front", "rs-airy")}),
                            "nav3d", validated=False)
    d = sel(CFG2, CFG3, mix).evaluate([ob(M10), ob(AIRY)], MAP3, 100.0)
    assert d.state == B.BLOCKED and "没有独立验证" in d.reason


def test_错地图_3D图配2D后端_BLOCKED():
    d = sel(CFG2).evaluate([ob(M10)], MAP3, 100.0)
    assert d.state == B.BLOCKED and "建的" in d.reason


def test_2D证据填了高度_不认():
    s = sel(CFG2)
    s.evaluate([ob(M10)], MAP2, 100.0)
    s.backend_started("nav2d", s.gen)
    d = s.localization_verified(ev(s, MAP2, height_m=0.0))
    assert d.state == B.BLOCKED and "没有高度证据" in d.reason


def test_起来的后端不是选的那个_BLOCKED():
    s = sel(CFG2)
    s.evaluate([ob(M10)], MAP2, 100.0)
    assert s.backend_started("nav3d", s.gen).state == B.BLOCKED


@pytest.mark.parametrize("change", ["断流", "换雷达", "多了一台", "后端变了"])
def test_READY里出变化_撤销并停_停稳之前不重新选_不续旧任务(change):
    s = sel(CFG2, CFG3)
    ready(s, [ob(M10)], MAP2, "nav2d")
    g = s.gen
    obs, backend = [ob(M10)], "nav2d"
    if change == "断流":
        obs = [ob(M10, last_rx=95.0)]
    elif change == "换雷达":
        obs = [ob(M10, device=(("usb", "1a86:55d4"), ("serial", "NEW")))]
    elif change == "多了一台":
        obs = [ob(M10), ob(AIRY)]
    else:
        backend = "nav3d"
    d = s.watch(obs, 100.5, backend)
    assert d.state == B.REVOKE_AND_STOP and s.gen == g + 1
    assert "drop_task_no_resume" in d.actions and "revoke_all_authorizations" in d.actions
    assert not s.autonomy_eligible
    assert s.evaluate([ob(M10)], MAP2, 101.0).state == B.REVOKE_AND_STOP, "没停稳不重新选"
    assert s.stopped_confirmed(measured_still=False).state == B.REVOKE_AND_STOP
    assert s.stopped_confirmed(measured_still=True).state == B.DISCOVER
    assert s.evaluate([ob(M10, last_rx=101.0)], MAP2, 101.0).state == B.START_BACKEND


def test_迟到的旧一代结果不认():
    s = sel(CFG2)
    ready(s, [ob(M10)], MAP2, "nav2d")
    old = s.gen
    s.watch([ob(M10, last_rx=95.0)], 100.5, "nav2d")
    s.stopped_confirmed(measured_still=True)
    s.evaluate([ob(M10, last_rx=101.0)], MAP2, 101.0)
    s.backend_started("nav2d", s.gen)
    d = s.localization_verified(dataclasses.replace(ev(s, MAP2), gen=old))
    assert d.state == B.VERIFY_LOCALIZATION and s.ignored_late == 1


def test_3D断了不自动降成2D_3D图照样拒():
    s = sel(CFG2, CFG3)
    ready(s, [ob(AIRY)], MAP3, "nav3d")
    s.watch([ob(M10)], 100.5, "nav3d")                 # 3D 没了,只剩一台 2D
    s.stopped_confirmed(measured_still=True)
    d = s.evaluate([ob(M10, last_rx=101.0)], MAP3, 101.0)
    assert d.state == B.BLOCKED and "建的" in d.reason
