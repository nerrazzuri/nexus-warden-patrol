#!/usr/bin/env python3
"""E-B02-LIO-01 research player: read a field bag READ-ONLY with rosbags, convert /front_lidar to the
Velodyne-style layout FAST-LIO expects (x, y, z, intensity, time[s, relative to scan start] float32, ring uint16;
invalid points dropped; header stamp = scan start, which is what the RoboSense header already is), publish it
with the raw IMU at --rate x real time, and record the candidate's odometry to CSV. Research only.

Usage (system python with ROS sourced):
  play_fl.py --bag BAG --rate 0.5 --odom-topic /Odometry --out traj.csv [--t0 S --dur S]
"""
import argparse, sys, threading, time
sys.path.append("/media/liang/E/navbench-wt/venv-b01/lib/python3.10/site-packages")
from pathlib import Path
import numpy as np
import rclpy
from rclpy.executors import MultiThreadedExecutor
from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
from builtin_interfaces.msg import Time
from nav_msgs.msg import Odometry
from sensor_msgs.msg import Imu, PointCloud2, PointField
from rosbags.highlevel import AnyReader
from rosbags.typesys import Stores, get_typestore

OUT_DT = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("intensity", "<f4"), ("time", "<f4"),
                   ("ring", "<u2"), ("_pad", "<u2")])
FIELDS = [PointField(name=n, offset=o, datatype=d, count=1) for n, o, d in
          (("x", 0, 7), ("y", 4, 7), ("z", 8, 7), ("intensity", 12, 7), ("time", 16, 7), ("ring", 20, 4))]


def stamp(sec_f):
    s = int(sec_f)
    return Time(sec=s, nanosec=int(round((sec_f - s) * 1e9)) % 1_000_000_000)


ROT_Z_DEG = 0.0


def convert(m):
    fmt = {7: "<f4", 4: "<u2", 8: "<f8"}
    dt = np.dtype({"names": [f.name for f in m.fields], "formats": [fmt[f.datatype] for f in m.fields],
                   "offsets": [f.offset for f in m.fields], "itemsize": m.point_step})
    a = np.frombuffer(m.data, dtype=dt)
    ok = np.isfinite(a["x"]) & np.isfinite(a["y"]) & np.isfinite(a["z"]) & (a["x"] ** 2 + a["y"] ** 2 + a["z"] ** 2 > 0.01)
    a = a[ok]
    t0 = float(a["timestamp"].min())
    o = np.zeros(len(a), OUT_DT)
    for k in ("x", "y", "z", "intensity"):
        o[k] = a[k]
    if ROT_Z_DEG:
        # research preprocessing (R-LIO, LIO-SAM): rotate about the lidar's own z (spin) axis; rings unchanged,
        # azimuth shifted uniformly. Used to keep gravity off the x axis (pitch 90 deg Euler singularity).
        c, s_ = np.cos(np.radians(ROT_Z_DEG)), np.sin(np.radians(ROT_Z_DEG))
        o["x"], o["y"] = c * a["x"] - s_ * a["y"], s_ * a["x"] + c * a["y"]
    o["time"] = (a["timestamp"] - t0).astype("<f4")
    o["ring"] = a["ring"]
    pc = PointCloud2()
    pc.header.stamp = stamp(t0)
    pc.header.frame_id = m.header.frame_id
    pc.height, pc.width = 1, len(o)
    pc.fields, pc.is_bigendian, pc.point_step = FIELDS, False, OUT_DT.itemsize
    pc.row_step, pc.is_dense = OUT_DT.itemsize * len(o), True
    pc.data = o.tobytes()
    return pc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", required=True)
    ap.add_argument("--rate", type=float, default=0.5)
    ap.add_argument("--lidar", default="/front_lidar")
    ap.add_argument("--imu", default="/front_lidar/imu")
    ap.add_argument("--out-lidar", default="/fl/points")
    ap.add_argument("--out-imu", default="/fl/imu")
    ap.add_argument("--odom-topic", default="/Odometry")
    ap.add_argument("--out", required=True)
    ap.add_argument("--t0", type=float, default=0.0, help="skip this many seconds from bag start")
    ap.add_argument("--dur", type=float, default=0.0, help="play only this long (0 = to the end)")
    ap.add_argument("--warmup", type=float, default=3.0)
    ap.add_argument("--odom-best-effort", action="store_true", help="subscribe the odometry best-effort (LIO-SAM)")
    ap.add_argument("--rot-z-deg", type=float, default=0.0, help="rotate cloud about lidar z (research preprocessing)")
    ap.add_argument("--acc-scale", type=float, default=1.0,
                    help="multiply IMU acceleration (built-in IMU reports g; LIO-SAM needs m/s^2: 9.80511). Recorded.")
    a = ap.parse_args()
    global ROT_Z_DEG
    ROT_Z_DEG = a.rot_z_deg
    rclpy.init()
    node = rclpy.create_node("navbench_lio_player")
    qos = QoSProfile(depth=2000, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST)
    pub_l = node.create_publisher(PointCloud2, a.out_lidar, qos)
    pub_i = node.create_publisher(Imu, a.out_imu, qos)
    rows, lock = [], threading.Lock()

    def on_odom(m):
        p, q = m.pose.pose.position, m.pose.pose.orientation
        with lock:
            rows.append((m.header.stamp.sec + m.header.stamp.nanosec * 1e-9, p.x, p.y, p.z, q.x, q.y, q.z, q.w,
                         time.monotonic()))
    sub_qos = qos if not a.odom_best_effort else QoSProfile(depth=2000, reliability=ReliabilityPolicy.BEST_EFFORT,
                                                           history=HistoryPolicy.KEEP_LAST)
    node.create_subscription(Odometry, a.odom_topic, on_odom, sub_qos)
    ex = MultiThreadedExecutor(2)
    ex.add_node(node)
    th = threading.Thread(target=ex.spin, daemon=True)
    th.start()
    time.sleep(a.warmup)
    npub = node.count_publishers(a.odom_topic)
    if npub != 1:
        print(f"ABORT: {npub} publishers on {a.odom_topic} (expected exactly the candidate)")
        rclpy.shutdown()
        sys.exit(4)
    stats = {"lidar": 0, "imu": 0, "late_s_max": 0.0, "convert_ms": []}
    with AnyReader([Path(a.bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        conns = [c for c in rd.connections if c.topic in (a.lidar, a.imu)]
        bag_t0 = None
        wall0 = None
        for con, t, raw in rd.messages(connections=conns):
            tb = t * 1e-9
            if bag_t0 is None:
                bag_t0 = tb
            rel = tb - bag_t0
            if rel < a.t0:
                continue
            if a.dur and rel > a.t0 + a.dur:
                break
            if wall0 is None:
                wall0 = time.monotonic() - (rel - a.t0) / a.rate
            due = wall0 + (rel - a.t0) / a.rate
            m = rd.deserialize(raw, con.msgtype)
            if con.topic == a.lidar:
                c0 = time.perf_counter()
                out = convert(m)
                stats["convert_ms"].append((time.perf_counter() - c0) * 1e3)
            else:
                out = Imu()
                out.header.stamp = Time(sec=m.header.stamp.sec, nanosec=m.header.stamp.nanosec)
                out.header.frame_id = m.header.frame_id
                for f in ("x", "y", "z"):
                    setattr(out.linear_acceleration, f, getattr(m.linear_acceleration, f) * a.acc_scale)
                    setattr(out.angular_velocity, f, getattr(m.angular_velocity, f))
                o = m.orientation
                out.orientation.x, out.orientation.y, out.orientation.z, out.orientation.w = o.x, o.y, o.z, o.w
            now = time.monotonic()
            if due > now:
                time.sleep(due - now)
            else:
                stats["late_s_max"] = max(stats["late_s_max"], now - due)
            (pub_l if con.topic == a.lidar else pub_i).publish(out)
            stats["lidar" if con.topic == a.lidar else "imu"] += 1
    time.sleep(3.0)
    with lock:
        r = list(rows)
    Path(a.out).write_text("t,x,y,z,qx,qy,qz,qw,wall\n" + "".join(",".join(f"{v:.9f}" for v in row) + "\n" for row in r))
    cm = np.array(stats["convert_ms"]) if stats["convert_ms"] else np.array([0.0])
    print(f"published lidar={stats['lidar']} imu={stats['imu']} odom_rows={len(r)} "
          f"late_s_max={stats['late_s_max']:.3f} convert_ms_median={np.median(cm):.1f} p95={np.percentile(cm, 95):.1f}")
    ex.shutdown()
    node.destroy_node()
    rclpy.shutdown()


if __name__ == "__main__":
    main()
