#!/usr/bin/env python3
"""R-RELOC / E-B02-RELOC-02: relocalization candidates on REAL, INDEPENDENT queries (no truth).

Queries: real front-lidar scans from field bags recorded on a later day than the map's own mapping bag, sampled every
--every seconds. Each scan -> base frame (production mount) -> levelled with the scan's own RANSAC ground plane ->
the reloc_bench sensor convention (origin above the base, HS above local ground, heading unknown).
Reference (NOT truth): the production pose at that instant from the nav bag's /tf (map->odom x odom->base_link, as the
robot ran), moved into the levelled map frame. Agreement = best solution within 0.5 m and 5 deg of the reference.
No truth -> no FAR / no correctness: per method we report accept / agree / disagree / reject and the candidates;
disagreements are listed for human review. As a sanity check of the reference itself, the scan is also refined at the
production pose with the same gate (inlier fraction).
Methods (SC / R04 excluded: CC BY-NC-SA, product-oriented work paused per stage-4 directive):
  R02 full 360 deg BEV correlation, R03 coarse-to-fine, R05 KISS-Matcher whole map (round 1 usage),
  R05k KISS-Matcher scan vs. keyframe submaps (mapping path every --kf-step m, radius --kf-r m; top-3 by its own
       inlier count), R06n = R02 top-12 + R05 + R05k top-3 (R06 without SC).
Same verification gate as reloc_bench (small_gicp GICP 1.0 -> 0.3 m, inlier @0.2 m, ambiguity <= 0.9). The
thresholds tau are reported as a sweep; none is adopted here.
"""
from __future__ import annotations

import argparse, json, math, sys, time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "b01"))
import reloc_bench as RB  # noqa: E402
from reloc_bench import HS, RADIUS, T_pose, correlate, pose_T, r03, refine, voxel, wrap  # noqa: E402


def quat_yaw_R(q):
    x, y, z, w = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def Tf(tr):
    T = np.eye(4)
    T[:3, :3] = quat_yaw_R((tr.rotation.x, tr.rotation.y, tr.rotation.z, tr.rotation.w))
    T[:3, 3] = [tr.translation.x, tr.translation.y, tr.translation.z]
    return T


def rot_a_to_b(a, b):
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    v, c = np.cross(a, b), float(np.dot(a, b))
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K / (1 + c)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True, help="lidar bag dir (/front_lidar)")
    ap.add_argument("--nav", type=Path, required=True, help="nav bag dir (/tf map->odom->base_link)")
    ap.add_argument("--every", type=float, default=10.0)
    ap.add_argument("--kf-step", type=float, default=5.0)
    ap.add_argument("--kf-r", type=float, default=25.0)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ref-only", action="store_true", help="only the reference self-check (map / frame diagnosis)")
    a = ap.parse_args()
    import kiss_matcher
    import seg_bench as sb
    from nexwar_localizer.frames import Frames
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    from scipy.spatial import cKDTree

    t0 = time.time()
    m = RB.Map(a.map)
    fr = Frames.load(a.map / "frames.json")
    Lm = np.array(fr.level_matrix())
    mount = sb.Mount.from_frames(fr)
    Rbl = np.array([mount.fwd, mount.left, mount.up], float)
    o = np.array([mount.x, mount.y, 0.0])
    t_map = time.time() - t0
    # keyframe submaps along the mapping path (levelled map frame)
    path = np.array(json.load(open(a.map / "coverage.json"))["path"], float)
    path = (np.c_[path, np.zeros(len(path))] @ Lm.T)[:, :2]
    kfs, acc = [path[0]], 0.0
    for i in range(1, len(path)):
        acc += float(np.linalg.norm(path[i] - path[i - 1]))
        if acc >= a.kf_step:
            kfs.append(path[i])
            acc = 0.0
    kfs = np.array(kfs)
    tree = cKDTree(m.P3[:, :2])
    sub = [voxel(m.P3[tree.query_ball_point(k, a.kf_r)], 0.2) for k in kfs]
    kiss_whole = voxel(m.P3, 0.2)

    ts = get_typestore(Stores.ROS2_HUMBLE)
    # production pose stream (map <- base_link) from the nav bag
    MO, OB = [], []
    with AnyReader([a.nav], default_typestore=ts) as rd:
        cs = [c for c in rd.connections if c.topic == "/tf"]
        for c, t, raw in rd.messages(connections=cs):
            for tr in rd.deserialize(raw, c.msgtype).transforms:
                st = tr.header.stamp.sec * 1e9 + tr.header.stamp.nanosec
                if (tr.header.frame_id, tr.child_frame_id) == ("map", "odom"):
                    MO.append((st, Tf(tr.transform)))
                elif (tr.header.frame_id, tr.child_frame_id) == ("odom", "base_link"):
                    OB.append((st, Tf(tr.transform)))
    MOt = np.array([x[0] for x in MO])
    OBt = np.array([x[0] for x in OB])

    def prod_pose(t):
        i = int(np.argmin(np.abs(OBt - t)))
        j = int(np.searchsorted(MOt, OBt[i], side="right")) - 1          # latest map->odom at that instant
        if abs(OBt[i] - t) > 0.1e9 or j < 0:
            return None
        T = MO[j][1] @ OB[i][1]
        p = Lm @ T[:3, 3]
        f = Lm @ T[:3, 0]
        return float(p[0]), float(p[1]), math.degrees(math.atan2(f[1], f[0])), float((OBt[i] - t) / 1e6)

    LT, LP, LR = [], [], []
    with AnyReader([a.bag], default_typestore=ts) as rd:
        for c, t, raw in rd.messages(connections=[c for c in rd.connections if c.topic == "/nexwar_loc/lio/odom"]):
            mm_ = rd.deserialize(raw, c.msgtype)
            p_, q_ = mm_.pose.pose.position, mm_.pose.pose.orientation
            LT.append(t)
            LP.append([p_.x, p_.y, p_.z])
            LR.append(quat_yaw_R((q_.x, q_.y, q_.z, q_.w)))
    LT, LP, LR = np.array(LT), np.array(LP), np.array(LR)
    rows = []
    last = -1e18
    with AnyReader([a.bag], default_typestore=ts) as rd:
        lc = [c for c in rd.connections if c.topic == "/front_lidar"]
        for i, (c, t, raw) in enumerate(rd.messages(connections=lc)):
            # the lidar header runs on the sensor's own clock (offset ~231 days on 11-05); /tf stamps are on the robot
            # clock = bag receive time. Match by receive time (scan latency ~0.1 s -> <= 0.1 m at <= 1 m/s).
            st = t
            if st - last < a.every * 1e9:
                continue
            msg = rd.deserialize(raw, c.msgtype)
            ref = prod_pose(st)
            if ref is None:
                continue
            last = st
            pl = sb.cloud_xyz(msg)
            pl = pl[np.isfinite(pl).all(1)]
            pb = pl @ Rbl.T + o
            g = sb.fit_ground(pb, iters=sb.LOCAL_ITERS, seed=i, max_pts=sb.LOCAL_MAX_PTS, r_max=sb.LOCAL_GROUND_R_M)
            if g is None:
                continue
            n_, h_ = np.asarray(g[0], float), float(g[1])
            Rlev = rot_a_to_b(n_ if n_[2] > 0 else -n_, np.array([0.0, 0.0, 1.0]))
            S = pb[~sb.body_mask(pb)] @ Rlev.T
            S[:, 2] += abs(h_) - HS                       # ground at -HS (origin |h| above the plane)
            S = S[np.hypot(S[:, 0], S[:, 1]) <= RADIUS]
            zg = lambda x, y: m.ground(x, y) + HS          # noqa: E731
            li = int(np.argmin(np.abs(LT - st)))
            if abs(LT[li] - st) > 0.1e9:
                continue
            row = {"t": round(st / 1e9, 2), "lio_i": li, "ref": [round(ref[0], 2), round(ref[1], 2), round(ref[2], 1)],
                   "ref_dt_ms": round(ref[3], 1), "n_pts": int(len(S))}
            Tref, inl_ref = refine(m, S, pose_T(ref[0], ref[1], zg(ref[0], ref[1]), ref[2]))
            xr, yr, ywr = T_pose(Tref)
            row["ref_refined"] = {"inlier": round(inl_ref, 3), "shift_m": round(math.hypot(xr - ref[0], yr - ref[1]), 2),
                                  "dyaw": round(abs(wrap(ywr - ref[2])), 1)}
            if a.ref_only:
                print(row["t"], row["ref"], row["ref_refined"], flush=True)
                continue
            H, tt = {}, {}
            t1 = time.time()
            H["R02"], _ = correlate(m, S, np.arange(-180, 180, 5.0))
            tt["R02"] = time.time() - t1
            t1 = time.time()
            H["R03"] = r03(m, S)
            tt["R03"] = time.time() - t1
            kc = kiss_matcher.KISSMatcherConfig(0.2)
            kc.use_quatro = True
            t1 = time.time()
            sol = kiss_matcher.KISSMatcher(kc).estimate(voxel(S, 0.2), kiss_whole)
            T = np.eye(4)
            T[:3, :3], T[:3, 3] = np.asarray(sol.rotation), np.asarray(sol.translation).ravel()
            H["R05"] = [T_pose(T)]
            tt["R05"] = time.time() - t1
            t1 = time.time()
            kres = []
            Sv = voxel(S, 0.2)
            for kf, tgt in zip(kfs, sub):
                if len(tgt) < 500:
                    continue
                km = kiss_matcher.KISSMatcher(kc)
                s_ = km.estimate(Sv, tgt)
                T = np.eye(4)
                T[:3, :3], T[:3, 3] = np.asarray(s_.rotation), np.asarray(s_.translation).ravel()
                kres.append((km.get_num_final_inliers(), T_pose(T)))
            kres.sort(key=lambda z: -z[0])
            H["R05k"] = [p for _, p in kres[:3]]
            tt["R05k"] = time.time() - t1
            H["R06n"] = H["R02"] + H["R05"] + H["R05k"]
            tt["R06n"] = tt["R02"] + tt["R05"] + tt["R05k"]
            for k in ("R02", "R03", "R05", "R05k", "R06n"):
                t1 = time.time()
                v = RB.verify(m, S, H[k], zg, ref)          # 'correct' here = agrees with the production reference
                v["agree_ref"] = v.pop("correct")
                v["ref_in_top12"] = RB.topk_hit(H[k], ref, 12)
                v["t_hyp_s"], v["t_verify_s"] = round(tt[k], 2), round(time.time() - t1, 2)
                row[k] = v
            rows.append(row)
            print(len(rows), row["ref_refined"], {k: (row[k].get("inlier"), row[k]["agree_ref"]) for k in ("R02", "R05", "R05k", "R06n")}, flush=True)

    if a.ref_only:
        return
    summ = {"exp": "E-B02-RELOC-02", "map": str(a.map), "bag": str(a.bag), "nav": str(a.nav), "n_queries": len(rows),
            "t_map_s": round(t_map, 1), "keyframes": len(kfs), "kf_step_m": a.kf_step, "kf_r_m": a.kf_r,
            "note": "no truth: agree/disagree with the production pose (itself a candidate under test elsewhere); no FAR",
            "reference_self_check": {
                "inlier_median": round(float(np.median([r["ref_refined"]["inlier"] for r in rows])), 3) if rows else None,
                "inlier_min": min((r["ref_refined"]["inlier"] for r in rows), default=None),
                "refine_shift_m_max": max((r["ref_refined"]["shift_m"] for r in rows), default=None)},
            "methods": {}}
    for k in ("R02", "R03", "R05", "R05k", "R06n"):
        s = {"ref_in_top12": f"{sum(r[k]['ref_in_top12'] for r in rows)}/{len(rows)}",
             "refined_agree": f"{sum(r[k]['agree_ref'] for r in rows)}/{len(rows)}",
             "t_hyp_s_median": round(float(np.median([r[k]["t_hyp_s"] for r in rows])), 2) if rows else None}
        for tau in (0.6, 0.7, 0.8, 0.9):
            acc = [r for r in rows if r[k]["inlier"] is not None and r[k]["inlier"] >= tau
                   and (r[k]["amb"] is None or r[k]["amb"] <= 0.9)]
            s[f"tau{tau}"] = {"accept_agree": sum(r[k]["agree_ref"] for r in acc),
                              "accept_disagree": sum(not r[k]["agree_ref"] for r in acc),
                              "reject": len(rows) - len(acc),
                              "disagree_t": [r["t"] for r in acc if not r[k]["agree_ref"]]}
        summ["methods"][k] = s
    # frame-independent consistency with the robot's own LIO odometry: consecutive ACCEPTED queries i, j must move by
    # the same distance and turn by the same angle as LIO did between them (no truth; LIO drift over ~10 s is small).
    def pair_stats(k, tau):
        acc = [r for r in rows if r[k]["inlier"] is not None and r[k]["inlier"] >= tau
               and (r[k]["amb"] is None or r[k]["amb"] <= 0.9) and r[k].get("best")]
        out = []
        for r1, r2 in zip(acc, acc[1:]):
            b1, b2 = r1[k]["best"], r2[k]["best"]
            d_rel = math.hypot(b2[0] - b1[0], b2[1] - b1[1])
            y_rel = abs(wrap(b2[2] - b1[2]))
            i1, i2 = r1["lio_i"], r2["lio_i"]
            d_lio = float(np.linalg.norm(LP[i2] - LP[i1]))
            Rr = LR[i1].T @ LR[i2]
            y_lio = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(Rr) - 1) / 2))))
            out.append({"t": [r1["t"], r2["t"]], "dd": round(abs(d_rel - d_lio), 2), "dyaw": round(abs(y_rel - y_lio), 1)})
        ok = [p for p in out if p["dd"] <= 0.5 and p["dyaw"] <= 5.0]
        return {"pairs": len(out), "consistent": len(ok), "inconsistent_t": [p["t"] for p in out if p not in ok]}
    for k in summ["methods"]:
        for tau in (0.6, 0.7, 0.8, 0.9):
            summ["methods"][k][f"tau{tau}"]["lio_pairs"] = pair_stats(k, tau)
    summ["reference_note"] = ("production pose (/tf map) does NOT line up with this map's point cloud (non-ground inlier "
                              "~0.06 at the reference): the 11-05 production map frame is unresolved -> 'agree' columns are "
                              "not interpretable; use lio_pairs")
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "summary.json").write_text(json.dumps(summ, indent=1, ensure_ascii=False))
    with (a.out / "rows.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps(summ, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
