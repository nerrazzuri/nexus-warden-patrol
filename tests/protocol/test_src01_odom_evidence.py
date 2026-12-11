"""SRC-01 里程源端证据:公共契约、新旧旁路协议、离线回放工具、旁路计数(C++)。"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from nexwar_contract.errors import ContractError
from nexwar_contract.odom_evidence import (
    OdomEvidence,
    OdomEvidenceTracker,
    SidecarOdomIdent,
    VendorClock,
    evidence_from_frame,
    parse_wire,
    unverified,
    vendor_clock_from_record,
)
from nexwar_patrol.protocol.agent_frames import OdomFrame, decode_frame

ROOT = Path(__file__).resolve().parents[2]


def ev(cb=1, fwd=1, thr=0, vendor=1_000_000_000, **kw):
    d = dict(inst="d1max-sdk@10.0.0.1", epoch="e1", cb_seq=cb, fwd_seq=fwd, throttled=thr,
             vendor_ns=vendor, side_rx_ns=5, side_clock="steady@boot:x", fwd_min_ms=50)
    d.update(kw)
    return d


# ------------------------------------------------------------------ 契约


def test_计数关系_cb等于fwd加节流():
    parse_wire(ev(cb=10, fwd=2, thr=8))
    with pytest.raises(ContractError):
        parse_wire(ev(cb=10, fwd=2, thr=7))


@pytest.mark.parametrize("inst", ["odom", "base_link", "", "  ODOM "])
def test_来源实例身份不能拿坐标系名顶替(inst):
    with pytest.raises(ContractError):
        parse_wire(ev(inst=inst))


@pytest.mark.parametrize("bad", [{"cb_seq": 0}, {"vendor_ns": -1}, {"fwd_seq": True},
                                 {"side_clock": ""}, {"epoch": ""}])
def test_字段不对就拒(bad):
    with pytest.raises(ContractError):
        parse_wire(ev(**bad))


def test_缺字段就拒():
    d = ev()
    del d["throttled"]
    with pytest.raises(ContractError):
        parse_wire(d)


def test_没核实的厂家时钟_等级到不了source():
    e = evidence_from_frame(ev(), vendor_clock=unverified("d1max"), read_mono_ns=1,
                            hal_rx_mono_ns=1)
    assert e.level == "vendor_unverified" and e.stamp_kind == "read"
    old = evidence_from_frame(None, vendor_clock=unverified("d1max"), read_mono_ns=1,
                              hal_rx_mono_ns=1)
    assert old.level == "read" and old.stamp_kind == "read"
    no_vendor = evidence_from_frame(ev(vendor=0), vendor_clock=unverified("d1max"),
                                    read_mono_ns=1, hal_rx_mono_ns=1)
    assert no_vendor.level == "receipt" and no_vendor.stamp_kind == "read"


def test_核实过才给verified_占位记录拒收():
    rec = {"record_id": "clk-1", "robot_model": "d1max", "robot_serial": "SN-TEST-ONLY",
           "method": "raw_log_offset_fit", "time": "2026-12-11T10:00:00Z",
           "record_sha256": "ab" * 32, "clock": "d1max_mc_steady"}
    vc = vendor_clock_from_record(rec)
    assert vc.verified
    e = OdomEvidence(SidecarOdomIdent(**ev()), vc, read_mono_ns=1)
    assert e.level == "vendor_verified" and e.stamp_kind == "source"
    for k, v in (("method", "TODO"), ("record_sha256", "0" * 64), ("record_sha256", "xyz"),
                 ("robot_serial", "")):
        with pytest.raises(ContractError):
            vendor_clock_from_record(dict(rec, **{k: v}))
    with pytest.raises(ContractError):
        VendorClock("d1max_mc", verified=True)                   # verified 没记录
    with pytest.raises(ContractError):
        VendorClock("d1max_mc")                                  # 没核实的标签要写明


def test_物理采集_没核实就是UNKNOWN():
    e = OdomEvidence(SidecarOdomIdent(**ev()), unverified("d1max"), read_mono_ns=1,
                     phys_stamp_ns=123, phys_verified=False)
    assert e.level == "vendor_unverified"


# ------------------------------------------------------------------ 接收端核验


def _tr():
    t = {"now": 0}
    return OdomEvidenceTracker(mono_ns=lambda: t["now"]), t


def test_节流不算丢_链路丢帧看fwd跳号():
    tr, _ = _tr()
    tr.feed(parse_wire(ev(cb=1, fwd=1, thr=0, vendor=10)), (0, 0, 0), (0, 0, 0))
    c = tr.feed(parse_wire(ev(cb=6, fwd=2, thr=4, vendor=60)), (0.1, 0, 0), (0.2, 0, 0))
    assert c.ok and c.throttled == 4 and c.link_lost == 0
    c = tr.feed(parse_wire(ev(cb=16, fwd=4, thr=12, vendor=160)), (0.2, 0, 0), (0.2, 0, 0))
    assert c.ok and c.link_lost == 1 and c.throttled == 8


def test_重复_倒退_拒_缓存重读要标reuse():
    tr, _ = _tr()
    tr.feed(parse_wire(ev(cb=5, fwd=1, thr=4, vendor=50)), (0, 0, 0), (0, 0, 0))
    assert not tr.feed(parse_wire(ev(cb=5, fwd=1, thr=4, vendor=50)), (0, 0, 0), (0, 0, 0)).ok
    assert tr.feed(parse_wire(ev(cb=5, fwd=1, thr=4, vendor=50)), (0, 0, 0), (0, 0, 0),
                   reuse=True).why == "reuse"
    assert tr.feed(parse_wire(ev(cb=3, fwd=1, thr=2, vendor=60)), (0, 0, 0),
                   (0, 0, 0)).why == "seq_backwards"


def test_新epoch_新会话():
    tr, _ = _tr()
    tr.feed(parse_wire(ev(cb=100, fwd=20, thr=80, vendor=50)), (0, 0, 0), (0, 0, 0))
    c = tr.feed(parse_wire(ev(cb=1, fwd=1, thr=0, epoch="e2", vendor=10)), (0, 0, 0), (0, 0, 0))
    assert c.ok and c.new_session


def test_厂家时间回拨或冻结而序号前进_估计器更新INVALID():
    tr, _ = _tr()
    tr.feed(parse_wire(ev(cb=1, fwd=1, vendor=100)), (0, 0, 0), (0, 0, 0))
    c = tr.feed(parse_wire(ev(cb=2, fwd=2, vendor=100)), (0, 0, 0), (0, 0, 0))
    assert not c.ok and c.items["estimator_update"] == "INVALID"
    c = tr.feed(parse_wire(ev(cb=3, fwd=3, vendor=90)), (0, 0, 0), (0, 0, 0))
    assert not c.ok and tr.counts["vendor_backwards"] == 1


def test_数值冻结时间前进_站着判不了_自报在动才INVALID():
    """负责人 B7:数值冻结但时间前进的风险进契约测试。"""
    tr, _ = _tr()
    for i in range(1, 12):
        c = tr.feed(parse_wire(ev(cb=i, fwd=i, vendor=i * 20)), (1.0, 2.0, 0.0), (0, 0, 0))
    assert c.ok and c.items["motion_consistency"] == "UNKNOWN"      # 站着:单源判不了
    assert tr.counts["values_frozen_time_advancing"] == 10
    tr2, _ = _tr()
    for i in range(1, 12):
        c = tr2.feed(parse_wire(ev(cb=i, fwd=i, vendor=i * 20)), (1.0, 2.0, 0.0), (0.5, 0, 0))
    assert c.items["motion_consistency"] == "INVALID"               # 说在走,位姿不动
    assert c.items["physical_capture"] == "UNKNOWN"


def test_四项分开记_新鲜度看代理收到时刻():
    tr, t = _tr()
    t["now"] = 0
    tr.feed(parse_wire(ev(cb=1, fwd=1, vendor=10)), (0, 0, 0), (0, 0, 0))
    t["now"] = 10_000
    c = tr.feed(parse_wire(ev(cb=2, fwd=2, vendor=20)), (0.1, 0, 0), (0, 0, 0))
    assert set(c.items) == {"time_freshness", "estimator_update", "physical_capture",
                            "motion_consistency"}
    assert c.items["time_freshness"] == "VALID"
    t["now"] = 10_000 + 2_000_000_000
    assert tr.freshness() == "STALE"


# ------------------------------------------------------------------ 新旧协议


def test_旧旁路帧_没有ev_照常解():
    f = decode_frame('{"t":"odom","x":1,"y":2,"yaw":0.5,"ts_ms":123}')
    assert f == OdomFrame(x=1.0, y=2.0, yaw=0.5, ts_ms=123)
    assert f.ev is None and f.ev_error == ""


def test_新旁路帧_带ev():
    f = decode_frame(json.dumps({"t": "odom", "x": 1, "y": 2, "yaw": 0.5, "ts_ms": 1000,
                                 "ev": ev(cb=7, fwd=2, thr=5, vendor=1_000_123_456)}))
    assert isinstance(f.ev, SidecarOdomIdent)
    assert f.ev.vendor_ns == 1_000_123_456 and f.ev.cb_seq == 7


def test_ev坏了_里程照收_记原因():
    f = decode_frame(json.dumps({"t": "odom", "x": 1, "ev": ev(cb=7, fwd=2, thr=1)}))
    assert f.x == 1.0 and f.ev is None and "fwd_seq + throttled" in f.ev_error
    f = decode_frame(json.dumps({"t": "odom", "x": 1, "ev": "nope"}))
    assert f.ev is None and f.ev_error


# ------------------------------------------------------------------ 回放工具


def _tool():
    spec = importlib.util.spec_from_file_location("oer", ROOT / "tools" / "odom_evidence_replay.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _raw(n, *, vendor, steady0=10**12, period_ns=10_000_000, wall_jump_at=None):
    rows = []
    for i in range(n):
        st = steady0 + i * period_ns
        wall = 1_700_000_000 * 10**9 + i * period_ns + (
            300_000_000 if wall_jump_at is not None and i >= wall_jump_at else 0)
        rows.append({"epoch": "e", "cb_seq": i + 1, "vendor_ns": vendor(i, st, wall),
                     "steady_ns": st, "wall_ns": wall})
    return rows


def test_回放_厂家时间跟旁路单调钟同源_候选(tmp_path):
    m = _tool()
    rep = m.raw_report(_raw(500, vendor=lambda i, st, w: st - 7_000_000, wall_jump_at=250))
    d = rep["per_epoch"]["e"]
    assert d["clock_candidate"] == "same_as_steady_or_synced" and rep["verdict"] == "UNVERIFIED"
    assert d["vendor_rate_hz_candidate"] == 100.0 and d["cb_gaps"] == 0


def test_回放_厂家时间是墙钟_跟着跳(tmp_path):
    m = _tool()
    rep = m.raw_report(_raw(500, vendor=lambda i, st, w: w, wall_jump_at=250))
    d = rep["per_epoch"]["e"]
    assert d["wall_jumps"] == 1 and d["clock_candidate"] == "same_as_wall"


def test_回放_重复与倒退都数出来(tmp_path):
    m = _tool()
    rows = _raw(100, vendor=lambda i, st, w: st)
    rows[50]["vendor_ns"] = rows[49]["vendor_ns"]
    rows[70]["vendor_ns"] = rows[69]["vendor_ns"] - 5
    d = m.raw_report(rows)["per_epoch"]["e"]
    assert d["vendor_repeats"] == 1 and d["vendor_backwards"] == 1


def test_回放_帧文件_新旧混合(tmp_path):
    m = _tool()
    fr = tmp_path / "f.jsonl"
    lines = [{"t": "odom", "x": 0, "ts_ms": 1}]                       # 旧帧
    for i in range(1, 6):
        lines.append({"rx_mono_ns": i * 50_000_000,
                      "frame": {"t": "odom", "x": i * 0.1, "vx": 0.2,
                                "ev": ev(cb=i * 2 + (2 if i >= 4 else 0),
                                         fwd=i + (1 if i >= 4 else 0),
                                         thr=i + (1 if i >= 4 else 0), vendor=i * 20_000_000)}})
    fr.write_text("".join(json.dumps(x) + "\n" for x in lines))
    out = tmp_path / "r.json"
    assert m.main(["--frames", str(fr), "--out", str(out)]) == 0
    r = json.loads(out.read_text())["frames"]
    assert r["n"] == 6 and r["with_ev"] == 5 and r["link_lost"] == 1
    assert r["level_without_record"] == "vendor_unverified"


# ------------------------------------------------------------------ 旁路计数(C++)


def test_旁路计数_cpp(tmp_path):
    cxx = shutil.which("g++")
    if cxx is None:
        pytest.skip("没有 g++")
    exe = tmp_path / "test_odom_evidence"
    subprocess.run([cxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", "-o",
                    str(exe), str(ROOT / "motion" / "test_odom_evidence.cpp")], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stdout
