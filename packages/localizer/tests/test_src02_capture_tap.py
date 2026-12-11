"""SRC-02 旁听节点核心 + 离线录包引用链(合成数据流,不要 ROS / 录包库)。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest
from nexwar_localizer.capture_tap import TapCore, TapSensor, cloud_digest

ROOT = Path(__file__).resolve().parents[3]
S = [TapSensor("front", "/front_lidar", "install:front"),
     TapSensor("rear", "/rear_lidar", "install:rear")]


def test_前后雷达分开发号_都只有observed():
    t = TapCore(S, epoch="e")
    a = [t.on_cloud("front", h, np.zeros((5, 3))) for h in (100, 200, 300)]
    b = [t.on_cloud("rear", h, np.zeros((5, 3))) for h in (100, 200)]
    assert [x.seq for x in a] == [1, 2, 3] and [x.seq for x in b] == [1, 2]
    assert {x.level for x in a + b} == {"observed"} and {x.producer for x in a + b} == {"tap"}
    assert a[0].key != b[0].key


def test_同一报文头重发不另发号_负时间戳不发():
    t = TapCore(S, epoch="e")
    assert t.on_cloud("front", 100, digest="d", n_pts=1).seq == 1
    assert t.on_cloud("front", 100, digest="d", n_pts=1) is None
    assert t.on_cloud("front", -1, digest="d", n_pts=1) is None
    assert t.counts == {"resend": 1, "neg_stamp": 1}


def test_配置要分开且不重复():
    with pytest.raises(ValueError):
        TapCore([S[0], S[0]])
    with pytest.raises(ValueError):
        TapCore([])


def test_内容摘要_内容同摘要同():
    p = np.random.default_rng(0).normal(size=(500, 3))
    assert cloud_digest(p) == cloud_digest(p.copy()) != cloud_digest(p + 1e-3)


def _tool():
    spec = importlib.util.spec_from_file_location("seb", ROOT / "tools" / "sensor_evidence_bag.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_离线引用链_合成流_唯一可解_不串台_派生带原始引用():
    m = _tool()
    stream = []
    for i in range(200):
        stream.append(("front", 10_000 + i * 100, 1000, f"f{i}"))
        stream.append(("rear", 10_000 + i * 100 + 3, 900, f"r{i}"))
    stream.append(("front", 10_000 + 199 * 100, 1000, "f199"))     # 驱动重发
    rep = m.chain(stream, S, seed=1)
    assert rep["frames_in"] == {"front": 201, "rear": 200}
    assert rep["per_sensor_seq"] == {"front": 200, "rear": 200}
    assert rep["tap_counts"] == {"resend": 1}
    assert rep["leaf_refs"]["unresolved"] == 0 and rep["leaf_refs"]["cross_sensor"] == 0
    assert rep["levels_seen"] == ["observed"]
    assert rep["consumers"]["scan2d_projection"] > 0
    lost = rep["pairer"].get("ident_missing", 0)
    assert rep["leaf_refs"]["by_level"].get("unknown", 0) <= lost + 1
