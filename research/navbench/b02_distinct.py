#!/usr/bin/env python3
"""E-B02-DIST: map distinctiveness ("places that look alike") from the map alone. Research only.

For sample positions p on free floor (grid step --step), build a VIRTUAL scan from the map itself:
map points within --radius of p, height-banded above local ground, with a 2D visibility cut (per 1-degree bearing
keep only points no farther than the first low-band occluder + 0.3 m). Correlate that virtual scan against the whole
map with the same multi-band BEV correlator idea as b02_ambiguity.py (cached map spectra) over all headings.

Truth is known by construction (p, yaw 0). Report per position:
  s_true   best score within 1 m / 15 deg of truth
  s_alias  best score with |dxy| > 2 m OR |dyaw| > 30 deg
  ratio    s_alias / s_true  (>= 0.9 -> ALIAS: another place/heading looks about as good)
Caveat: a map-made virtual scan has no dynamic objects, no noise and full vertical coverage, so it is MORE
informative than a real scan: aliases found here are a lower bound of real ambiguity.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
for p in ("packages/contract/src", "packages/localizer/src"):
    sys.path.insert(0, str(ROOT / p))

BANDS = [(0.3, 0.9), (0.9, 1.6), (1.6, 3.0), (3.0, 8.0)]


def ground_grid(xy, z, res, origin, shape):
    from scipy import ndimage
    ij = np.floor((xy - origin) / res).astype(int)
    ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < shape[0]) & (ij[:, 1] < shape[1])
    g = np.full(shape, 1e9)
    np.minimum.at(g, (ij[ok, 0], ij[ok, 1]), z[ok])
    g = ndimage.minimum_filter(g, size=max(3, int(round(1.8 / res)) | 1), mode="nearest")
    bad = g > 1e8
    if bad.any():
        idx = ndimage.distance_transform_edt(bad, return_distances=False, return_indices=True)
        g = g[tuple(idx)]
    return g


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--res", type=float, default=0.3)
    ap.add_argument("--step", type=float, default=4.0)
    ap.add_argument("--radius", type=float, default=30.0)
    ap.add_argument("--yaw-step", type=float, default=5.0)
    ap.add_argument("--max-pos", type=int, default=400)
    ap.add_argument("--free-weight", type=float, default=1.0, help="weight of free-space violation penalty")
    ap.add_argument("--probe", default="", help="x,y;x,y extra positions (map plane, body centre ~ sensor)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    import open3d as o3d
    from scipy import ndimage
    from nexwar_localizer.frames import Frames
    from nexwar_contract.planning.costmap import load_floor

    fr = Frames.load(a.map / "frames.json")
    L = np.array(fr.level_matrix())
    P = np.asarray(o3d.io.read_point_cloud(str(a.map / "superlio_map.pcd")).points) @ L.T
    res = a.res
    lo, hi = P[:, :2].min(0) - 2, P[:, :2].max(0) + 2
    origin = lo
    shape = tuple(np.ceil((hi - lo) / res).astype(int))
    G = ground_grid(P[:, :2], P[:, 2], res, origin, shape)
    ij = np.floor((P[:, :2] - origin) / res).astype(int)
    h = P[:, 2] - G[ij[:, 0], ij[:, 1]]
    band = np.full(len(P), -1)
    for b, (l, u) in enumerate(BANDS):
        band[(h >= l) & (h < u)] = b
    keep = band >= 0
    P, ij, band = P[keep], ij[keep], band[keep]
    M = np.zeros((len(BANDS), *shape), np.float32)
    M[band, ij[:, 0], ij[:, 1]] = 1
    Mdil = np.stack([ndimage.binary_dilation(m > 0).astype(np.float32) for m in M])
    R = int(math.ceil(a.radius / res))
    K = 2 * R + 1
    fshape = (shape[0] + K - 1, shape[1] + K - 1)
    FM = np.fft.rfft2(Mdil, s=fshape)                         # cached map spectra, per band
    # occupancy that a free-space ray must NOT cross (low bands, undilated): negative evidence breaks aliasing
    FLOW = np.fft.rfft2(((M[0] + M[1]) > 0).astype(np.float32), s=fshape)

    # free floor -> valid search cells and sample positions (floor grid is map-plane 2D, same frame as levelled map)
    free, fres, forg = load_floor(a.map)
    free = np.asarray(free, bool)                             # [row=y, col=x] bottom-up per load_floor convention
    def floor_free(x, y):
        c, r = int((x - forg[0]) / fres), int((y - forg[1]) / fres)
        return 0 <= r < free.shape[0] and 0 <= c < free.shape[1] and free[r, c]
    gx = np.arange(origin[0], origin[0] + shape[0] * res, res) + res / 2
    gy = np.arange(origin[1], origin[1] + shape[1] * res, res) + res / 2
    valid = np.zeros(shape, bool)
    for i, x in enumerate(gx):
        for j, y in enumerate(gy):
            valid[i, j] = floor_free(x, y)
    pos = []
    for x in np.arange(lo[0], hi[0], a.step):
        for y in np.arange(lo[1], hi[1], a.step):
            if floor_free(x, y):
                pos.append((float(x), float(y), "grid"))
    rng = np.random.default_rng(3)
    if len(pos) > a.max_pos:
        pos = [pos[i] for i in sorted(rng.choice(len(pos), a.max_pos, replace=False))]
    for s in filter(None, a.probe.split(";")):
        x, y = map(float, s.split(","))
        pos.append((x, y, "probe"))
    yaws = np.radians(np.arange(-180, 180, a.yaw_step))
    t_build = time.time() - t0
    rows = []
    from scipy.spatial import cKDTree
    kd = cKDTree(P[:, :2])
    occl_band = band <= 1                                     # 0.3-1.6 m above ground occludes
    for (px, py, kind) in pos:
        idx = np.array(kd.query_ball_point([px, py], a.radius))
        if len(idx) < 50:
            continue
        Q = P[idx]
        d = np.hypot(Q[:, 0] - px, Q[:, 1] - py)
        br = np.floor((np.degrees(np.arctan2(Q[:, 1] - py, Q[:, 0] - px)) + 180)).astype(int) % 360
        first = np.full(360, a.radius + 1)
        oc = occl_band[idx] & (d > 0.6)
        np.minimum.at(first, br[oc], d[oc])
        vis = d <= first[br] + 0.3
        Q, qb = Q[vis], band[idx][vis]
        if len(Q) < 50:
            continue
        rel = Q[:, :2] - [px, py]
        # free-space samples along each 1-degree ray, from 0.6 m to (first low-band hit - 0.3 m) or radius
        fr_rel = []
        for b in range(360):
            rb = min(first[b], a.radius) - 0.3
            if rb <= 0.6:
                continue
            th = math.radians(b - 180 + 0.5)
            t = np.arange(0.6, rb, res / 2)
            fr_rel.append(np.c_[t * math.cos(th), t * math.sin(th)])
        fr_rel = np.vstack(fr_rel) if fr_rel else np.zeros((0, 2))
        scores = np.full((len(yaws), *shape), 0, np.float32)
        for k, yaw in enumerate(yaws):
            c, s = math.cos(yaw), math.sin(yaw)
            rr = rel @ np.array([[c, s], [-s, c]])           # = rel @ rot2(yaw).T: hypothesis heading yaw, truth is 0
            kij = np.floor(rr / res).astype(int) + R
            ok = (kij >= 0).all(1) & (kij < K).all(1)
            S = np.zeros((len(BANDS), K, K), np.float32)
            S[qb[ok], kij[ok, 0], kij[ok, 1]] = 1
            n = S.sum()
            FS = np.fft.rfft2(S[:, ::-1, ::-1], s=fshape)
            acc = np.fft.irfft2((FM * FS).sum(0), s=fshape)[R:R + shape[0], R:R + shape[1]] / max(n, 1)
            if len(fr_rel):
                fij = np.floor((fr_rel @ np.array([[c, s], [-s, c]])) / res).astype(int) + R
                okf = (fij >= 0).all(1) & (fij < K).all(1)
                FK = np.zeros((K, K), np.float32)
                FK[fij[okf, 0], fij[okf, 1]] = 1
                nf = FK.sum()
                pen = np.fft.irfft2(FLOW * np.fft.rfft2(FK[::-1, ::-1], s=fshape), s=fshape)[R:R + shape[0], R:R + shape[1]]
                acc = acc - pen / max(nf, 1) * a.free_weight
            acc[~valid] = 0
            scores[k] = acc
        ti, tj = int((px - origin[0]) / res), int((py - origin[1]) / res)
        rad = int(math.ceil(1.0 / res))
        kt = [k for k, yw in enumerate(yaws) if abs(math.degrees(yw)) <= 15]
        s_true = float(scores[kt][:, max(ti - rad, 0):ti + rad + 1, max(tj - rad, 0):tj + rad + 1].max())
        def best_outside(r_m, yaw_deg):
            m = np.ones_like(scores, bool)
            rr_ = int(math.ceil(r_m / res))
            kn = [k for k, yw in enumerate(yaws) if abs(math.degrees(yw)) <= yaw_deg]
            m[np.ix_(kn, range(max(ti - rr_, 0), min(ti + rr_ + 1, shape[0])),
                     range(max(tj - rr_, 0), min(tj + rr_ + 1, shape[1])))] = False
            alt = np.where(m, scores, -1)
            k, i, j = np.unravel_index(int(np.argmax(alt)), alt.shape)
            return float(alt[k, i, j]), [round(float(gx[i]), 2), round(float(gy[j]), 2), round(math.degrees(yaws[k]), 1)]
        s_near, at_near = best_outside(2.0, 30)            # incl. sliding 2-5 m along a corridor (local degeneracy)
        s_far, at_far = best_outside(5.0, 45)              # a different place or heading (global ambiguity)
        rows.append({"x": round(px, 2), "y": round(py, 2), "kind": kind, "n_vis": int(len(Q)),
                     "s_true": round(s_true, 3),
                     "ratio_near": round(s_near / max(s_true, 1e-6), 3), "near_at": at_near,
                     "ratio": round(s_far / max(s_true, 1e-6), 3), "alias_at": at_far,
                     "alias_shift_m": round(math.hypot(at_far[0] - px, at_far[1] - py), 2)})
    r = np.array([x["ratio"] for x in rows if x["kind"] == "grid"])
    summ = {"map": str(a.map), "res": res, "free_weight": a.free_weight,
            "score": "matched_fraction(dilated bands) - free_weight * fraction of free-ray cells hitting map low-band occupancy", "radius": a.radius, "yaw_step": a.yaw_step, "step": a.step,
            "n_positions": int(len(r)), "build_s": round(t_build, 1), "total_s": round(time.time() - t0, 1),
            "frac_ratio_ge_0.9": round(float((r >= 0.9).mean()), 3) if len(r) else None,
            "frac_ratio_ge_0.8": round(float((r >= 0.8).mean()), 3) if len(r) else None,
            "median_ratio": round(float(np.median(r)), 3) if len(r) else None,
            "ratio_def": "ratio = best score >5 m or >45 deg away / score at truth (global alias); ratio_near = best >2 m or >30 deg",
            "frac_near_ge_0.8": round(float(np.mean([x["ratio_near"] >= 0.8 for x in rows if x["kind"] == "grid"])), 3) if len(r) else None,
            "probes": [x for x in rows if x["kind"] == "probe"],
            "caveat": "virtual scans from the map are more informative than real scans: alias rate is a lower bound"}
    (a.out / "summary.json").write_text(json.dumps(summ, indent=1))
    with (a.out / "positions.jsonl").open("w") as f:
        for x in rows:
            f.write(json.dumps(x) + "\n")
    print(json.dumps(summ, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
