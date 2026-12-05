#!/usr/bin/env python3
"""R-B03 E-B03-OBS-01: LiDAR observability (degeneracy) detection on real bags, and whether low-observability moments
coincide with odometry candidates disagreeing with the on-robot Super-LIO. Offline analysis; no production change.

Per scan (every --every s): front lidar -> base frame (production mount), body removed, range <= 30 m, voxel 0.15 m;
normals by PCA of the 8 nearest neighbours; planar points (smallest eigenvalue share < 0.03) contribute to the
point-to-plane information matrices  Ht = mean(n n^T)  (translation)  and  Hr = mean((p x n)(p x n)^T)  (rotation).
Reported: xy_min = smallest eigenvalue of the horizontal 2x2 block of Ht (a ground robot cares about x, y), its weak
direction (deg in the base frame), ct = lambda_min / lambda_max of Ht, cr = same for Hr, planar point count.
Disagreement (no truth): for each candidate trajectory, over a 2 s window centred on the scan, |  |dp_cand| - |dp_ref| |
(distance travelled, frame-independent) and | angle_cand - angle_ref | (rotation angle, frame-independent);
ref = /nexwar_loc/lio/odom (on-robot Super-LIO), itself not truth.
Association test: Spearman rank correlation (observability vs disagreement) and the disagreement in the 10 % least
observable windows vs. the rest. This is the first step of R-B03 (is degeneracy observable at all and does it predict
trouble?); it is NOT evidence that an adaptive strategy beats a fixed one.
"""
from __future__ import annotations

import argparse, csv, json, math, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "b01"))
import seg_bench as sb  # noqa: E402
from seg_bench import Frames, Mount, cloud_xyz  # noqa: E402


def voxel(p, v):
    k = np.floor(p / v).astype(np.int64)
    _, i = np.unique(k, axis=0, return_index=True)
    return p[np.sort(i)]


def info(P):
    from scipy.spatial import cKDTree
    if len(P) < 50:
        return None
    t = cKDTree(P)
    _, idx = t.query(P, k=8)
    Q = P[idx] - P[idx].mean(1, keepdims=True)
    C = np.einsum("nki,nkj->nij", Q, Q) / 8.0
    w, V = np.linalg.eigh(C)
    share = w[:, 0] / np.maximum(w.sum(1), 1e-12)
    pl = share < 0.03
    if pl.sum() < 30:
        return None
    n = V[pl, :, 0]
    p = P[pl]
    Ht = np.einsum("ni,nj->ij", n, n) / len(n)
    m = np.cross(p, n)
    Hr = np.einsum("ni,nj->ij", m, m) / len(n)
    et = np.linalg.eigvalsh(Ht)
    er = np.linalg.eigvalsh(Hr)
    w2, V2 = np.linalg.eigh(Ht[:2, :2])
    return {"xy_min": float(w2[0]), "xy_weak_deg": float(np.degrees(math.atan2(V2[1, 0], V2[0, 0])) % 180),
            "ct": float(et[0] / max(et[-1], 1e-12)), "cr": float(er[0] / max(er[-1], 1e-12)), "planar": int(pl.sum())}


def rot_angle(R):
    return math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(R) - 1) / 2))))


def qR(x, y, z, w):
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def spearman(a, b):
    a, b = np.asarray(a), np.asarray(b)
    ok = np.isfinite(a) & np.isfinite(b)
    if ok.sum() < 10:
        return None
    ra = np.argsort(np.argsort(a[ok]))
    rb = np.argsort(np.argsort(b[ok]))
    return round(float(np.corrcoef(ra, rb)[0, 1]), 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--frames", type=Path, required=True)
    ap.add_argument("--odd", required=True, help="ODD label of this bag (environment class)")
    ap.add_argument("--cand", action="append", default=[], help="NAME=traj.csv (sensor-clock t,x,y,z,qx,qy,qz,qw)")
    ap.add_argument("--every", type=float, default=0.5)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    mount = Mount.from_frames(Frames.load(a.frames))
    Rbl = np.array([mount.fwd, mount.left, mount.up], float)
    o = np.array([mount.x, mount.y, 0.0])
    ts = get_typestore(Stores.ROS2_HUMBLE)
    ref = []
    with AnyReader([a.bag], default_typestore=ts) as rd:
        for c, t, raw in rd.messages(connections=[c for c in rd.connections if c.topic == "/nexwar_loc/lio/odom"]):
            m = rd.deserialize(raw, c.msgtype)
            p, q = m.pose.pose.position, m.pose.pose.orientation
            ref.append((m.header.stamp.sec + m.header.stamp.nanosec * 1e-9, p.x, p.y, p.z, q.x, q.y, q.z, q.w))
    trajs = {"ref": np.array(ref)}
    for s in a.cand:
        k, f = s.split("=", 1)
        rows = list(csv.DictReader(open(f)))
        trajs[k] = np.array([[float(r[c]) for c in ("t", "x", "y", "z", "qx", "qy", "qz", "qw")] for r in rows])

    def at(T, t):
        j = int(np.clip(np.searchsorted(T[:, 0], t), 1, len(T) - 1))
        j = j if abs(T[j, 0] - t) < abs(T[j - 1, 0] - t) else j - 1
        return None if abs(T[j, 0] - t) > 0.15 else T[j]

    out, last = [], -1e18
    with AnyReader([a.bag], default_typestore=ts) as rd:
        for c, t, raw in rd.messages(connections=[c for c in rd.connections if c.topic == "/front_lidar"]):
            if (t - last) / 1e9 < a.every:
                continue
            last = t
            msg = rd.deserialize(raw, c.msgtype)
            st = msg.header.stamp.sec + msg.header.stamp.nanosec * 1e-9
            pl = cloud_xyz(msg)
            pl = pl[np.isfinite(pl).all(1)]
            pb = pl @ Rbl.T + o
            pb = pb[~sb.body_mask(pb)]
            pb = pb[np.linalg.norm(pb, axis=1) <= 30.0]
            r = info(voxel(pb, 0.15))
            if r is None:
                continue
            r["t"] = round(st, 2)
            a0, a1 = at(trajs["ref"], st - 1.0), at(trajs["ref"], st + 1.0)
            if a0 is None or a1 is None:
                continue
            r["ref_d"] = float(np.linalg.norm(a1[1:4] - a0[1:4]))
            r["ref_ang"] = rot_angle(qR(*a0[4:]).T @ qR(*a1[4:]))
            for k, T in trajs.items():
                if k == "ref":
                    continue
                b0, b1 = at(T, st - 1.0), at(T, st + 1.0)
                if b0 is None or b1 is None:
                    r[f"{k}_dd"] = r[f"{k}_da"] = None
                    continue
                r[f"{k}_dd"] = abs(float(np.linalg.norm(b1[1:4] - b0[1:4])) - r["ref_d"])
                r[f"{k}_da"] = abs(rot_angle(qR(*b0[4:]).T @ qR(*b1[4:])) - r["ref_ang"])
            out.append(r)
    X = np.array([r["xy_min"] for r in out])
    q = lambda v, p: round(float(np.percentile(v, p)), 4) if len(v) else None  # noqa: E731
    summ = {"exp": "E-B03-OBS-01", "bag": str(a.bag), "odd": a.odd, "windows": len(out),
            "xy_min_p5_p50_p95": [q(X, 5), q(X, 50), q(X, 95)],
            "ct_p5_p50": [q([r["ct"] for r in out], 5), q([r["ct"] for r in out], 50)],
            "cr_p5_p50": [q([r["cr"] for r in out], 5), q([r["cr"] for r in out], 50)],
            "moving_share": round(float(np.mean([r["ref_d"] > 0.3 for r in out])), 3) if out else None,
            "candidates": {}}
    low = X <= np.percentile(X, 10) if len(X) else X
    for k in trajs:
        if k == "ref":
            continue
        dd = np.array([np.nan if r[f"{k}_dd"] is None else r[f"{k}_dd"] for r in out])
        da = np.array([np.nan if r[f"{k}_da"] is None else r[f"{k}_da"] for r in out])
        summ["candidates"][k] = {
            "spearman_xy_min_vs_dd": spearman(X, dd), "spearman_xy_min_vs_da": spearman(X, da),
            "dd_mean_low10pct_vs_rest_m": [round(float(np.nanmean(dd[low])), 4), round(float(np.nanmean(dd[~low])), 4)],
            "da_mean_low10pct_vs_rest_deg": [round(float(np.nanmean(da[low])), 3), round(float(np.nanmean(da[~low])), 3)],
            "dd_p95_m": round(float(np.nanpercentile(dd, 95)), 4)}
        # confound control: standing windows have ~0 disagreement; repeat on moving windows only (ref moved > 0.3 m / 2 s)
        mv = np.array([r["ref_d"] > 0.3 for r in out])
        if mv.sum() >= 20:
            Xm = X[mv]
            lowm = Xm <= np.percentile(Xm, 10)
            summ["candidates"][k]["moving_only"] = {
                "n": int(mv.sum()), "spearman_xy_min_vs_dd": spearman(Xm, dd[mv]), "spearman_xy_min_vs_da": spearman(Xm, da[mv]),
                "dd_mean_low10pct_vs_rest_m": [round(float(np.nanmean(dd[mv][lowm])), 4), round(float(np.nanmean(dd[mv][~lowm])), 4)],
                "spearman_speed_vs_dd": spearman(np.array([r["ref_d"] for r in out])[mv], dd[mv])}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "summary.json").write_text(json.dumps(summ, indent=1, ensure_ascii=False))
    with (a.out / "windows.jsonl").open("w") as f:
        for r in out:
            f.write(json.dumps(r) + "\n")
    print(json.dumps(summ, ensure_ascii=False))


if __name__ == "__main__":
    main()
