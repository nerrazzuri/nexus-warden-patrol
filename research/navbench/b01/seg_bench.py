#!/usr/bin/env python3
"""E-B01-SEG-01: ground segmentation / obstacle classification candidates on real front-lidar scans with
synthetic, ray-consistent object insertion (constructed truth). Research only.

Methods (same 80 x 80, 0.1 m body-frame grid as production, same height band h_lo..h_hi = 0.15..1.30 m,
same drop rule -0.15 m within 3 m):
  prod   production nexwar_localizer.obstacles: per-frame local RANSAC plane (fit_ground, the
         _local_ground parameters, no hold) + classify_full (incl. speckle filter). Unmodified code.
  pwpp   Patchwork++ (upstream pypatchworkpp, url-kaist) ground labels; ground height per 0.5 m cell =
         median z of its ground points (fallback: production plane); a non-ground point is an obstacle when
         its height above that cell's ground is in the band; ground points below cell ground - 0.15 m
         within 3 m are drops. No speckle filter (reported as is).
  elev   PROXY (our own simplified elevation idea, not an upstream algorithm): per 0.1 m cell lowest
         point in a 0.5 m neighbourhood = local ground; band/drop rules as above.

Truth by construction: an object is inserted into a real scan by ray casting from the lidar origin
(points whose ray enters the object before their measured range are moved to the entry point; for a hole,
ground points inside the footprint are pushed down along their ray). Rays that returned nothing in the
real scan cannot hit the object (conservative). Objects:
  box   0.3 x 0.3 x 0.5 m     low  0.4 x 0.4 x 0.20 m (just above h_lo)
  person 0.4 x 0.4 x 1.7 m     hole 0.5 x 0.5 m, 0.5 m deep (negative obstacle)
placed 1 / 2 / 3 m in front of the body front edge at bearing 0 / +-15 deg.
Metrics: detection (v2) = a NEW occupied cell vs. the same method on the unmodified scan, in the object
footprint (dilated 1 cell); `preocc` = placements whose footprint was already occupied before insertion; on the UNMODIFIED frames,
occupied cells within 3 m (no truth: reported as an agreement/proxy number, not a false-positive rate);
per-frame time.
"""
from __future__ import annotations

import argparse, json, math, sys, time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
for _p in ("packages/contract/src", "packages/localizer/src"):
    sys.path.insert(0, str(ROOT / _p))
from nexwar_localizer.build import cloud_xyz  # noqa: E402
from nexwar_localizer.frames import Frames  # noqa: E402
from nexwar_localizer.obstacles import (LOCAL_GROUND_R_M, LOCAL_ITERS, LOCAL_MAX_PTS, Config,  # noqa: E402
                                        Mount, classify_full, fit_ground)

CFG = Config()
N, RES = CFG.size, CFG.res
FRONT = CFG.body_len / 2
OBJ = {"box": (0.3, 0.3, 0.5), "low10": (0.4, 0.4, 0.10), "low15": (0.4, 0.4, 0.15), "low20": (0.4, 0.4, 0.20),
       "low25": (0.4, 0.4, 0.25), "person": (0.4, 0.4, 1.7), "hole": (0.5, 0.5, -0.5)}
#: terrain warps (constructed truth): ramps and a 0.10 m step are traversable (any NEW occupied cell on them is
#: a false obstacle); a 0.20 m step must be flagged. Applied to every point beyond X0 m ahead of the body
#: centre and within |y| < 2 m (the world rises / steps up). Pitch rotates the whole cloud (robot pitching).
X0 = 1.5
TERRAIN = {"ramp5": ("ramp", 5.0), "ramp10": ("ramp", 10.0), "ramp15": ("ramp", 15.0),
           "step10": ("step", 0.10), "step20": ("step", 0.20), "pitch+4": ("pitch", 4.0), "pitch-4": ("pitch", -4.0)}
DISTS = (1.0, 2.0, 3.0)
BEARINGS = (0.0, 15.0, -15.0)


def ground_z(plane, x, y):
    (nx, ny, nz), h = plane
    return -(h + nx * x + ny * y) / nz


def insert(p, o, plane, kind, cx, cy):
    """Return modified copy of p (body frame) and whether any point changed."""
    sx, sy, H = OBJ[kind]
    x0, x1, y0, y1 = cx - sx / 2, cx + sx / 2, cy - sy / 2, cy + sy / 2
    zg = ground_z(plane, cx, cy)
    q = p.copy()
    d = p - o
    r = np.linalg.norm(d, axis=1)
    u = d / np.maximum(r, 1e-9)[:, None]
    if H > 0:
        z0, z1 = zg, zg + H
        lo = np.array([x0, y0, z0]) - o
        hi = np.array([x1, y1, z1]) - o
        with np.errstate(divide="ignore", invalid="ignore"):
            t1, t2 = lo / u, hi / u
        tmin = np.nanmax(np.minimum(t1, t2), axis=1)
        tmax = np.nanmin(np.maximum(t1, t2), axis=1)
        hit = (tmax >= tmin) & (tmin > 0) & (tmin < r)
        q[hit] = o + u[hit] * tmin[hit, None]
        return q, int(hit.sum())
    # hole: ground points inside the footprint are pushed down along their ray to the bottom or far wall
    inside = (p[:, 0] >= x0) & (p[:, 0] <= x1) & (p[:, 1] >= y0) & (p[:, 1] <= y1) & \
        (np.abs(p[:, 2] - zg) < 0.08)
    zb = zg + H
    with np.errstate(divide="ignore", invalid="ignore"):
        tb = (zb - o[2]) / u[:, 2]                       # to the bottom plane
        tw = (x1 - o[0]) / u[:, 0]                       # to the far wall (x = x1)
    t = np.where(inside, np.minimum(np.where(tb > 0, tb, np.inf), np.where(tw > 0, tw, np.inf)), r)
    q[inside] = o + u[inside] * t[inside, None]
    return q, int(inside.sum())


def warp(p, kind, v):
    q = p.copy()
    sel = (p[:, 0] > X0) & (np.abs(p[:, 1]) < 2.0)
    if kind == "ramp":
        q[sel, 2] += math.tan(math.radians(v)) * (p[sel, 0] - X0)
    elif kind == "step":
        q[sel, 2] += v
    else:
        a = math.radians(v)
        c, s_ = math.cos(a), math.sin(a)
        x, z = p[:, 0].copy(), p[:, 2].copy()
        q[:, 0], q[:, 2] = c * x + s_ * z, -s_ * x + c * z
    return q


def region(x_lo, x_hi, y_half):
    c = (np.arange(N) - N / 2 + 0.5) * RES
    X, Y = np.meshgrid(c, c, indexing="ij")
    return ((X >= x_lo) & (X <= x_hi) & (np.abs(Y) <= y_half)).ravel()


def cells(x, y):
    return (np.floor(x / RES + N / 2).astype(int), np.floor(y / RES + N / 2).astype(int))


def grid_from(p, h_rel, obstacle_pts_mask, drop_mask):
    occ = np.zeros(N * N, np.uint8)
    m = obstacle_pts_mask | drop_mask
    r, c = cells(p[m, 0], p[m, 1])
    ok = (r >= 0) & (r < N) & (c >= 0) & (c < N)
    occ[(r * N + c)[ok]] = 1
    return occ


def body_mask(p):
    hl, hw = CFG.body_len / 2 + CFG.margin, CFG.body_wid / 2 + CFG.margin
    return (np.abs(p[:, 0]) <= hl) & (np.abs(p[:, 1]) <= hw)


def m_prod(p, plane):
    occ, _, _ = classify_full(p, plane[1], CFG, plane[0])
    return np.frombuffer(occ, np.uint8)


def m_pwpp(p, plane, pw, o):
    rel = p - o
    pw.estimateGround(np.ascontiguousarray(np.c_[rel, np.zeros(len(rel))], dtype=np.float64))
    gi = np.asarray(pw.getGroundIndices() if hasattr(pw, "getGroundIndices") else [], dtype=int)
    ground = np.zeros(len(p), bool)
    if len(gi):
        ground[gi] = True
    else:                                                 # older bindings: match returned ground points
        gp = np.asarray(pw.getGround())[:, :3] + o
        from scipy.spatial import cKDTree
        if len(gp):
            ground[cKDTree(gp).query(p, distance_upper_bound=1e-4)[0] < 1e-4] = True
    # ground height per 0.5 m cell
    gz = {}
    gx = np.floor(p[ground, 0] / 0.5).astype(int)
    gy = np.floor(p[ground, 1] / 0.5).astype(int)
    for (i, j), z in zip(zip(gx, gy), p[ground, 2]):
        gz.setdefault((i, j), []).append(z)
    gzm = {k: float(np.median(v)) for k, v in gz.items()}
    ci = np.floor(p[:, 0] / 0.5).astype(int)
    cj = np.floor(p[:, 1] / 0.5).astype(int)
    zref = np.array([gzm.get((i, j), ground_z(plane, x, y)) for i, j, x, y in zip(ci, cj, p[:, 0], p[:, 1])])
    h = p[:, 2] - zref
    nb = ~body_mask(p)
    obst = nb & ~ground & (h >= CFG.h_lo) & (h <= CFG.h_hi)
    drop = nb & (h < -CFG.drop) & (np.hypot(p[:, 0], p[:, 1]) <= CFG.near)
    return grid_from(p, h, obst, drop)


def m_elev(p, plane):
    r, c = cells(p[:, 0], p[:, 1])
    ok = (r >= 0) & (r < N) & (c >= 0) & (c < N)
    zmin = np.full((N, N), np.inf)
    np.minimum.at(zmin, (r[ok], c[ok]), p[ok, 2])
    k = 2                                                 # 5 x 5 cells = 0.5 m
    pad = np.pad(zmin, k, constant_values=np.inf)
    loc = np.min([pad[k + dr:k + dr + N, k + dc:k + dc + N] for dr in range(-k, k + 1) for dc in range(-k, k + 1)],
                 axis=0)
    zref = np.where(ok, loc[np.clip(r, 0, N - 1), np.clip(c, 0, N - 1)], np.inf)
    zplane = ground_z(plane, p[:, 0], p[:, 1])
    zref = np.where(np.isfinite(zref), np.minimum(zref, zplane + 0.3), zplane)   # cap: don't treat a wall top as floor
    h = p[:, 2] - zref
    nb = ~body_mask(p)
    obst = nb & (h >= CFG.h_lo) & (h <= CFG.h_hi)
    drop = nb & (p[:, 2] - zplane < -CFG.drop) & (np.hypot(p[:, 0], p[:, 1]) <= CFG.near)
    return grid_from(p, h, obst, drop)


def footprint_cells(cx, cy, sx, sy, dil=1):
    xs = np.arange(cx - sx / 2, cx + sx / 2 + 1e-9, RES / 2)
    ys = np.arange(cy - sy / 2, cy + sy / 2 + 1e-9, RES / 2)
    X, Y = np.meshgrid(xs, ys)
    r, c = cells(X.ravel(), Y.ravel())
    s = set()
    for a, b in zip(r, c):
        for dr in range(-dil, dil + 1):
            for dc in range(-dil, dil + 1):
                if 0 <= a + dr < N and 0 <= b + dc < N:
                    s.add((a + dr) * N + b + dc)
    return np.array(sorted(s))


def near_cells():
    c = (np.arange(N) - N / 2 + 0.5) * RES
    X, Y = np.meshgrid(c, c, indexing="ij")
    return (np.hypot(X, Y) <= 3.0).ravel()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--frames", type=Path, required=True)
    ap.add_argument("--stride", type=int, default=20)
    ap.add_argument("--max-frames", type=int, default=150)
    ap.add_argument("--out", type=Path, required=True)
    # E-B01-EXT-01 (extrinsic sensitivity): the scene (insertion / warp) is built with the reference mount from
    # --frames; the methods then see the points through a perturbed mount: rotation roll,pitch,yaw (deg) about the
    # lidar origin, then translation dx,dy,dz (m). Object footprints are moved by the same transform (detection,
    # not localisation, is scored).
    ap.add_argument("--perturb", default="0,0,0,0,0,0", help="roll,pitch,yaw_deg,dx,dy,dz_m")
    ap.add_argument("--methods", default="prod,pwpp,elev")
    ap.add_argument("--seed-offset", type=int, default=0,
                    help="noise-floor control for E-B01-EXT: methods refit the ground with RANSAC seed i+K (scene/truth "
                         "fit unchanged); with perturb 0 this isolates RANSAC sampling variation from extrinsic effect")
    a = ap.parse_args()
    import pypatchworkpp
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    prm = pypatchworkpp.Parameters()
    prm.verbose = False
    mount = Mount.from_frames(Frames.load(a.frames))
    o = mount.to_base(np.zeros((1, 3)))[0]
    pr = [float(v) for v in a.perturb.split(",")]
    assert len(pr) == 6, a.perturb
    rr_, pp_, yy_ = (math.radians(v) for v in pr[:3])
    Rx = np.array([[1, 0, 0], [0, math.cos(rr_), -math.sin(rr_)], [0, math.sin(rr_), math.cos(rr_)]])
    Ry = np.array([[math.cos(pp_), 0, math.sin(pp_)], [0, 1, 0], [-math.sin(pp_), 0, math.cos(pp_)]])
    Rz = np.array([[math.cos(yy_), -math.sin(yy_), 0], [math.sin(yy_), math.cos(yy_), 0], [0, 0, 1]])
    Rd, td = Rz @ Ry @ Rx, np.array(pr[3:])
    ident = not any(pr)

    def P(x):
        return x if ident else (x - o) @ Rd.T + o + td
    methods = [m for m in a.methods.split(",") if m]
    near = near_cells()
    ahead = region(X0 + 0.15, X0 + 2.5, 1.0)          # the warped area (minus the first 0.15 m)
    edge = region(X0 - 0.1, X0 + 0.4, 1.0)            # step edge
    terr = {m: {k: {"new_occ_cells": [], "flagged": 0, "n": 0} for k in TERRAIN} for m in methods}
    res = {m: {k: {d: [0, 0, 0, 0, 0] for d in DISTS} for k in OBJ} for m in methods}
    base_occ = {m: [] for m in res}
    times = {m: [] for m in res}
    used = skipped = 0
    plane = None
    with AnyReader([a.bag], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        conns = [c for c in rd.connections if c.topic == "/front_lidar"]
        for i, (con, t, raw) in enumerate(rd.messages(connections=conns)):
            if i % a.stride:
                continue
            if used >= a.max_frames:
                break
            p_true = mount.to_base(cloud_xyz(rd.deserialize(raw, con.msgtype)))
            g = fit_ground(p_true, iters=LOCAL_ITERS, seed=i, max_pts=LOCAL_MAX_PTS, r_max=LOCAL_GROUND_R_M)
            if g is None:
                skipped += 1
                continue
            plane_true = (g[0], g[1])              # scene construction (reference mount)
            p = P(p_true)                          # what the methods see
            if not ident or a.seed_offset:
                g = fit_ground(p, iters=LOCAL_ITERS, seed=i + a.seed_offset, max_pts=LOCAL_MAX_PTS, r_max=LOCAL_GROUND_R_M)
                if g is None:
                    skipped += 1
                    continue
            plane = (g[0], g[1])
            prm.sensor_height = float(g[1])
            pw = pypatchworkpp.patchworkpp(prm)
            used += 1
            fns = {"prod": lambda q: m_prod(q, plane), "pwpp": lambda q: m_pwpp(q, plane, pw, o + td),
                   "elev": lambda q: m_elev(q, plane)}
            fns = {m: fns[m] for m in methods}
            for m, fn in fns.items():
                t0 = time.perf_counter()
                occ = fn(p)
                times[m].append(time.perf_counter() - t0)
                base_occ[m].append(int(occ[near].sum()))
            base = {m: fn(p) for m, fn in fns.items()}
            for tk, (kind, v) in TERRAIN.items():
                q = P(warp(p_true, kind, v))
                if kind == "pitch":
                    gq = fit_ground(q, iters=LOCAL_ITERS, seed=i + a.seed_offset, max_pts=LOCAL_MAX_PTS, r_max=LOCAL_GROUND_R_M)
                    if gq is None:
                        continue
                    pl = (gq[0], gq[1])
                    tf = {"prod": lambda x: m_prod(x, pl), "pwpp": lambda x: m_pwpp(x, pl, pw, o + td),
                          "elev": lambda x: m_elev(x, pl)}
                    tf = {m: tf[m] for m in methods}
                    reg = near
                else:
                    tf = fns
                    reg = edge if kind == "step" else ahead
                for m, fn in tf.items():
                    occ = fn(q)
                    new = (occ == 1) & (base[m] == 0) & reg
                    terr[m][tk]["new_occ_cells"].append(int(new.sum()))
                    terr[m][tk]["flagged"] += int(new.any())
                    terr[m][tk]["n"] += 1
            for kind, (sx, sy, H) in OBJ.items():
                for d in DISTS:
                    for b in BEARINGS:
                        rr = FRONT + d + sx / 2
                        cx, cy = rr * math.cos(math.radians(b)), rr * math.sin(math.radians(b))
                        q, nchg = insert(p_true, o, plane_true, kind, cx, cy)
                        if nchg < 3:                      # object not observable in this scan
                            continue
                        q = P(q)
                        c2 = P(np.array([[cx, cy, ground_z(plane_true, cx, cy)]]))[0]
                        fp = footprint_cells(float(c2[0]), float(c2[1]), sx, sy)
                        for m, fn in fns.items():
                            occ = fn(q)
                            # v2: detection = a NEW occupied cell in the footprint vs. the same method on the
                            # unmodified scan (v1 counted cells that were already occupied: busy real scenes)
                            res[m][kind][d][0] += int(((occ[fp] == 1) & (base[m][fp] == 0)).any())
                            res[m][kind][d][1] += 1
                            pre = bool((base[m][fp] == 1).any())
                            res[m][kind][d][2] += int(pre)
                            if not pre:                   # clean placement: footprint empty before insertion
                                res[m][kind][d][3] += int(((occ[fp] == 1) & (base[m][fp] == 0)).any())
                                res[m][kind][d][4] += 1
    out = {"bag": str(a.bag), "perturb": a.perturb, "methods": methods, "frames_used": used, "frames_no_ground": skipped, "stride": a.stride,
           "pypatchworkpp": getattr(pypatchworkpp, "__version__", "1.4.1 (pip metadata)"),
           "detection": {m: {k: {str(d): {"hit": v[0], "n": v[1], "preocc": v[2], "rate": round(v[0] / v[1], 3) if v[1] else None,
                                 "clean_hit": v[3], "clean_n": v[4], "clean_rate": round(v[3] / v[4], 3) if v[4] else None}
                                 for d, v in kv.items()} for k, kv in mv.items()} for m, mv in res.items()},
           "occupied_cells_within_3m_unmodified": {m: {"mean": round(float(np.mean(v)), 1),
                                                       "p95": float(np.percentile(v, 95))} for m, v in base_occ.items()},
           "terrain": {m: {k: {"frames_with_new_occ": f"{v['flagged']}/{v['n']}",
                               "rate": round(v["flagged"] / v["n"], 3) if v["n"] else None,
                               "new_occ_cells_mean": round(float(np.mean(v["new_occ_cells"])), 2) if v["n"] else None}
                           for k, v in tv.items()} for m, tv in terr.items()},
           "time_ms": {m: {"median": round(1e3 * float(np.median(v)), 1), "p95": round(1e3 * float(np.percentile(v, 95)), 1)}
                       for m, v in times.items()}}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(json.dumps({k: out[k] for k in ("frames_used", "occupied_cells_within_3m_unmodified", "time_ms")}))
    for m in res:
        print(m, {k: [out["detection"][m][k][str(d)]["rate"] for d in DISTS] for k in OBJ})
        print("  terrain", {k: out["terrain"][m][k]["rate"] for k in TERRAIN})


if __name__ == "__main__":
    main()
