#!/usr/bin/env python3
"""E-B01-BAND-01 sanity checks on a band_replay.py output dir (research only):
- grid statistics (known / occ fraction, rear used, self-check),
- odometry <-> lidar consistency: occupied cells of grid j mapped into grid i through the odometry
  relative pose vs. through a mirrored relative pose (yaw sign flipped) vs. identity (no motion).
  If odometry (pose + yaw sign) is right, the odometry hypothesis must overlap best."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np


def dilate(m):
    d = m.copy()
    d[1:] |= m[:-1]; d[:-1] |= m[1:]
    e = d.copy()
    e[:, 1:] |= d[:, :-1]; e[:, :-1] |= d[:, 1:]
    return e


def overlap(occ_i, occ_j, rel, n, res):
    """fraction of occ cells of j (mapped by rel = (dx, dy, dyaw) of j in i's frame) on dilated occ_i."""
    r, c = np.nonzero(occ_j)
    if len(r) < 10:
        return np.nan
    x = (r - n / 2 + 0.5) * res
    y = (c - n / 2 + 0.5) * res
    cs, sn = math.cos(rel[2]), math.sin(rel[2])
    xi, yi = rel[0] + cs * x - sn * y, rel[1] + sn * x + cs * y
    ri = np.floor(xi / res + n / 2).astype(int)
    ci = np.floor(yi / res + n / 2).astype(int)
    inb = (ri >= 0) & (ri < n) & (ci >= 0) & (ci < n)
    if inb.sum() < 10:
        return np.nan
    D = dilate(occ_i)
    return float(D[ri[inb], ci[inb]].mean())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--lag", type=float, default=1.0)
    a = ap.parse_args()
    z = np.load(a.run / "grids.npz")
    n, res = int(z["size"]), float(z["res"])
    t, pose, chk = z["t"], z["pose"], z["check"]
    occ = np.unpackbits(z["occ"], axis=1)[:, :n * n].reshape(-1, n, n).astype(bool)
    known = np.unpackbits(z["known"], axis=1)[:, :n * n].reshape(-1, n, n).astype(bool)
    ok = (chk == "ok") & np.isfinite(pose).all(1)
    out = {"grids": int(len(t)), "grids_ok": int(ok.sum()),
           "known_frac_q": np.quantile(known[ok].mean((1, 2)), [0.05, 0.5, 0.95]).round(3).tolist()
           if ok.any() else None,
           "occ_frac_q": np.quantile(occ[ok].mean((1, 2)), [0.05, 0.5, 0.95]).round(4).tolist()
           if ok.any() else None,
           "rear_used_frac": float(z["rear"][ok].mean()) if ok.any() else None}
    # body-side band visibility (|x| <= 0.515, 0.29 < |y| <= 1.0): how often it is unknown
    c = (np.arange(n) - n / 2 + 0.5) * res
    X, Y = np.meshgrid(c, c, indexing="ij")
    side = (np.abs(X) <= 0.93 / 2 + 0.05) & (np.abs(Y) > 0.48 / 2 + 0.05) & (np.abs(Y) <= 1.0)
    if ok.any():
        out["side_band_known_frac_q"] = np.quantile(known[ok][:, side].mean(1), [0.05, 0.5, 0.95]).round(3).tolist()
    idx = np.nonzero(ok)[0]
    res_l = {"odom": [], "mirror": [], "identity": []}
    moves = []
    for i in idx:
        j = int(np.searchsorted(t, t[i] + a.lag))
        if j >= len(t) or not ok[j] or abs(t[j] - t[i] - a.lag) > 0.15:
            continue
        pi, pj = pose[i], pose[j]
        cs, sn = math.cos(pi[2]), math.sin(pi[2])
        dx, dy = pj[0] - pi[0], pj[1] - pi[1]
        rel = (cs * dx + sn * dy, -sn * dx + cs * dy, math.remainder(pj[2] - pi[2], 2 * math.pi))
        if abs(rel[2]) < 0.15 and math.hypot(rel[0], rel[1]) < 0.3:
            continue
        moves.append(rel)
        res_l["odom"].append(overlap(occ[i], occ[j], rel, n, res))
        res_l["mirror"].append(overlap(occ[i], occ[j], (rel[0], -rel[1], -rel[2]), n, res))
        res_l["identity"].append(overlap(occ[i], occ[j], (0.0, 0.0, 0.0), n, res))
    out["reg_pairs"] = len(moves)
    for k, v in res_l.items():
        v = np.array(v, float)
        out[f"reg_{k}_median"] = round(float(np.nanmedian(v)), 3) if len(v) else None
    if moves:
        o, m = np.array(res_l["odom"]), np.array(res_l["mirror"])
        good = np.isfinite(o) & np.isfinite(m)
        out["reg_odom_beats_mirror_frac"] = round(float((o[good] > m[good]).mean()), 3)
        idn = np.array(res_l["identity"])
        g2 = np.isfinite(o) & np.isfinite(idn)
        out["reg_odom_beats_identity_frac"] = round(float((o[g2] > idn[g2]).mean()), 3)
    print(json.dumps(out, ensure_ascii=False))
    (a.run / "sanity.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
