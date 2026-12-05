"""E-B01-BAND-01 bag helpers (research only): read small topics with rosbags into numpy arrays.

All times returned are bag RECEIVE timestamps (recorder system clock, ns -> s), never header stamps:
header stamps use the vendor-board clock (offset ~ -19.88 Ms, varies per day)."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from rosbags.highlevel import AnyReader
from rosbags.typesys import Stores, get_typestore

TS = get_typestore(Stores.ROS2_HUMBLE)


def _yaw(q) -> float:
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))


def read_odom(bag: Path, topic: str = "/odom/mc_odom") -> dict[str, np.ndarray]:
    """-> dict of arrays: t (receive s), hs (header s), x, y, yaw, vx, vy, wz (twist as recorded)."""
    rows = []
    with AnyReader([Path(bag)], default_typestore=TS) as r:
        cs = [c for c in r.connections if c.topic == topic]
        for c, t, raw in r.messages(connections=cs):
            m = r.deserialize(raw, c.msgtype)
            p, tw = m.pose.pose, m.twist.twist
            rows.append((t / 1e9, m.header.stamp.sec + m.header.stamp.nanosec * 1e-9,
                         p.position.x, p.position.y, _yaw(p.orientation),
                         tw.linear.x, tw.linear.y, tw.angular.z))
    a = np.array(rows, float).reshape(-1, 8)
    return {k: a[:, i] for i, k in enumerate(("t", "hs", "x", "y", "yaw", "vx", "vy", "wz"))}


def read_twist(bag: Path, topic: str = "/cmd_vel_nav") -> dict[str, np.ndarray]:
    rows = []
    with AnyReader([Path(bag)], default_typestore=TS) as r:
        cs = [c for c in r.connections if c.topic == topic]
        for c, t, raw in r.messages(connections=cs):
            m = r.deserialize(raw, c.msgtype)
            rows.append((t / 1e9, m.linear.x, m.linear.y, m.angular.z))
    a = np.array(rows, float).reshape(-1, 4)
    return {k: a[:, i] for i, k in enumerate(("t", "vx", "vy", "wz"))}


def read_imu_gyro(bag: Path, topic: str) -> dict[str, np.ndarray]:
    rows = []
    with AnyReader([Path(bag)], default_typestore=TS) as r:
        cs = [c for c in r.connections if c.topic == topic]
        for c, t, raw in r.messages(connections=cs):
            m = r.deserialize(raw, c.msgtype)
            g = m.angular_velocity
            rows.append((t / 1e9, g.x, g.y, g.z))
    a = np.array(rows, float).reshape(-1, 4)
    return {k: a[:, i] for i, k in enumerate(("t", "gx", "gy", "gz"))}


def bag_span(bag: Path) -> tuple[float, float]:
    with AnyReader([Path(bag)], default_typestore=TS) as r:
        return r.start_time / 1e9, r.end_time / 1e9
