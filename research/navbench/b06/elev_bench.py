#!/usr/bin/env python3
"""E-B06-ELEV-01 (round 1): upstream elevation_mapping_cupy (GPU, accumulating) vs. production per-frame
obstacle classification, on a real recorded patrol with real live LIO poses, with constructed static objects.

Research only. No ROS, no production change.

Setup
- Bag: /front_lidar (10 Hz) + /nexwar_loc/lio/odom (live on the robot; NOT the desktop replay affected by the
  12-05 frame-drop defect). Pose for each scan = nearest odom by receive time (<= 60 ms, else skipped).
- The odom pose is NOT in lidar axes. Fixed rotation C (p_pose = C p_lidar, C = [[0,-1,0],[-1,0,0],[0,0,-1]])
  was estimated from the data: best of the 24 axis-aligned rotations by scan-to-scan overlap 1 s apart
  (0.53 vs 0.26 next), and consistent with gravity (pose +y up, spread 1.5 deg) and motion (pose -z along the
  velocity on straight segments, median 0.06 deg). Pose origin = lidar origin assumed.
  World up = mean(R_world_lidar @ sensor_up), then levelled.
- Objects (constructed truth): placed at fixed WORLD positions ON the driven path every --spacing m (the robot
  drove there, so the spot is otherwise floor). Kinds cycle low10 / low15 / low20 / box / hole (seg_bench OBJ).
  Each scan is modified by ray-consistent insertion (seg_bench.insert) in the base frame. APPROXIMATION: insert
  is axis-aligned in the base frame, so the object footprint turns with the robot (0.4 m square -> up to a
  0.57 m wide smear when accumulated).
- Two upstream maps run in lock-step: A (unmodified scans) and B (modified). Same for production.
Methods
- prod      : production classify_full on that single scan (exact production function; production's own
              temporal memory in ObstacleView is NOT modelled here)
- prod_or10 : PROXY of temporal accumulation for production: OR of the last 10 per-frame results (1 s),
              object cells only
- emc       : upstream elevation_mapping_cupy @20a8a26b, upstream core_param.yaml + upstream weights.dat
              traversability CNN; unsafe = traversability < safe_thresh (upstream 0.7)
Evaluation frames: every --eval-stride-th scan while the robot moves (> 0.15 m/s).
Detection (per evaluation frame, per object within range bins of the body front): a NEW positive (B and not
A) within 0.3 m of the object centre. Range bins by distance from the body front edge.
`known` = the object area has any valid elevation cell in map B (elevation maps cannot flag unseen cells).
"""
from __future__ import annotations

import argparse, json, math, sys, time
from collections import deque
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "b01"))
sys.path.insert(0, str(HERE.parent))
import seg_bench as sb  # noqa: E402  (production helpers + insertion)
from seg_bench import (CFG, FRONT, LOCAL_GROUND_R_M, LOCAL_ITERS, LOCAL_MAX_PTS, Frames, Mount,  # noqa: E402
                       cloud_xyz, fit_ground, m_prod)

C_POSE_LIDAR = np.array([[0.0, -1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, -1.0]])
KINDS = ["low10", "low15", "low20", "box", "hole"]
BINS = [(0.5, 1.0), (1.0, 2.0), (2.0, 3.0), (3.0, 3.8)]


def quat_R(x, y, z, w):
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def rot_a_to_b(a, b):
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    v, c = np.cross(a, b), float(np.dot(a, b))
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K / (1 + c)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--frames", type=Path, required=True)
    ap.add_argument("--spacing", type=float, default=6.0)
    ap.add_argument("--eval-stride", type=int, default=2)
    ap.add_argument("--max-s", type=float, default=1e9)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    import cupy as cp
    import emc
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore

    mount = Mount.from_frames(Frames.load(a.frames))
    Rbl = np.array([mount.fwd, mount.left, mount.up], float)       # p_base = Rbl p_lidar + o
    o = np.array([mount.x, mount.y, 0.0])
    up_l = np.array(mount.up, float)

    ts = get_typestore(Stores.ROS2_HUMBLE)
    with AnyReader([a.bag], default_typestore=ts) as rd:
        oc = [c for c in rd.connections if c.topic == "/nexwar_loc/lio/odom"]
        OT, OP, OR = [], [], []
        for c, t, raw in rd.messages(connections=oc):
            m = rd.deserialize(raw, c.msgtype)
            p, q = m.pose.pose.position, m.pose.pose.orientation
            OT.append(t)
            OP.append([p.x, p.y, p.z])
            OR.append(quat_R(q.x, q.y, q.z, q.w) @ C_POSE_LIDAR)       # world <- lidar
    OT, OP, OR = np.array(OT), np.array(OP), np.array(OR)
    up_w = np.einsum("nij,j->ni", OR, up_l).mean(0)
    L = rot_a_to_b(up_w, np.array([0.0, 0.0, 1.0]))
    tilt_spread = float(np.degrees(np.arccos(np.clip(
        np.einsum("nij,j->ni", OR, up_l) @ (up_w / np.linalg.norm(up_w)), -1, 1))).std())
    # self-check of C_POSE_LIDAR on this bag: base forward vs. velocity on straight, moving segments
    fwd_w = np.einsum("nij,j->ni", OR, np.array(mount.fwd, float))
    V = np.diff(OP, axis=0)
    spd = np.linalg.norm(V[:, :2], axis=1) / np.maximum(np.diff(OT) / 1e9, 1e-3)
    yw = np.arctan2(fwd_w[:, 1], fwd_w[:, 0])
    dyw = np.abs(np.angle(np.exp(1j * np.diff(yw))))
    st = (spd > 0.15) & (dyw < np.radians(0.5))
    fwd_vel_deg = np.degrees(np.angle(np.exp(1j * (np.arctan2(V[st, 1], V[st, 0]) - yw[:-1][st]))))
    moving = np.r_[spd > 0.15, False]
    RL = np.einsum("ij,njk->nik", L, OR)                     # levelled world <- lidar
    PL = OP @ L.T
    RB = np.einsum("nij,kj->nik", RL, Rbl)                   # world <- base  (R_w_l Rbl^T)
    PB = PL - np.einsum("nij,j->ni", RB, o)
    # objects on the path
    seg = np.r_[0, np.cumsum(np.linalg.norm(np.diff(PB[:, :2], axis=0), axis=1))]
    objs = []
    s = 3.0
    while s < seg[-1] - 1:
        k = int(np.searchsorted(seg, s))
        objs.append({"id": len(objs), "kind": KINDS[len(objs) % len(KINDS)], "xy": PB[k, :2].tolist(),
                     "path_s": round(float(s), 1)})
        s += a.spacing
    OBJXY = np.array([ob["xy"] for ob in objs])

    OVR = {"map_length": 10.0}            # upstream 8 m (+-4 m) does not cover the 3.0-3.8 m bin
    mA, prm = emc.make(OVR)
    mB, _ = emc.make(OVR)
    res = mA.resolution
    nC = mA.cell_n - 2
    cc = (nC - 1) / 2
    stats = {meth: {ob_k: {f"{lo}-{hi}": [0, 0] for lo, hi in BINS} for ob_k in KINDS}
             for meth in ("prod", "prod_or10", "emc")}
    known = {ob_k: {f"{lo}-{hi}": [0, 0] for lo, hi in BINS} for ob_k in KINDS}
    hist = {ob["id"]: deque(maxlen=10) for ob in objs}
    times = {"emc_update_ms": [], "prod_ms": [], "emc_trav_read_ms": []}
    unsafe_known_A, unsafe_all_A, prod_occ_A = [], [], []
    NEAR_P = sb.near_cells()
    n_used = n_skip = n_eval = 0
    t_start = None
    with AnyReader([a.bag], default_typestore=ts) as rd:
        lc = [c for c in rd.connections if c.topic == "/front_lidar"]
        for i, (c, t, raw) in enumerate(rd.messages(connections=lc)):
            if t_start is None:
                t_start = t
            if (t - t_start) / 1e9 > a.max_s:
                break
            k = int(np.clip(np.searchsorted(OT, t), 1, len(OT) - 1))
            k = k if abs(OT[k] - t) < abs(OT[k - 1] - t) else k - 1
            if abs(OT[k] - t) > 60e6:
                n_skip += 1
                continue
            pl = cloud_xyz(rd.deserialize(raw, c.msgtype))
            pl = pl[np.isfinite(pl).all(1)]
            pb = pl @ Rbl.T + o
            g = fit_ground(pb, iters=LOCAL_ITERS, seed=i, max_pts=LOCAL_MAX_PTS, r_max=LOCAL_GROUND_R_M)
            if g is None:
                n_skip += 1
                continue
            plane = (g[0], g[1])
            Rwb, pwb = RB[k], PB[k]
            # objects into base frame
            cb = (OBJXY - pwb[:2]) @ Rwb[:2, :2]                       # approx (levelled yaw only)
            rng = np.hypot(cb[:, 0], cb[:, 1])
            near_ids = np.nonzero(rng < 6.0)[0]
            qb = pb
            for j in near_ids:
                qb, _ = sb.insert(qb, o, plane, objs[j]["kind"], float(cb[j, 0]), float(cb[j, 1]))
            # same self-filter as production (robot body box); upstream deployments use a crop box for this
            keep = ~sb.body_mask(pb)
            pl_in = pl[keep]
            ql = ((qb - o) @ Rbl)[keep]
            # upstream maps
            t0 = time.perf_counter()
            for mm, pts in ((mA, pl_in), (mB, ql)):
                mm.move_to(pwb.copy(), Rwb)
                mm.input_pointcloud(cp.asarray(pts), ["x", "y", "z"], cp.asarray(RL[k]), cp.asarray(PL[k].copy()),
                                    0, 0)
                if n_used % 2 == 0:
                    mm.update_variance()
                mm.update_time()
            cp.cuda.Stream.null.synchronize()
            times["emc_update_ms"].append((time.perf_counter() - t0) * 1e3 / 2)
            # production per frame
            t0 = time.perf_counter()
            oA = m_prod(pb, plane)
            times["prod_ms"].append((time.perf_counter() - t0) * 1e3)
            oB = m_prod(qb, plane)
            n_used += 1
            prod_hit = {}
            for j in near_ids:
                fp = sb.footprint_cells(float(cb[j, 0]), float(cb[j, 1]), 0.4, 0.4)
                hit = bool(((oB[fp] == 1) & (oA[fp] == 0)).any()) if len(fp) else False
                hist[objs[j]["id"]].append(hit)
                prod_hit[j] = hit
            if n_used % a.eval_stride or not moving[k]:
                continue
            n_eval += 1
            t0 = time.perf_counter()
            TA, TB = emc.layer(mA, "traversability"), emc.layer(mB, "traversability")
            EB = emc.layer(mB, "elevation")
            times["emc_trav_read_ms"].append((time.perf_counter() - t0) * 1e3)
            ctr = cp.asnumpy(mB.center)
            uA = np.nan_to_num(TA, nan=1.0) < prm.safe_thresh
            uB = np.nan_to_num(TB, nan=1.0) < prm.safe_thresh
            # proxy FP-ish stat on unmodified map: unsafe share of known cells within 3 m of the base
            I, J = np.meshgrid(np.arange(nC), np.arange(nC), indexing="ij")
            X = ctr[0] + (cc - I) * res
            Y = ctr[1] + (cc - J) * res
            near3 = np.hypot(X - pwb[0], Y - pwb[1]) <= 3.0
            kA = np.isfinite(TA) & near3
            if kA.sum():
                unsafe_known_A.append(float(uA[kA].mean()))
            # same-footing proxy (no truth): share of ALL cells within 3 m of the base flagged, unknown = not flagged
            unsafe_all_A.append(float(uA[near3].mean()))
            prod_occ_A.append(float(oA[NEAR_P].mean()))
            for j in near_ids:
                x_b, y_b = cb[j]
                d_front = x_b - FRONT
                if x_b <= 0 or abs(math.degrees(math.atan2(y_b, x_b))) > 30:
                    continue
                b = next((f"{lo}-{hi}" for lo, hi in BINS if lo <= d_front < hi), None)
                if b is None:
                    continue
                kind = objs[j]["kind"]
                ox, oy = OBJXY[j]
                area = np.hypot(X - ox, Y - oy) <= 0.3
                kn = bool(np.isfinite(EB[area]).any())
                known[kind][b][0] += int(kn)
                known[kind][b][1] += 1
                stats["emc"][kind][b][0] += int((uB[area] & ~uA[area]).any())
                stats["emc"][kind][b][1] += 1
                stats["prod"][kind][b][0] += int(prod_hit.get(j, False))
                stats["prod"][kind][b][1] += 1
                stats["prod_or10"][kind][b][0] += int(any(hist[objs[j]["id"]]))
                stats["prod_or10"][kind][b][1] += 1

    def rate(v):
        return {"hit": v[0], "n": v[1], "rate": round(v[0] / v[1], 3) if v[1] else None}

    pct = lambda v, q: round(float(np.percentile(v, q)), 2) if v else None  # noqa: E731
    out = {"bag": str(a.bag), "frames_file": str(a.frames), "scans_used": n_used, "scans_skipped": n_skip,
           "level_tilt_std_deg": round(tilt_spread, 2), "objects": objs, "eval_frames_moving": n_eval,
           "pose_frame_selfcheck": {"straight_samples": int(st.sum()),
                                    "fwd_minus_velocity_deg_median": round(float(np.median(fwd_vel_deg)), 2)
                                    if st.sum() else None,
                                    "iqr": np.percentile(fwd_vel_deg, [25, 75]).round(1).tolist() if st.sum() else None},
           "emc_overrides": OVR, "emc_input_filter": "production body box removed (same as production)", "path_len_m": round(float(seg[-1]), 1),
           "emc_upstream": {"src": str(emc.EMC), "commit": "20a8a26b", "resolution": res,
                            "map_length": prm.map_length, "safe_thresh": prm.safe_thresh},
           "detection": {m: {k: {b: rate(v) for b, v in kv.items()} for k, kv in mv.items()} for m, mv in stats.items()},
           "emc_object_area_known": {k: {b: rate(v) for b, v in kv.items()} for k, kv in known.items()},
           "emc_unsafe_share_of_known_within_3m_unmodified": {"median": pct(unsafe_known_A, 50),
                                                               "p95": pct(unsafe_known_A, 95)},
           "flagged_share_within_3m_unmodified_PROXY": {
               "note": "no truth; real scenes contain real obstacles, so this is NOT a false-positive rate",
               "emc": {"median": pct(unsafe_all_A, 50), "p95": pct(unsafe_all_A, 95)},
               "prod": {"median": pct(prod_occ_A, 50), "p95": pct(prod_occ_A, 95)}},
           "time_ms": {k: {"median": pct(v, 50), "p95": pct(v, 95)} for k, v in times.items()},
           "gpu": "RTX 4060 8GB (desktop); Orin not measured"}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(json.dumps({k: out[k] for k in ("scans_used", "scans_skipped", "level_tilt_std_deg", "path_len_m",
                                          "eval_frames_moving", "pose_frame_selfcheck",
                                          "time_ms")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
