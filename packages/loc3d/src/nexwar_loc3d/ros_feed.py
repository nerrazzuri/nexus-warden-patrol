"""在线来源的 ROS 订阅(机器人上;**本轮没在 ROS 里跑过:NOT_RUN**)。

只订阅、只往 :class:`~nexwar_loc3d.sources.RingSource` 里放:雷达帧存雷达系点(安装外参在请求时
按地图的 ``frames.json`` 才转),里程取报文头时间。QoS 用 best-effort、深度 2,跟生产感知节点
一样,不跟定位器抢。
"""
from __future__ import annotations

import json
import math
import threading
from typing import Any

import numpy as np


class ObservedLink:
    """SRC-02:把旁听节点的采集身份(``/sensors/<id>/capture``)配到缓冲里的雷达帧上(observed 级)。

    配对有界、不等待(:class:`nexwar_contract.sensor_evidence.Pairer`):身份先到 → 点云到时直接带上;
    点云先到 → 照常进缓冲,身份到了再按报文头时间补上;等不到就一直是「没有身份」。
    **只填 ``observed``,不碰 ``native``**:物理采集照旧 UNKNOWN。"""

    def __init__(self, ring: Any, sensor_id: str, *, max_wait_s: float = 0.3,
                 mono_ns: Any = None) -> None:
        import time

        from nexwar_contract.sensor_evidence import Pairer
        self.ring, self.sensor_id = ring, sensor_id
        self.pairer = Pairer(mono_ns=mono_ns or time.monotonic_ns,
                             max_wait_ns=int(max_wait_s * 1e9))
        self.counts: dict[str, int] = {}

    def _n(self, k: str) -> None:
        self.counts[k] = self.counts.get(k, 0) + 1

    def on_cloud(self, hdr_ns: int, pts: Any) -> bool:
        self.pairer.expire()
        got = self.pairer.add_cloud(self.sensor_id, hdr_ns)
        obs = None
        if got is not None and got.ident is not None and got.hdr_stamp_ns == hdr_ns:
            obs = _obs(got.ident)
        return bool(self.ring.push_scan(hdr_ns, pts, seq=None, observed=obs))

    def on_ident_json(self, text: str) -> None:
        from nexwar_contract.errors import ContractError
        from nexwar_contract.sensor_evidence import parse_capture
        try:
            e = parse_capture(json.loads(text))
        except (ContractError, ValueError) as exc:
            self._n(f"bad_ident:{type(exc).__name__}")
            return
        if e.sensor_id != self.sensor_id:
            self._n("other_sensor")                  # 前后雷达分开:别的台的身份不认
            return
        got = self.pairer.add_ident(e)
        if got is not None and got.ident is not None:
            if self.ring.attach_observed(got.hdr_stamp_ns, _obs(got.ident)):
                self._n("attached_late")


def _obs(e: Any) -> dict[str, Any]:
    r = e.ref()
    return {"sensor_id": r.sensor_id, "producer": r.producer, "epoch": r.producer_epoch,
            "seq": r.seq, "hdr_stamp_ns": r.hdr_stamp_ns, "level": r.level}


def start_feed(ring: Any, *, lidar_topic: str, odom_topic: str,
               capture_topic: str = "", sensor_id: str = "front") -> threading.Thread:
    import rclpy
    from nav_msgs.msg import Odometry
    from nexwar_localizer.build import cloud_xyz
    from rclpy.qos import QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import PointCloud2

    rclpy.init(args=None)
    node = rclpy.create_node("nexwar_loc3d_feed")
    qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.BEST_EFFORT)
    link = ObservedLink(ring, sensor_id) if capture_topic else None

    def on_scan(msg: Any) -> None:
        # 不给序号:本地收到计数看不见 DDS 在上游丢的帧(R89 C14),缺帧只按报文头时间间隔判
        h = msg.header.stamp
        pts = np.asarray(cloud_xyz(msg), dtype=float)
        if link is not None:                     # SRC-02:带旁听节点的 observed 身份
            link.on_cloud(h.sec * 10**9 + h.nanosec, pts)
            return
        ring.push_scan(h.sec * 10**9 + h.nanosec, pts,
                       seq=None)                 # recv_ns:本机单调钟(缓冲默认)

    def on_odom(msg: Any) -> None:
        h = msg.header.stamp
        p, q = msg.pose.pose.position, msg.pose.pose.orientation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        ring.push_odom(h.sec * 10**9 + h.nanosec, p.x, p.y, yaw)

    node.create_subscription(PointCloud2, lidar_topic, on_scan, qos)
    node.create_subscription(Odometry, odom_topic, on_odom, qos)
    if link is not None:
        from std_msgs.msg import String
        node.create_subscription(String, capture_topic, lambda m: link.on_ident_json(m.data), 10)
    t = threading.Thread(target=rclpy.spin, args=(node,), daemon=True, name="loc3d-feed")
    t.start()
    return t
