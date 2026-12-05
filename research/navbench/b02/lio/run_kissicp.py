#!/usr/bin/env python3
"""E-B02-LIO-01: KISS-ICP 1.3.0 (PyPI, MIT; lidar-only, no IMU) on a field bag, offline and deterministic.
Reads the bag READ-ONLY, drops invalid points, deskews with per-point timestamps normalised to [0, 1] per scan,
writes the same CSV layout as play_fl.py (stamp = scan start). Defaults except min_range 0.5 m (body) and
2 threads. Not tuned. Usage: run_kissicp.py --bag BAG --out traj.csv
"""
import argparse, time
from pathlib import Path
import numpy as np
from rosbags.highlevel import AnyReader
from rosbags.typesys import Stores, get_typestore
from kiss_icp import config
from kiss_icp.kiss_icp import KissICP
from scipy.spatial.transform import Rotation


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", required=True)
    ap.add_argument("--lidar", default="/front_lidar")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cfg = config.load_config(None)
    cfg.data.min_range = 0.5
    cfg.registration.max_num_threads = 2
    k = KissICP(cfg)
    rows, ms = [], []
    fmt = {7: "<f4", 4: "<u2", 8: "<f8"}
    with AnyReader([Path(a.bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        conns = [c for c in rd.connections if c.topic == a.lidar]
        for con, _, raw in rd.messages(connections=conns):
            m = rd.deserialize(raw, con.msgtype)
            dt = np.dtype({"names": [f.name for f in m.fields], "formats": [fmt[f.datatype] for f in m.fields],
                           "offsets": [f.offset for f in m.fields], "itemsize": m.point_step})
            p = np.frombuffer(m.data, dtype=dt)
            ok = np.isfinite(p["x"]) & np.isfinite(p["y"]) & np.isfinite(p["z"]) & (p["x"] ** 2 + p["y"] ** 2 + p["z"] ** 2 > 0.01)
            p = p[ok]
            xyz = np.stack([p["x"], p["y"], p["z"]], 1).astype(np.float64)
            ts = p["timestamp"]
            t0, span = float(ts.min()), float(ts.max() - ts.min())
            tn = (ts - t0) / span if span > 0 else np.zeros(len(ts))
            c0 = time.perf_counter()
            k.register_frame(xyz, tn)
            ms.append((time.perf_counter() - c0) * 1e3)
            T = k.last_pose
            q = Rotation.from_matrix(T[:3, :3]).as_quat()
            rows.append((t0, *T[:3, 3], *q, 0.0))
    Path(a.out).write_text("t,x,y,z,qx,qy,qz,qw,wall\n" + "".join(",".join(f"{v:.9f}" for v in r) + "\n" for r in rows))
    ms = np.array(ms)
    print(f"frames={len(rows)} register_ms median={np.median(ms):.1f} p95={np.percentile(ms, 95):.1f}")


if __name__ == "__main__":
    main()
