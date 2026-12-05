#!/usr/bin/env python3
"""E-B02-LIO-01 consistency proxy: candidate trajectory (CSV from play_fl.py) vs the on-robot production LIO
(/nexwar_loc/lio/odom, Super-LIO, read from the bag). NEITHER is ground truth: this reports agreement, not accuracy.

- candidate rows are de-duplicated by stamp (FAST-LIO re-publishes the last pose);
- association: nearest reference stamp within --max-dt;
- rigid (rotation + translation, no scale) Umeyama alignment on positions (the two world frames differ: FAST-LIO's
  world is the first IMU frame, gravity along the lidar's +y; the reference world is the robot's map/odom);
- metrics: candidate's own start-end gap (ROUTE2 is a closed loop: the reference returns within ~0.1 m; a
  reference-free drift proxy, assuming the robot really returned); path lengths on 1 s subsampling (10 Hz jitter
  inflates raw path length); aligned position RMS / max / final; relative displacement difference over --seg metres of reference
  path (RPE-like, as % of segment length); path lengths.
Usage: eval_traj.py --cand traj.csv --bag BAG --out eval.json
"""
import argparse, json, sys
sys.path.append("/media/liang/E/navbench-wt/venv-b01/lib/python3.10/site-packages")
from pathlib import Path
import numpy as np
from rosbags.highlevel import AnyReader
from rosbags.typesys import Stores, get_typestore


def umeyama(A, B):
    """R, t minimising |R A + t - B| (rows are points)."""
    ma, mb = A.mean(0), B.mean(0)
    H = (A - ma).T @ (B - mb)
    U, _, Vt = np.linalg.svd(H)
    D = np.eye(3)
    D[2, 2] = np.sign(np.linalg.det(Vt.T @ U.T))
    R = Vt.T @ D @ U.T
    return R, mb - R @ ma


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cand", required=True)
    ap.add_argument("--bag", required=True)
    ap.add_argument("--ref-topic", default="/nexwar_loc/lio/odom")
    ap.add_argument("--max-dt", type=float, default=0.02)
    ap.add_argument("--seg", type=float, default=10.0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    c = np.loadtxt(a.cand, delimiter=",", skiprows=1)
    _, idx = np.unique(c[:, 0], return_index=True)
    last = {}
    for i, t in enumerate(c[:, 0]):
        last[t] = i
    c = c[sorted(last.values())]
    ref = []
    with AnyReader([Path(a.bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cons = [x for x in rd.connections if x.topic == a.ref_topic]
        for con, _, raw in rd.messages(connections=cons):
            m = rd.deserialize(raw, con.msgtype)
            p = m.pose.pose.position
            ref.append((m.header.stamp.sec + m.header.stamp.nanosec * 1e-9, p.x, p.y, p.z))
    ref = np.array(ref)
    ref = ref[np.argsort(ref[:, 0])]
    j = np.searchsorted(ref[:, 0], c[:, 0])
    j = np.clip(j, 1, len(ref) - 1)
    jj = np.where(np.abs(ref[j - 1, 0] - c[:, 0]) < np.abs(ref[j, 0] - c[:, 0]), j - 1, j)
    ok = np.abs(ref[jj, 0] - c[:, 0]) <= a.max_dt
    P, Q, T = c[ok, 1:4], ref[jj[ok], 1:4], c[ok, 0]
    R, t = umeyama(P, Q)
    Pa = P @ R.T + t
    e = np.linalg.norm(Pa - Q, axis=1)
    sq = np.r_[0, np.cumsum(np.linalg.norm(np.diff(Q, axis=0), axis=1))]
    sp = np.r_[0, np.cumsum(np.linalg.norm(np.diff(Pa, axis=0), axis=1))]
    rpe = []
    k = 0
    for i in range(len(Q)):
        while k < len(Q) and sq[k] - sq[i] < a.seg:
            k += 1
        if k >= len(Q):
            break
        dq, dp = Q[k] - Q[i], Pa[k] - Pa[i]
        rpe.append(np.linalg.norm(dp - dq) / (sq[k] - sq[i]) * 100)
    rpe = np.array(rpe) if rpe else np.array([np.nan])
    def path_1s(X, Tt):
        keep = [0]
        for i in range(1, len(Tt)):
            if Tt[i] - Tt[keep[-1]] >= 1.0:
                keep.append(i)
        Y = X[keep]
        return float(np.linalg.norm(np.diff(Y, axis=0), axis=1).sum())
    out = {"cand": a.cand, "bag": a.bag, "ref_topic": a.ref_topic, "note": "consistency proxy, NOT accuracy (no truth)",
           "cand_poses_unique": int(len(c)), "ref_poses": int(len(ref)), "associated": int(ok.sum()),
           "span_s": round(float(T[-1] - T[0]), 1) if len(T) else 0,
           "ref_path_m": round(float(sq[-1]), 2), "cand_path_m_aligned": round(float(sp[-1]), 2),
           "ref_start_end_m": round(float(np.linalg.norm(Q[-1] - Q[0])), 2),
           "cand_start_end_m_own_frame": round(float(np.linalg.norm(c[-1, 1:4] - c[0, 1:4])), 3),
           "ref_path_m_1s": round(path_1s(Q, T), 2), "cand_path_m_1s": round(path_1s(P, T), 2),
           "aligned_pos_diff_m": {"rms": round(float(np.sqrt((e ** 2).mean())), 3), "max": round(float(e.max()), 3),
                                  "final": round(float(e[-1]), 3)},
           f"rel_disp_diff_pct_per_{a.seg:g}m": {"median": round(float(np.nanmedian(rpe)), 2),
                                                  "p95": round(float(np.nanpercentile(rpe, 95)), 2), "n": int(np.isfinite(rpe).sum())},
           "vertical_axis_in_cand_world": [round(float(v), 3) for v in R.T @ np.array([0, 0, 1.0])]}
    Path(a.out).write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
