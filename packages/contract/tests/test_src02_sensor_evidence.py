"""SRC-02 公共契约:采集身份、等级、配对(乱序 / 丢失 / 重复 / 跨 epoch / 时间戳冲突)、派生引用。"""
from __future__ import annotations

import pytest

from nexwar_contract.errors import ContractError
from nexwar_contract.sensor_evidence import (
    CaptureIdent,
    ConsumeRef,
    Derived,
    Pairer,
    SensorClock,
    SeqCheck,
    clock_from_record,
    parse_capture,
)


def cap(seq=1, hdr=1000, *, sid="front", epoch="t1", producer="tap", level="observed", **kw):
    d = dict(sensor_id=sid, device_id=f"install:{sid}", identity_source="install_registration",
             producer=producer, producer_epoch=epoch, seq=seq, hdr_stamp_ns=hdr,
             stamp_clock="lidar_clock_unverified", level=level)
    d.update(kw)
    return CaptureIdent(**d)


# ------------------------------------------------------------------ 契约 / 等级


@pytest.mark.parametrize("lv", ["driver", "physical", "unknown"])
def test_旁听节点只能是observed(lv):
    with pytest.raises(ContractError):
        cap(level=lv)


def test_driver级要硬件时间和丢包数_physical要时钟核实():
    with pytest.raises(ContractError):
        cap(producer="driver", level="driver")
    d = cap(producer="driver", level="driver", hw_stamp_ns=(1, 2), pkt_lost=0)
    assert d.level == "driver"
    with pytest.raises(ContractError):
        cap(producer="driver", level="physical", hw_stamp_ns=(1, 2), pkt_lost=0)
    with pytest.raises(ContractError):   # 标签写着没核实,不能标 clock_verified
        cap(producer="driver", level="physical", hw_stamp_ns=(1, 2), pkt_lost=0,
            clock_verified=True)
    p = cap(producer="driver", level="physical", hw_stamp_ns=(1, 2), pkt_lost=0,
            clock_verified=True, stamp_clock="lidar_ptp_locked")
    assert p.level == "physical"


def test_时钟核实记录_要语义偏移漂移同步误差界():
    rec = {"record_id": "lc-1", "sensor_id": "front", "device_id": "SN-TEST-ONLY",
           "method": "ptp_lock_log+offset_fit", "time": "2026-12-11T10:00:00Z",
           "record_sha256": "cd" * 32, "clock": "lidar_ptp_locked", "offset_ns": 120,
           "drift_ppm": 0.4, "sync_bound_ns": 500_000}
    c = clock_from_record(rec)
    assert c.verified and c.sync_bound_ns == 500_000
    for k, v in (("sync_bound_ns", 0), ("drift_ppm", "x"), ("method", "todo"),
                 ("record_sha256", "0" * 64)):
        with pytest.raises(ContractError):
            clock_from_record(dict(rec, **{k: v}))
    with pytest.raises(ContractError):
        clock_from_record({k: v for k, v in rec.items() if k != "offset_ns"})
    with pytest.raises(ContractError):
        SensorClock("lidar_ptp_locked")


def test_线上来回():
    e = cap(seq=3, hdr=5, digest="ab", n_pts=10)
    assert parse_capture(e.to_wire()) == e
    with pytest.raises(ContractError):
        parse_capture({"schema": "x"})


def test_身份来源只认两种_前后雷达分开():
    with pytest.raises(ContractError):
        cap(identity_source="guessed")
    assert cap(sid="front").key != cap(sid="rear").key


# ------------------------------------------------------------------ 配对


def _pairer(wait=100):
    t = {"now": 0}
    return Pairer(mono_ns=lambda: t["now"], max_wait_ns=wait, max_pending=4), t


def test_配对_身份先到或点云先到都行():
    p, _ = _pairer()
    assert p.add_ident(cap(1, 1000)) is None
    got = p.add_cloud("front", 1000)
    assert got.ident is not None and got.ident.seq == 1
    assert p.add_cloud("front", 2000) is None
    got = p.add_ident(cap(2, 2000))
    assert got.ident.seq == 2 and got.hdr_stamp_ns == 2000


def test_配对_等不到身份_到点交回unknown_不阻塞():
    p, t = _pairer(wait=100)
    p.add_cloud("front", 1000)
    t["now"] = 99
    assert p.expire() == []
    t["now"] = 100
    out = p.expire()
    assert len(out) == 1 and out[0].ident is None and out[0].ref.level == "unknown"
    assert out[0].ref.seq == 0                                    # 不编号
    assert p.add_ident(cap(1, 1000)) is None                      # 迟到的身份不再配
    assert p.counts["late_or_conflict"] == 1


def test_配对_身份等不到点云_过期丢弃计数():
    p, t = _pairer(wait=100)
    p.add_ident(cap(1, 1000))
    t["now"] = 200
    assert p.expire() == [] and p.counts["cloud_missing"] == 1


def test_配对_重复身份_重复点云():
    p, _ = _pairer()
    p.add_ident(cap(1, 1000))
    assert p.add_ident(cap(1, 1000)) is None and p.counts["duplicate"] == 1
    p.add_cloud("front", 1000)
    dup = p.add_cloud("front", 1000)
    assert dup.ident is None and dup.why == "cloud_duplicate"


def test_配对_同一报文头两条不同身份_冲突不认():
    p, _ = _pairer()
    p.add_cloud("front", 1000)
    p2, _ = _pairer()
    p2.add_ident(cap(1, 1000))
    got = p2.add_ident(cap(2, 1000))
    assert got is None and p2.counts["stamp_conflict"] == 1
    assert p2.add_cloud("front", 1000).ident is None              # 冲突之后这一帧没有身份


def test_配对_跨epoch_旧epoch迟到的不认():
    p, _ = _pairer()
    p.add_cloud("front", 1000)
    assert p.add_ident(cap(9, 1000, epoch="t1")).ident.seq == 9
    p.add_cloud("front", 2000)
    assert p.add_ident(cap(1, 2000, epoch="t2")).ident.producer_epoch == "t2"   # 重启:新 epoch
    p.add_cloud("front", 3000)
    assert p.add_ident(cap(10, 3000, epoch="t1")) is None                     # 旧 epoch 迟到
    assert p.counts["stale_epoch"] == 1 and p.counts["new_epoch"] == 1


def test_配对_有界_满了挤掉最老的交回unknown():
    p, _ = _pairer()
    out = [p.add_cloud("front", h) for h in range(1, 7)]
    over = [o for o in out if o is not None]
    assert len(over) == 2 and all(o.why == "overflow" and o.ident is None for o in over)
    for h in range(10, 20):
        p.add_ident(cap(h, h))
    assert sum(len(v) for v in p._idents.values()) <= 4


def test_配对_前后雷达同一报文头不串():
    p, _ = _pairer()
    p.add_cloud("front", 1000)
    p.add_cloud("rear", 1000)
    a = p.add_ident(cap(1, 1000, sid="rear"))
    b = p.add_ident(cap(1, 1000, sid="front"))
    assert a.sensor_id == "rear" and a.ident.sensor_id == "rear"
    assert b.sensor_id == "front" and b.ident.sensor_id == "front"


# ------------------------------------------------------------------ 序号 / 派生 / D72 形状


def test_序号_跳号重复倒退():
    s = SeqCheck()
    assert [s.feed(cap(i)) for i in (1, 2, 5, 5, 3)] == ["first", "ok", "gap", "duplicate",
                                                       "backwards"]
    assert s.counts["gap_frames"] == 2
    assert s.feed(cap(1, epoch="t2")) == "first"                   # 新 epoch 重新数


def test_派生数据保留原始引用_等级取最低():
    f, r = cap(1, 1000).ref(), cap(1, 1000, sid="rear").ref()
    from nexwar_contract.sensor_evidence import unknown_ref
    d = Derived("3d_to_2d", (f, r))
    assert d.level == "observed" and [x.sensor_id for x in d.leaves()] == ["front", "rear"]
    d2 = Derived("merge", (d, unknown_ref("front", 2000)))
    assert d2.level == "unknown" and len(d2.leaves()) == 3
    c = ConsumeRef("nav2d", "e", (d2,), 1, "mono")
    assert c.level == "unknown" and len(c.leaves()) == 3
    with pytest.raises(ContractError):
        Derived("x", ())


def test_D72形状_公共来源的号不由引擎另编():
    r = cap(7, 1234).ref(reuse=True).to_d72()
    assert r == {"stream": "lidar:front", "seq": 7, "t_first_ns": 1234, "t_last_ns": 1234,
                 "reuse": True, "producer": "tap", "epoch": "t1", "level": "observed"}
