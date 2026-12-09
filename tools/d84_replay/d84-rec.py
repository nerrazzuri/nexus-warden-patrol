"""D84 记录器:/lio/odom 记位置**和朝向**(R89:D72 记录器只记了位置,航向没法比)、速度;
/lio/src_ident 原样记。收到时刻用 CLOCK_MONOTONIC。用法:python3 d84-rec.py OUT_JSONL"""
import json
import signal
import sys
import time

import rclpy
from nav_msgs.msg import Odometry
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from std_msgs.msg import String

out = open(sys.argv[1], "w")
rclpy.init()
n = Node("d84_rec")
q = QoSProfile(depth=1000, reliability=ReliabilityPolicy.RELIABLE)


def od(m):
    p, o, v = m.pose.pose.position, m.pose.pose.orientation, m.twist.twist.linear
    out.write(json.dumps({"k": "odom", "rx": time.monotonic_ns(),
                          "stamp_ns": m.header.stamp.sec * 10**9 + m.header.stamp.nanosec,
                          "p": [p.x, p.y, p.z], "q": [o.x, o.y, o.z, o.w],
                          "v": [v.x, v.y, v.z]}) + "\n")


def si(m):
    out.write(json.dumps({"k": "ident", "rx": time.monotonic_ns(), "d": json.loads(m.data)}) + "\n")


n.create_subscription(Odometry, "/lio/odom", od, q)
n.create_subscription(String, "/lio/src_ident", si, q)
signal.signal(signal.SIGTERM, lambda *_: (out.flush(), sys.exit(0)))
try:
    rclpy.spin(n)
except (KeyboardInterrupt, SystemExit):
    pass
finally:
    out.flush()
