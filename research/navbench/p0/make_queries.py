#!/usr/bin/env python3
"""E-P0-GLOC step 2: query set from a reference run (ref_build.py output) and the same bag.

Query k (every --every-m metres of reference path, >= --min-gap-s apart, VALID window only):
  S = single scan, production base frame, levelled by the production local ground fit (ground at z = -HS)
  L = local map: scans of the last --local-s seconds put into the query's base frame with the robot-side odometry
      (the same KISS-ICP run; a robot would use its own LIO), voxel 0.2 m, levelled with S's levelling
  ref = reference pose of the LEVELLED query frame in the levelled map frame (4x4) + 2D body-centre pose
Writes queries.npz (object arrays) and queries.jsonl (metadata). The reference is not independent truth.
"""
from __future__ import annotations

import argparse, json, math
from pathlib import Path

import numpy as np

import common as C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--ref", type=Path, required=True, help="ref_build.py output dir")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--every-m", type=float, default=5.0)
    ap.add_argument("--min-gap-s", type=float, default=5.0)
    ap.add_argument("--local-s", type=float, default=3.0)
    ap.add_argument("--max-range", type=float, default=60.0)
    a = ap.parse_args()
    od = np.load(a.ref / "odom.npz")
    T, O = od["t"], od["O"]
    W = [json.loads(x) for x in open(a.ref / "windows.jsonl")]
    V = [w for w in W if w["valid"]]
    if not V:
        raise SystemExit("no valid reference window")
    mids = np.array([w["mid"] for w in V])

    def ref_base(k):
        w = V[int(np.argmin(np.abs(mids - k)))]
        if not (w["idx0"] <= k <= w["idx1"]):
            return None, None
        return np.array(w["T"]) @ C.inv(O[w["mid"]]) @ O[k], w["w"]

    # choose query indices on the reference path
    pick, last_p, last_t = [], None, -1e30
    for k in range(len(T)):
        Tb, wid = ref_base(k)
        if Tb is None:
            continue
        p = Tb[:2, 3]
        if last_p is None or (np.linalg.norm(p - last_p) >= a.every_m and (T[k] - last_t) / 1e9 >= a.min_gap_s):
            pick.append((k, wid, Tb))
            last_p, last_t = p, T[k]
    want = {int(T[k]) for k, _, _ in pick}
    tk = {int(T[k]): (k, wid, Tb) for k, wid, Tb in pick}
    need_lo = {int(T[k] - a.local_s * 1e9) for k, _, _ in pick}

    mount = C.mount_of(a.map)
    buf = []                                   # (t, scan) recent scans at the ref rate for local maps
    Ss, Ls, meta = [], [], []
    Tset = set(int(x) for x in T)               # only scans that are odometry samples can go into a local map
    wl = np.array(sorted(want))
    for t, pb in C.lidar_scans(a.bag, mount, every_s=0.0):
        if int(t) not in Tset:
            continue
        j = int(np.searchsorted(wl, t))
        if j >= len(wl) or wl[j] - t > a.local_s * 1e9:
            continue                            # not needed for any query's local map
        pb = pb[np.linalg.norm(pb, axis=1) <= a.max_range]
        buf.append((t, C.voxel(pb, 0.2)))
        buf = [b for b in buf if t - b[0] <= a.local_s * 1e9 + 1e8]
        if int(t) not in want:
            continue
        k, wid, Tb = tk[int(t)]
        Slev, Lm = C.level_scan(pb, seed=k)
        if Slev is None:
            continue
        # local map: odometry index of each buffered scan = nearest odom time
        parts = []
        for tb, sb_ in buf:
            j = int(np.argmin(np.abs(T - tb)))
            if abs(T[j] - tb) > 5e7:
                continue
            parts.append(C.apply(C.inv(O[k]) @ O[j], sb_))
        Lb = C.voxel(np.vstack(parts), 0.2) if parts else C.voxel(pb, 0.2)
        Llev = C.apply(Lm, Lb)
        Tref = Tb @ C.inv(Lm)                   # map <- levelled query frame
        x, y, yw = C.T_xyyaw(Tb)                # production 2D pose = body centre of the base frame
        Ss.append(Slev.astype(np.float32))
        Ls.append(Llev.astype(np.float32))
        meta.append({"q": len(meta), "t": round(t / 1e9, 3), "odom_k": int(k), "window": int(wid),
                     "ref2d": [round(x, 3), round(y, 3), round(yw, 2)], "Tref": Tref.round(6).tolist(),
                     "n_S": int(len(Slev)), "n_L": int(len(Llev)), "local_scans": len(parts)})
    a.out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(a.out / "queries.npz", S=np.array(Ss, dtype=object), L=np.array(Ls, dtype=object))
    with (a.out / "queries.jsonl").open("w") as f:
        for m_ in meta:
            f.write(json.dumps(m_) + "\n")
    print(json.dumps({"queries": len(meta), "valid_windows": len(V), "windows": len(W), "map": str(a.map),
                      "bag": str(a.bag)}))


if __name__ == "__main__":
    main()
