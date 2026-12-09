"""D84 播放器(回放构建专用):按录包顺序发 /front_lidar、/front_lidar/imu 的原始字节(不解码、不改)。

比 D72 播放器多:
- **逐条发出日志**(JSONL):seq、话题、录包收录时刻、报文头时戳(从 CDR 头直接读)、字节数、发出时刻
  (CLOCK_MONOTONIC,跟引擎 steady_clock / 记录器同一个钟,可以算数据年龄);
- 收到 SIGINT / SIGTERM 也会写完汇总(发了多少条、墙钟),R89 指出旧播放器被杀时从不打印计数;
- ``--lockstep``(E4):顺序和报文头时戳都不变,每发一帧雷达前等引擎**消费**完上一帧
  (看 /lio/src_ident 的 in_seq),等不到就超时记一笔再发 —— 只拉长墙钟,不丢帧、不重排。这仍然走 DDS,
  跟真实路径**分开标注**。

用法:RATE=1.0 python3 d84-play.py DB T0 DUR OUT_JSONL [--lockstep [--wait 30]]
"""
import json
import os
import signal
import sqlite3
import struct
import sys
import time

import rclpy
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Imu, PointCloud2
from std_msgs.msg import String

db, t0, dur, out_path = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
LOCK = "--lockstep" in sys.argv
WAIT = float(sys.argv[sys.argv.index("--wait") + 1]) if "--wait" in sys.argv else 30.0
RATE = float(os.environ.get("RATE", "1.0"))
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
tmin = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
lo, hi = int(tmin + t0 * 1e9), int(tmin + (t0 + dur) * 1e9)
L, IM = tid["/front_lidar"], tid["/front_lidar/imu"]
name = {L: "lidar", IM: "imu"}
rclpy.init()
n = Node("d84_play")
q = QoSProfile(depth=1000, reliability=ReliabilityPolicy.RELIABLE)
pubs = {L: n.create_publisher(PointCloud2, "/front_lidar", q),
        IM: n.create_publisher(Imu, "/front_lidar/imu", q)}
consumed = {"in_seq": 0}


def _ident(m):
    try:
        c = json.loads(m.data).get("consumed")
        if c:
            consumed["in_seq"] = max(consumed["in_seq"], int(c["in_seq"]))
    except (ValueError, KeyError, TypeError):
        pass


if LOCK:
    n.create_subscription(String, "/lio/src_ident", _ident, q)
out = open(out_path, "w")
cnt = {"lidar": 0, "imu": 0}
st = {"start": time.monotonic(), "stopped_by": "end", "lock_timeouts": 0, "lock_wait_s": 0.0}


def _summary(*_a):
    st["wall"] = round(time.monotonic() - st["start"], 3)
    out.write(json.dumps({"k": "summary", "published": cnt, "rate": RATE, "lockstep": LOCK,
                          **st}) + "\n")
    out.flush()
    print(json.dumps({"published": cnt, **st}), flush=True)


def _sig(sig, _f):
    st["stopped_by"] = signal.Signals(sig).name
    _summary()
    os._exit(0)


signal.signal(signal.SIGINT, _sig)
signal.signal(signal.SIGTERM, _sig)
time.sleep(2.0)
rows = con.execute("SELECT timestamp, topic_id, data FROM messages WHERE topic_id IN (?, ?) "
                   "AND timestamp >= ? AND timestamp < ? ORDER BY timestamp, id", (L, IM, lo, hi))
st["start"] = time.monotonic()
first, shift, seq = None, 0.0, 0
for ts, k, raw in rows:
    raw = bytes(raw)
    if first is None:
        first = ts
    if LOCK and k == L and cnt["lidar"] > 0:
        w0 = time.monotonic()
        while consumed["in_seq"] < cnt["lidar"] and time.monotonic() - w0 < WAIT:
            rclpy.spin_once(n, timeout_sec=0.01)
        waited = time.monotonic() - w0
        st["lock_wait_s"] += waited
        shift += waited
        if consumed["in_seq"] < cnt["lidar"]:
            st["lock_timeouts"] += 1
    lag = (ts - first) / 1e9 / RATE + shift - (time.monotonic() - st["start"])
    if lag > 0:
        time.sleep(lag)
    sec, nsec = struct.unpack_from("<iI", raw, 4)
    seq += 1
    pubs[k].publish(raw)
    cnt[name[k]] += 1
    out.write(json.dumps({"seq": seq, "t": name[k], "bag_ns": ts, "hdr_ns": sec * 10**9 + nsec,
                          "bytes": len(raw), "pub_mono_ns": time.monotonic_ns()}) + "\n")
_summary()
