"""SRC-02 U3 observed 级接线:旁听身份配到缓冲帧上;物理采集照旧 UNKNOWN;驱动级没核时钟也 UNKNOWN。"""
from __future__ import annotations

import json

import numpy as np
from nexwar_loc3d import evidence as EV
from nexwar_loc3d.ros_feed import ObservedLink
from nexwar_loc3d.sources import RingSource, observed_facts

from nexwar_contract.sensor_evidence import CaptureIdent

T0 = 5_000_000_000


def ident(seq, hdr, *, sid="front", epoch="tap1"):
    return json.dumps(CaptureIdent(
        sensor_id=sid, device_id=f"install:{sid}", identity_source="install_registration",
        producer="tap", producer_epoch=epoch, seq=seq, hdr_stamp_ns=hdr,
        stamp_clock="lidar_clock_unverified", level="observed").to_wire())


def _pts(i):
    return np.random.default_rng(i).normal(size=(200, 3)) * 5


def test_身份先到后到都配上_别的台不认_物理采集仍UNKNOWN(tmp_path):
    t = {"now": 0}
    ring = RingSource()
    link = ObservedLink(ring, "front", mono_ns=lambda: t["now"])
    for i in range(20):
        hdr = T0 + i * 100_000_000
        if i % 2 == 0:
            link.on_ident_json(ident(i + 1, hdr))            # 身份先到
            link.on_cloud(hdr, _pts(i))
        else:
            link.on_cloud(hdr, _pts(i))                      # 点云先到,身份后到 → 补上
            link.on_ident_json(ident(i + 1, hdr))
        link.on_ident_json(ident(i + 1, hdr, sid="rear"))    # 后雷达的身份:不认
        ring.push_odom(hdr, 0.0, 0.0, 0.0)
        t["now"] += 100_000_000
    assert link.counts["other_sensor"] == 20 and link.counts["attached_late"] == 10
    from nexwar_localizer.frames import Frames
    Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
           sensor_height=0.5).save(tmp_path / "frames.json")
    cap, void, _ = ring.capture(T0 + 19 * 100_000_000, "odom_header", 1.0, str(tmp_path))
    assert void == ""
    ob = cap.integrity["observed"]
    assert ob["available"] and ob["level"] == "observed" and ob["seq_gaps"] == 0
    phys = EV.capture_physical(cap)
    assert phys["status"] == "UNKNOWN"                       # observed 不升物理
    assert all(f.native is None for f in cap.frames)          # 不碰 native


def test_身份丢了_那一帧没有身份_窗口observed不完整():
    t = {"now": 0}
    ring = RingSource()
    link = ObservedLink(ring, "front", max_wait_s=0.05, mono_ns=lambda: t["now"])
    for i in range(10):
        hdr = T0 + i * 100_000_000
        link.on_cloud(hdr, _pts(i))
        if i != 4:
            link.on_ident_json(ident(i + 1, hdr))
        t["now"] += 100_000_000
    fr = list(ring._frames)
    assert fr[4].observed is None and sum(f.observed is not None for f in fr) == 9
    assert observed_facts(fr)["available"] is False


def test_坏身份消息_不影响点云():
    ring = RingSource()
    link = ObservedLink(ring, "front")
    link.on_ident_json("{not json")
    link.on_ident_json(json.dumps({"schema": "nexwar.sensor_evidence/1", "sensor_id": "front"}))
    assert link.on_cloud(T0, _pts(0)) is True
    assert sum(v for k, v in link.counts.items() if k.startswith("bad_ident")) == 2
