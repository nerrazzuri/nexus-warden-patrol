"""三维定位 P0 第 4 轮 G:通用位姿证据接口(只定接口、不融合)。"""
from __future__ import annotations

import pytest

from nexwar_contract.pose_evidence import KINDS, SCHEMA, parse, usable


def _w(**over):
    d = {"schema": SCHEMA, "kind": "rtk", "source_id": "um982#1", "robot_model": "d1ultra",
         "stamp_ns": 1, "stamp_kind": "source", "frame_id": "map", "pose": [1.0, 2.0, 0.1],
         "covariance": [0.01, 0, 0, 0, 0.01, 0, 0, 0, 0.001], "map_digest": "D1",
         "session": 3, "backend_epoch": "e", "items": {k: "VALID" for k in (
             "identity", "freshness", "integrity", "calibration")}}
    d.update(over)
    return d


def test_各种来源同一个形状_来回不变():
    for k in KINDS:
        ev = parse(_w(kind=k))
        assert parse(ev.to_wire()) == ev


@pytest.mark.parametrize("over", [{"kind": "gps_magic"}, {"robot_model": "d1edu"},
                                  {"stamp_kind": "guess"}, {"items": {"identity": "OK"}},
                                  {"pose": [1.0, float("nan"), 0.0]}, {"covariance": [1.0]},
                                  {"schema": "x"}])
def test_不认识的种类_机型_时间口径_状态_非有限数_都拒(over):
    with pytest.raises(ValueError):
        parse(_w(**over))


def test_能不能用_机型地图会话分项都要对上():
    ev = parse(_w())
    assert usable(ev, robot_model="d1ultra", map_digest="D1", session=3) == (True, [])
    bad = [usable(ev, robot_model="d1max", map_digest="D1", session=3),
           usable(ev, robot_model="d1ultra", map_digest="D2", session=3),
           usable(ev, robot_model="d1ultra", map_digest="D1", session=4),
           usable(parse(_w(stamp_kind="read")), robot_model="d1ultra", map_digest="D1",
                  session=3),
           usable(parse(_w(items={"identity": "VALID"})), robot_model="d1ultra",
                  map_digest="D1", session=3)]
    assert all(not ok and why for ok, why in bad)
