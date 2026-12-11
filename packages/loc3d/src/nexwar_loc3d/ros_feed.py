"""在线来源的 ROS 订阅(机器人上;**本轮没在 ROS 里跑过:NOT_RUN**)。

只订阅、只往 :class:`~nexwar_loc3d.sources.RingSource` 里放:雷达帧存雷达系点(安装外参在请求时
按地图的 ``frames.json`` 才转),里程取报文头时间。QoS 用 best-effort、深度 2,跟生产感知节点
一样,不跟定位器抢。
"""
from __future__ import annotations

import math
import threading
from typing import Any

import numpy as np


def start_feed(ring: Any, *, lidar_topic: str, odom_topic: str) -> threading.Thread:
    import rclpy
    from nav_msgs.msg import Odometry
    from nexwar_localizer.build import cloud_xyz
    from rclpy.qos import QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import PointCloud2

    rclpy.init(args=None)
    node = rclpy.create_node("nexwar_loc3d_feed")
    qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.BEST_EFFORT)

    def on_scan(msg: Any) -> None:
        # 不给序号:本地收到计数看不见 DDS 在上游丢的帧(R89 C14),缺帧只按报文头时间间隔判
        h = msg.header.stamp
        pts = np.asarray(cloud_xyz(msg), dtype=float)
        ring.push_scan(h.sec * 10**9 + h.nanosec, pts,
                       recv_ns=node.get_clock().now().nanoseconds, seq=None)

    def on_odom(msg: Any) -> None:
        h = msg.header.stamp
        p, q = msg.pose.pose.position, msg.pose.pose.orientation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        ring.push_odom(h.sec * 10**9 + h.nanosec, p.x, p.y, yaw)

    node.create_subscription(PointCloud2, lidar_topic, on_scan, qos)
    node.create_subscription(Odometry, odom_topic, on_odom, qos)
    t = threading.Thread(target=rclpy.spin, args=(node,), daemon=True, name="loc3d-feed")
    t.start()
    return t
