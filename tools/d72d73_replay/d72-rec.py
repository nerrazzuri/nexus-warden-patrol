import json, sys, time, rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from nav_msgs.msg import Odometry
from std_msgs.msg import String
out = open(sys.argv[1], "w")
rclpy.init(); n = Node("d72_rec")
q = QoSProfile(depth=1000, reliability=ReliabilityPolicy.RELIABLE)
def od(m):
    out.write(json.dumps({"k": "odom", "rx": time.monotonic_ns(),
        "stamp_ns": m.header.stamp.sec * 10**9 + m.header.stamp.nanosec,
        "p": [m.pose.pose.position.x, m.pose.pose.position.y, m.pose.pose.position.z]}) + "\n")
def si(m):
    out.write(json.dumps({"k": "ident", "rx": time.monotonic_ns(), "d": json.loads(m.data)}) + "\n")
n.create_subscription(Odometry, "/lio/odom", od, q)
n.create_subscription(String, "/lio/src_ident", si, q)
try:
    rclpy.spin(n)
except Exception:
    pass
finally:
    out.flush()
