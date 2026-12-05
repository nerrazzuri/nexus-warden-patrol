#!/usr/bin/env python3
"""E-P0-GLOC: STATIONARY query set (same output format as make_queries.py).

Why: on the robot, relocalisation (operator prior / auto-find) normally runs while it stands; Super-LIO's
relocation_node accumulates 10 frames without motion compensation, and the production 2D check ORs ~1 s of frames.
Moving queries (make_queries.py) are therefore pessimistic for T0 and for the production 2D check (ROUTE2: the
init = reference run converged 3.6 m off on a moving query, fine on the stationary one).

Pick: reference-VALID odometry samples where the KISS odometry moves < --max-move m over [t - 1 s, t + 2 s]
(~< 0.05 m/s), at least --min-gap-s apart (default 20 s; same place at different times is a separate query, places
are de-duplicated by 3 m cell in evaluate.py). S = single scan, L = 1 s of scans at the same place (standing).
"""
from __future__ import annotations

import argparse, json
from pathlib import Path

import numpy as np

import common as C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--ref", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-move", type=float, default=0.15)
    ap.add_argument("--min-gap-s", type=float, default=20.0)
    ap.add_argument("--local-s", type=float, default=1.0)
    ap.add_argument("--max-range", type=float, default=60.0)
    a = ap.parse_args()
    od = np.load(a.ref / "odom.npz")
    T, O = od["t"], od["O"]
    W = [json.loads(x) for x in open(a.ref / "windows.jsonl")]
    V = [w for w in W if w["valid"]]
    mids = np.array([w["mid"] for w in V])

    def ref_base(k):
        w = V[int(np.argmin(np.abs(mids - k)))]
        if not (w["idx0"] <= k <= w["idx1"]):
            return None, None
        return np.array(w["T"]) @ C.inv(O[w["mid"]]) @ O[k], w["w"]

    P = O[:, :3, 3]
    pick, last_t = [], -1e30
    for k in range(len(T)):
        if (T[k] - last_t) / 1e9 < a.min_gap_s:
            continue
        k0, k1 = np.searchsorted(T, T[k] - 1e9), np.searchsorted(T, T[k] + 2e9)
        k1 = min(k1, len(T) - 1)
        if k0 >= k or k1 <= k or (T[k1] - T[k0]) < 2.5e9:
            continue
        if np.linalg.norm(P[k0:k1 + 1] - P[k], axis=1).max() > a.max_move:
            continue
        Tb, wid = ref_base(k)
        if Tb is None:
            continue
        pick.append((k, wid, Tb))
        last_t = T[k]
    want = {int(T[k]) for k, _, _ in pick}
    tk = {int(T[k]): (k, wid, Tb) for k, wid, Tb in pick}
    wl = np.array(sorted(want))
    mount = C.mount_of(a.map)
    Tset = set(int(x) for x in T)
    buf, Ss, Ls, meta = [], [], [], []
    for t, pb in C.lidar_scans(a.bag, mount, every_s=0.0):
        if int(t) not in Tset:
            continue
        j = int(np.searchsorted(wl, t))
        if j >= len(wl) or wl[j] - t > a.local_s * 1e9:
            continue
        pb = pb[np.linalg.norm(pb, axis=1) <= a.max_range]
        buf.append((t, C.voxel(pb, 0.2)))
        buf = [b for b in buf if t - b[0] <= a.local_s * 1e9 + 1e8]
        if int(t) not in want:
            continue
        k, wid, Tb = tk[int(t)]
        Slev, Lm = C.level_scan(pb, seed=k)
        if Slev is None:
            continue
        parts = []
        for tb, sb_ in buf:
            jj = int(np.argmin(np.abs(T - tb)))
            if abs(T[jj] - tb) > 5e7:
                continue
            parts.append(C.apply(C.inv(O[k]) @ O[jj], sb_))
        Lb = C.voxel(np.vstack(parts), 0.2) if parts else C.voxel(pb, 0.2)
        Llev = C.apply(Lm, Lb)
        Tref = Tb @ C.inv(Lm)
        x, y, yw = C.T_xyyaw(Tb)
        Ss.append(Slev.astype(np.float32))
        Ls.append(Llev.astype(np.float32))
        meta.append({"q": len(meta), "t": round(t / 1e9, 3), "odom_k": int(k), "window": int(wid),
                     "ref2d": [round(x, 3), round(y, 3), round(yw, 2)], "Tref": Tref.round(6).tolist(),
                     "n_S": int(len(Slev)), "n_L": int(len(Llev)), "local_scans": len(parts), "static": True})
    a.out.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(a.out / "queries.npz", S=np.array(Ss, dtype=object), L=np.array(Ls, dtype=object))
    with (a.out / "queries.jsonl").open("w") as f:
        for m_ in meta:
            f.write(json.dumps(m_) + "\n")
    print(json.dumps({"queries": len(meta), "candidates": len(pick), "valid_windows": len(V), "windows": len(W)}))


if __name__ == "__main__":
    main()
