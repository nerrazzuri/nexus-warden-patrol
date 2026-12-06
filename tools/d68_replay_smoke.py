#!/usr/bin/env python3
"""D68 真录包 smoke:小片段、按到达顺序(因果)喂 :class:`OnlineElevation`,报输出、状态语义、资源。

- 点云 ``/front_lidar``、位姿 ``/nexwar_loc/lio/odom``(Super-LIO,IMU 位姿 →
  用生产 ``slioloc.lidar_pose`` 按参数文件外参换成雷达位姿);
- 关联按 D65 量到的时序:位姿帧头 = 所用那帧点云帧头 + 一个扫描周期;**位姿到了才处理那帧点云**
  (两样都是已经到了的数据,不看未来);对不上的帧跳过、计数;
- 只读录包;不碰生产;小片段(默认 60 s),先在受限单元里跑(调用方 ``systemd-run -p MemoryMax=``)。

用法::

    python tools/d68_replay_smoke.py --bag <录包目录> --t0 330 --dur 60 --out <输出目录>
"""
from __future__ import annotations

import argparse
import collections
import json
import resource
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
from nexwar_localizer import slioloc as L
from nexwar_localizer import superlio as S

from nexwar_agent import geom3d as G
from nexwar_agent import geom3d_online as O

SCAN, POSE = "/front_lidar", "/nexwar_loc/lio/odom"
PERIOD, TOL = 0.1, 0.05


_TS = None


def _de(raw: bytes, typ: str):
    global _TS
    if _TS is None:
        from rosbags.typesys import Stores, get_typestore
        _TS = get_typestore(Stores.ROS2_HUMBLE)
    return _TS.deserialize_cdr(raw, typ)


def _xyz(raw: bytes) -> tuple[float, np.ndarray]:
    m = _de(raw, "sensor_msgs/msg/PointCloud2")
    off = {f.name: f.offset for f in m.fields}
    a = np.frombuffer(m.data.tobytes() if hasattr(m.data, "tobytes") else bytes(m.data),
                      np.uint8).reshape(-1, m.point_step)
    xyz = np.stack([a[:, off[k]:off[k] + 4].copy().view("<f4")[:, 0] for k in "xyz"], 1)
    return m.header.stamp.sec + m.header.stamp.nanosec * 1e-9, xyz.astype(np.float64)


def _odom(raw: bytes) -> tuple[float, tuple, tuple]:
    m = _de(raw, "nav_msgs/msg/Odometry")
    p, q = m.pose.pose.position, m.pose.pose.orientation
    return (m.header.stamp.sec + m.header.stamp.nanosec * 1e-9, (p.x, p.y, p.z),
            (q.x, q.y, q.z, q.w))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--t0", type=float, default=330.0)
    ap.add_argument("--dur", type=float, default=60.0)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--every", type=int, default=50, help="每隔几帧出一张调试图")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    ext = S.extrinsic(S.config_path())
    db = sorted(a.bag.glob("*.db3"))[0]
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
    t_min = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
    lo, hi = int(t_min + a.t0 * 1e9), int(t_min + (a.t0 + a.dur) * 1e9)
    rows = con.execute("SELECT timestamp, topic_id, data FROM messages WHERE topic_id IN (?, ?)"
                       " AND timestamp >= ? AND timestamp < ? ORDER BY timestamp",
                       (tid[SCAN], tid[POSE], lo, hi))
    e = O.OnlineElevation(frame_id="odom")
    scans: collections.deque = collections.deque(maxlen=8)
    st = {"scans": 0, "poses": 0, "unmatched_pose": 0, "frames": [], "cpu_ms": []}
    t_wall = time.time()
    for _t, k, raw in rows:
        if k == tid[SCAN]:
            st["scans"] += 1
            scans.append(_xyz(bytes(raw)))
            continue
        st["poses"] += 1
        ps, pos, q = _odom(bytes(raw))
        hit = [s for s in scans if abs(s[0] - (ps - PERIOD)) <= TOL]
        if not hit:
            st["unmatched_pose"] += 1
            continue
        sh, xyz = hit[-1]
        lp, lq = L.lidar_pose(pos, q, ext)
        c0 = time.process_time()
        f = e.add(t=sh, frame_id="odom", pos=lp, quat=lq, pts=xyz, loc_session=1,
                  map_ref=("poc", "bag"))
        st["cpu_ms"].append((time.process_time() - c0) * 1000)
        if f is not None:
            n = len(st["frames"])
            s = G.summary(f)
            st["frames"].append({"t": round(sh, 3), "observed": s["share"]["observed"],
                                 "upper_bound": s["share"]["upper_bound"],
                                 "p95_step_m": s["p95"]["step_m"],
                                 "p95_slope_deg": s["p95"]["slope_deg"]})
            if n % a.every == 0:
                G.write_pgm(a.out / f"frame_{n:04d}.pgm", f)
            here = f.cell(lp[0], lp[1])
            st["frames"][-1]["judge_here_no_profile"] = O.judge(f, lp[0], lp[1], None)
            st["frames"][-1]["here_state"] = None if here is None else int(f.state[here])
    cpu = sorted(st["cpu_ms"])
    rep = {"bag": str(a.bag), "t0": a.t0, "dur": a.dur, "scans": st["scans"],
           "poses": st["poses"], "unmatched_pose": st["unmatched_pose"],
           "frames_out": len(st["frames"]), "engine": e.stats,
           "cpu_ms_p50_p95_max": [round(cpu[len(cpu) // 2], 1) if cpu else None,
                                  round(cpu[int(len(cpu) * 0.95)], 1) if cpu else None,
                                  round(cpu[-1], 1) if cpu else None],
           "max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
           "wall_s": round(time.time() - t_wall, 1),
           "observed_share_mean": round(float(np.mean([f["observed"] for f in st["frames"]])), 3)
           if st["frames"] else None,
           "upper_bound_any": any(f["upper_bound"] > 0 for f in st["frames"]),
           "judge_no_profile": sorted({f["judge_here_no_profile"] for f in st["frames"]}),
           "version": O.VERSION}
    (a.out / "frames.jsonl").write_text("\n".join(json.dumps(f) for f in st["frames"]))
    (a.out / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    print(json.dumps(rep, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
