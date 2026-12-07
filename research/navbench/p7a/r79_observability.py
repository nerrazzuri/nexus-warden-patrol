#!/usr/bin/env python3
"""R79-1 (Phase 7A prereg p7a-prereg.md): synthetic single-plane 360-deg 2D scan observability on existing floor maps.
PROXY only: floor.pgm maps are 3D-slice products; scans are ray-cast from the map (no M10 reflectivity / noise model
/ motion distortion / occlusion / mounting).  Fisher information of point-to-line ICP in (x, y, theta) per sampled
free pose -> DEGENERATE_T (translational eigen ratio < 0.05), WEAK_YAW (theta information per point below the map-pooled
5th percentile), SPARSE (< 50 valid points).  Descriptive only, no gate.
Usage: r79_observability.py --out DIR"""
import argparse, hashlib, json, math
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path("/home/liang/Projects/D1_Max/d1max-patrol/runs")
MAPS = ["w70-dn/mall3", "w70-dn/office1", "field-c40221/maps-build/plaza-c40221-v2-shm", "w36-maps/office2-AC-v3"]
NBEAM, SIGMA, N_POSE, SEED, CLEAR = 1000, 0.02, 300, 7, 0.5


def load(m):
    d = ROOT / m
    y = {k.strip(): v.strip() for k, v in (l.split(":", 1) for l in open(d / "floor.yaml") if ":" in l)}
    res = float(y["resolution"])
    ox, oy = [float(v) for v in y["origin"].strip("[]").split(",")[:2]]
    im = np.asarray(Image.open(d / "floor.pgm"), dtype=np.uint8)[::-1]          # row 0 = y origin
    p = (255 - im.astype(float)) / 255.0
    occ = p > float(y.get("occupied_thresh", 0.65))
    free = p < float(y.get("free_thresh", 0.196))
    sha = hashlib.sha256(open(d / "floor.pgm", "rb").read()).hexdigest()
    return occ, free, res, (ox, oy), sha


def normals(occ):
    """unit normal per occupied pixel from PCA of occupied neighbours (5x5)."""
    H, W = occ.shape
    iy, ix = np.nonzero(occ)
    nrm = np.zeros((H, W, 2))
    offs = [(dy, dx) for dy in range(-2, 3) for dx in range(-2, 3)]
    for y, x in zip(iy, ix):
        pts = [(x + dx, y + dy) for dy, dx in offs if 0 <= y + dy < H and 0 <= x + dx < W and occ[y + dy, x + dx]]
        if len(pts) < 3:
            continue
        P = np.asarray(pts, float); P -= P.mean(0)
        w, v = np.linalg.eigh(P.T @ P)
        nrm[y, x] = v[:, 0]                           # smallest-variance direction = normal
    return nrm


def scan(occ, res, org, pose, rmax, rng):
    x, y, th = pose
    ang = th + np.linspace(-math.pi, math.pi, NBEAM, endpoint=False)
    rs = np.arange(0.1, rmax, res / 2)
    px = x + np.cos(ang)[:, None] * rs[None, :]
    py = y + np.sin(ang)[:, None] * rs[None, :]
    j = ((px - org[0]) / res).astype(int); i = ((py - org[1]) / res).astype(int)
    H, W = occ.shape
    inside = (i >= 0) & (j >= 0) & (i < H) & (j < W)
    hit = np.zeros_like(inside)
    hit[inside] = occ[i[inside], j[inside]]
    has = hit.any(1)
    k = hit.argmax(1)
    b = np.flatnonzero(has)
    r = rs[k[b]] + rng.normal(0, SIGMA, b.size)
    return ang[b], r, i[b, k[b]], j[b, k[b]]


def fisher(pose, ang, r, ci, cj, nrm):
    x, y, th = pose
    F = np.zeros((3, 3)); n_ok = 0
    for a, rr, i, j in zip(ang, r, ci, cj):
        n = nrm[i, j]
        if not n.any():
            continue
        px, py = x + rr * math.cos(a), y + rr * math.sin(a)
        # d(residual)/d(x, y, th): n . dp ; dp/dth = (-(py - y), (px - x))
        J = np.array([n[0], n[1], n[0] * -(py - y) + n[1] * (px - x)])
        F += np.outer(J, J); n_ok += 1
    return F / max(SIGMA ** 2, 1e-12), n_ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for m in MAPS:
        occ, free, res, org, sha = load(m)
        nrm = normals(occ)
        from scipy.ndimage import distance_transform_edt
        clear = distance_transform_edt(~occ) * res
        cand = np.argwhere(free & (clear >= CLEAR))
        rng = np.random.default_rng(SEED)
        pick = cand[rng.choice(len(cand), size=min(N_POSE, len(cand)), replace=False)]
        for rmax in (12.0, 25.0):
            for (i, j) in pick:
                pose = (org[0] + (j + 0.5) * res, org[1] + (i + 0.5) * res, rng.uniform(-math.pi, math.pi))
                ang, r, ci, cj = scan(occ, res, org, pose, rmax, rng)
                F, n = fisher(pose, ang, r, ci, cj, nrm)
                ev = np.linalg.eigvalsh(F[:2, :2]) if n else np.array([0.0, 0.0])
                rows.append({"map": m, "sha256": sha[:16], "rmax": rmax, "x": round(pose[0], 2), "y": round(pose[1], 2),
                             "n": n, "t_ratio": float(ev[0] / ev[1]) if ev[1] > 0 else 0.0,
                             "yaw_info_pp": float(F[2, 2] / n) if n else 0.0})
    yaw5 = {rm: float(np.percentile([r["yaw_info_pp"] for r in rows if r["rmax"] == rm and r["n"] >= 50], 5))
            for rm in (12.0, 25.0)}
    summ = []
    for m in MAPS:
        for rm in (12.0, 25.0):
            rr = [r for r in rows if r["map"] == m and r["rmax"] == rm]
            for r in rr:
                r["SPARSE"] = r["n"] < 50
                r["DEGENERATE_T"] = (not r["SPARSE"]) and r["t_ratio"] < 0.05
                r["WEAK_YAW"] = (not r["SPARSE"]) and r["yaw_info_pp"] < yaw5[rm]
            s = {"map": m, "sha256": rr[0]["sha256"], "rmax": rm, "poses": len(rr),
                 "SPARSE": sum(r["SPARSE"] for r in rr), "DEGENERATE_T": sum(r["DEGENERATE_T"] for r in rr),
                 "WEAK_YAW": sum(r["WEAK_YAW"] for r in rr),
                 "t_ratio_p10": round(float(np.percentile([r["t_ratio"] for r in rr], 10)), 3),
                 "worst": sorted(([r["x"], r["y"], round(r["t_ratio"], 3)] for r in rr if not r["SPARSE"]),
                                 key=lambda v: v[2])[:5]}
            summ.append(s)
            print(json.dumps(s, ensure_ascii=False))
    (a.out / "r79_poses.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (a.out / "r79_summary.json").write_text(json.dumps({"yaw_p5": yaw5, "maps": summ}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
