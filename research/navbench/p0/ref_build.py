#!/usr/bin/env python3
"""E-P0-GLOC step 1: window-registration REFERENCE poses for real query scans (NOT independent truth).

1. KISS-ICP (upstream pip 1.3.0, lidar only, no deskew) over the whole bag at --hz on production base-frame scans
   -> odometry poses O_k (frame = first scan's base frame).
2. Windows of --win s every --step s: scans accumulated (voxel 0.2 m) and expressed in the window's middle-scan
   base frame, then levelled with the production local ground fit (ground at z = -HS).
3. Window -> map registration: candidates = KISS-Matcher (window vs whole map, voxel 0.4) + multi-band BEV FFT
   top-12 (5-degree steps, research code) ; every candidate refined with small_gicp GICP; best = highest 3D inlier
   fraction @0.2 m; ambiguity = best distinct alternative (> 2 m or > 20 deg) / best.
4. Consistency: windows overlap by win - step seconds; the SAME scan in two neighbouring windows must get the same
   map pose (<= --cons-m, <= --cons-deg). A window is VALID if inlier >= --min-inl, ambiguity <= --max-amb and it
   is consistent with every registered neighbour (and has at least one).
Reference pose of scan k = T_map_mid(w) * inv(O_mid) * O_k from the VALID window whose middle is nearest to k.
Shares GICP and the map with method T4: a better-conditioned registration of the same map, not an independent
measurement. Outputs: windows.jsonl, odom.npz (t, O), summary.json.
"""
from __future__ import annotations

import argparse, json, math, time
from pathlib import Path

import numpy as np

import common as C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--hz", type=float, default=5.0)
    ap.add_argument("--win", type=float, default=15.0)
    ap.add_argument("--step", type=float, default=7.5)
    ap.add_argument("--max-range", type=float, default=60.0)
    ap.add_argument("--min-inl", type=float, default=0.6)
    ap.add_argument("--max-amb", type=float, default=0.85)
    ap.add_argument("--cons-m", type=float, default=0.3)
    ap.add_argument("--cons-deg", type=float, default=1.0)
    ap.add_argument("--t0", type=float, default=None, help="bag receive time (s) to start")
    ap.add_argument("--t1", type=float, default=None)
    a = ap.parse_args()
    import kiss_matcher
    from kiss_icp.config import KISSConfig
    from kiss_icp.kiss_icp import KissICP

    a.out.mkdir(parents=True, exist_ok=True)
    tm = time.time()
    m = C.Map(a.map)
    mount = C.mount_of(a.map)
    t_map = time.time() - tm

    cfg = KISSConfig()
    cfg.data.max_range, cfg.data.deskew = a.max_range, False
    cfg.mapping.voxel_size = a.max_range / 100.0
    odo = KissICP(cfg)
    T, O, S = [], [], []
    tk = time.time()
    t0 = None if a.t0 is None else int(a.t0 * 1e9)
    t1 = None if a.t1 is None else int(a.t1 * 1e9)
    for t, pb in C.lidar_scans(a.bag, mount, every_s=1.0 / a.hz, t0=t0, t1=t1):
        pb = pb[np.linalg.norm(pb, axis=1) <= a.max_range]
        odo.register_frame(pb, np.zeros(len(pb)))
        T.append(t)
        O.append(np.array(odo.last_pose))
        S.append(C.voxel(pb, 0.2).astype(np.float32))
    T, O = np.array(T), np.array(O)
    t_kiss = time.time() - tk
    np.savez_compressed(a.out / "odom.npz", t=T, O=O)
    print(f"kiss-icp {len(T)} scans in {t_kiss:.0f} s", flush=True)

    kiss_whole = C.voxel(m.P3, 0.4)
    wins, ts = [], (T - T[0]) / 1e9
    start = 0.0
    while start + a.win <= ts[-1] + 1e-6:
        idx = np.where((ts >= start) & (ts < start + a.win))[0]
        start += a.step
        if len(idx) < 5:
            continue
        mid = int(idx[len(idx) // 2])
        Tm_inv = C.inv(O[mid])
        W = C.voxel(np.vstack([C.apply(Tm_inv @ O[k], S[k]) for k in idx]), 0.2)
        Wl, L = C.level_scan(W, seed=mid)
        if Wl is None:
            continue
        Wl = Wl[np.hypot(Wl[:, 0], Wl[:, 1]) <= 45.0]
        t1_ = time.time()
        hyps, _ = C.RB.correlate(m, Wl, np.arange(-180, 180, 5.0))
        cands = [C.RB.pose_T(x, y, m.ground(x, y) + C.HS, yw) for (x, y, yw, *_r) in hyps]
        kc = kiss_matcher.KISSMatcherConfig(0.4)
        kc.use_quatro = True
        sol = kiss_matcher.KISSMatcher(kc).estimate(C.voxel(Wl, 0.4), kiss_whole)
        Tk = np.eye(4)
        Tk[:3, :3], Tk[:3, 3] = np.asarray(sol.rotation), np.asarray(sol.translation).ravel()
        cands.append(Tk)
        sols = []
        for Tc in cands:
            Tr, inl = m.refine(Wl, Tc)
            sols.append((inl, Tr))
        sols.sort(key=lambda s: -s[0])
        best_inl, Tb = sols[0]
        alt = [s for s in sols[1:] if C.pose_err(s[1], Tb)[0] > 2.0 or C.pose_err(s[1], Tb)[1] > 20.0]
        amb = alt[0][0] / best_inl if alt and best_inl > 0 else None
        T_map_mid = Tb @ L                       # map <- levelled window <- middle-scan base
        wins.append({"w": len(wins), "mid": mid, "t_mid": round(T[mid] / 1e9, 2), "idx0": int(idx[0]), "idx1": int(idx[-1]),
                     "n_pts": int(len(Wl)), "inlier": round(best_inl, 3), "amb": None if amb is None else round(amb, 3),
                     "kiss_matcher_inlier": round(m.inlier(Wl, Tk), 3), "n_cands": len(cands),
                     "pose": [round(v, 3) for v in C.T_xyyaw(T_map_mid)], "T": T_map_mid.round(6).tolist(),
                     "t_reg_s": round(time.time() - t1_, 1)})
        print(len(wins), wins[-1]["t_mid"], wins[-1]["pose"], wins[-1]["inlier"], wins[-1]["amb"], flush=True)

    # consistency between neighbouring (overlapping) windows on a shared scan
    for w in wins:
        w["cons"] = []
    for wa, wb in zip(wins, wins[1:]):
        if wb["idx0"] > wa["idx1"]:
            continue
        k = (max(wa["idx0"], wb["idx0"]) + min(wa["idx1"], wb["idx1"])) // 2
        Pa = np.array(wa["T"]) @ C.inv(O[wa["mid"]]) @ O[k]
        Pb = np.array(wb["T"]) @ C.inv(O[wb["mid"]]) @ O[k]
        dm, dd = C.pose_err(Pa, Pb)
        ok = dm <= a.cons_m and dd <= a.cons_deg
        wa["cons"].append([wb["w"], round(dm, 3), round(dd, 2), ok])
        wb["cons"].append([wa["w"], round(dm, 3), round(dd, 2), ok])
    for w in wins:
        good = w["inlier"] >= a.min_inl and (w["amb"] is None or w["amb"] <= a.max_amb)
        w["valid"] = bool(good and w["cons"] and all(c[3] for c in w["cons"]))
    with (a.out / "windows.jsonl").open("w") as f:
        for w in wins:
            f.write(json.dumps(w) + "\n")
    nv = sum(w["valid"] for w in wins)
    summ = {"exp": "E-P0-GLOC-REF", "map": str(a.map), "bag": str(a.bag), "scans": int(len(T)), "hz": a.hz,
            "windows": len(wins), "valid": nv, "win_s": a.win, "step_s": a.step,
            "gates": {"min_inl": a.min_inl, "max_amb": a.max_amb, "cons_m": a.cons_m, "cons_deg": a.cons_deg},
            "inlier_p10_p50": [round(float(np.percentile([w["inlier"] for w in wins], p)), 3) for p in (10, 50)] if wins else None,
            "cons_dm_p50_p95": [round(float(np.percentile([c[1] for w in wins for c in w["cons"]], p)), 3) for p in (50, 95)]
            if any(w["cons"] for w in wins) else None,
            "t_map_s": round(t_map, 1), "t_kiss_s": round(t_kiss, 1),
            "note": "reference = window registration to the same map (not independent truth)"}
    (a.out / "summary.json").write_text(json.dumps(summ, indent=1))
    print(json.dumps(summ))


if __name__ == "__main__":
    main()
