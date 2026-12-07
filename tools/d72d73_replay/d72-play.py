"""按录包到达顺序、按录包时间节奏,发 /front_lidar、/front_lidar/imu 的原始字节(不解码不改)。"""
import sqlite3, sys, time, rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from rclpy.serialization import serialize_message  # noqa: F401 (检查可用)
from sensor_msgs.msg import PointCloud2, Imu
db, t0, dur = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
import os; RATE = float(os.environ.get("RATE", "1.0"))
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
tmin = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
lo, hi = int(tmin + t0 * 1e9), int(tmin + (t0 + dur) * 1e9)
rclpy.init(); n = Node("d72_play")
q = QoSProfile(depth=1000, reliability=ReliabilityPolicy.RELIABLE)
pubs = {tid["/front_lidar"]: n.create_publisher(PointCloud2, "/front_lidar", q),
        tid["/front_lidar/imu"]: n.create_publisher(Imu, "/front_lidar/imu", q)}
time.sleep(2.0)
rows = con.execute("SELECT timestamp, topic_id, data FROM messages WHERE topic_id IN (?, ?) "
                   "AND timestamp >= ? AND timestamp < ? ORDER BY timestamp",
                   (tid["/front_lidar"], tid["/front_lidar/imu"], lo, hi))
start_w, first = time.monotonic(), None
cnt = {}
for ts, k, raw in rows:
    if first is None:
        first = ts
    lag = (ts - first) / 1e9 / RATE - (time.monotonic() - start_w)
    if lag > 0:
        time.sleep(lag)
    pubs[k].publish(bytes(raw))
    cnt[k] = cnt.get(k, 0) + 1
print({"published": cnt, "wall": round(time.monotonic() - start_w, 1)}, flush=True)
