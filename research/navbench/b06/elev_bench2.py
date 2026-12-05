#!/usr/bin/env python3
"""R-ELEV / E-B06-ELEV-02 (round 2): terrain representation on a real recorded patrol with the robot's live LIO poses,
constructed objects FIXED IN THE WORLD, causal (each evaluation uses only scans up to that instant), paired maps
(A = unmodified scans, B = scans with the objects; same poses, same order). Research only; no ROS, no production change.

Differences from round 1 (elev_bench.py, kept unchanged for reproducibility)
- Objects live in the levelled world frame with a fixed yaw (path heading where they are placed); each scan is
  modified by ray-consistent insertion in the OBJECT frame, so the footprint no longer turns with the robot
  (round 1 smear up to 0.57 m). Holes: the ray goes to the bottom plane or the wall it exits through (any direction).
- Kinds: low10/15/20, box, curb12 (0.3 x 1.6 m, 0.12 m, across the path), holes depth x width
  0.10x0.3 / 0.30x0.6 / 0.50x1.0 / 0.50x0.3 (vertical walls only; 45 deg walls NOT implemented).
- Methods
  E01 prod_frame : production classify_full on the single scan (occ | suspect), per-frame
  E02 prod_view  : production ObstacleView fed every scan's classify_full grid + odometry, queried with lookup()
                   exactly as the guard does (band policy 'legacy' = field default). Research deviation: latency_s = 0
                   because the grid's acquisition time is known exactly here (the scan time).
  E04 emc        : upstream elevation_mapping_cupy @20a8a26b (as round 1), read as STATES, not only traversability:
                   observed (is_valid) / upper-bound only (inferred from rays: height UNCERTAIN) / unknown;
                   geometry (|elevation - ground| >= h, ground = the scan's own RANSAC plane at the object, the same
                   estimate production uses) is reported SEPARATELY from the upstream traversability CNN (ANYmal
                   weights, < safe_thresh) -- terrain geometry != traversability for D1 Max.
  E05            : E02 OR emc (geometry h=0.10) and E02 OR emc (traversability)
  E03 (local ground model) ended (Patchwork++ use ended, stage-4 frozen decision); E06/E07 (STVL) deferred.
- Per object observation the state is one of: detected / uncertain / unknown / clear (observed, not flagged);
  "detected" = flagged in B and not in A at the same place (paired).
- Unknown-as-free check: share of the forward corridor (|y| <= 0.35 m, 0.5-3.0 m ahead of the front) per state on
  map A, for emc and prod_view.
- --yaw-drift-deg-per-10m / --xy-drift-pct: the pose given to the maps drifts with path length (the scans stay
  physical). Objects are evaluated where the robot believes they are now (current estimated pose), which is what
  navigation consumes; the smear is counted as flagged cells within 1.5 m of the object.
- --review N: dumps N evenly spaced evaluation frames of map A (emc states + prod_view lookup grid + scan points)
  as npz for HUMAN adjudication of flagged cells (no truth is claimed for them here).
"""
from __future__ import annotations

import argparse, json, math, sys, time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path.insert(0, str(HERE.parents[1] / "b01"))
sys.path.insert(0, str(HERE.parent))
for _p in ("packages/robot-agent/src", "packages/contract/src"):
    sys.path.insert(0, str(ROOT / _p))
import seg_bench as sb  # noqa: E402
from seg_bench import (CFG, FRONT, LOCAL_GROUND_R_M, LOCAL_ITERS, LOCAL_MAX_PTS, Frames, Mount,  # noqa: E402
                       cloud_xyz, fit_ground)
from nexwar_localizer.obstacles import classify_full  # noqa: E402
import nexwar_agent.obstacles as obs  # noqa: E402
from nexwar_contract.obsbridge import Grid, pack_bits  # noqa: E402
from elev_bench import C_POSE_LIDAR, quat_R, rot_a_to_b  # noqa: E402

KINDS = {  # sx (along the object's x = path heading), sy, H (H < 0: hole depth)
    "low10": (0.4, 0.4, 0.10), "low15": (0.4, 0.4, 0.15), "low20": (0.4, 0.4, 0.20), "box": (0.3, 0.3, 0.5),
    "curb12": (0.3, 1.6, 0.12),
    "hole_d10_w30": (0.3, 0.3, -0.10), "hole_d30_w60": (0.6, 0.6, -0.30), "hole_d50_w100": (1.0, 1.0, -0.50),
    "hole_d50_w30": (0.3, 0.3, -0.50)}
ORDER = list(KINDS)
BINS = [(0.5, 1.0), (1.0, 2.0), (2.0, 3.0), (3.0, 3.8)]
SPEED_BINS = [(0.15, 0.5), (0.5, 1.0), (1.0, 9.0)]
GEOM_H = (0.05, 0.10)
STATES = ("detected", "uncertain", "unknown", "clear")


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def insert_obj(p, o, plane, dims, cx, cy, th):
    """Ray-consistent insertion of a box (H > 0) or a vertical-walled hole (H < 0) of footprint sx x sy centred at
    (cx, cy) with yaw th, all in the base frame. Returns the modified copy."""
    sx, sy, H = dims
    c, s = math.cos(th), math.sin(th)

    def to_o(P):
        dx, dy = P[..., 0] - cx, P[..., 1] - cy
        return np.stack([c * dx + s * dy, -s * dx + c * dy, P[..., 2]], -1)

    def from_o(P):
        return np.stack([c * P[:, 0] - s * P[:, 1] + cx, s * P[:, 0] + c * P[:, 1] + cy, P[:, 2]], -1)

    zg = sb.ground_z(plane, cx, cy)
    po, oo = to_o(p), to_o(np.asarray(o, float))
    d = po - oo
    r = np.linalg.norm(d, axis=1)
    u = d / np.maximum(r, 1e-9)[:, None]
    q = po.copy()
    with np.errstate(divide="ignore", invalid="ignore"):
        if H > 0:
            lo = np.array([-sx / 2, -sy / 2, zg]) - oo
            hi = np.array([sx / 2, sy / 2, zg + H]) - oo
            t1, t2 = lo / u, hi / u
            tmin = np.nanmax(np.minimum(t1, t2), axis=1)
            tmax = np.nanmin(np.maximum(t1, t2), axis=1)
            hit = (tmax >= tmin) & (tmin > 0) & (tmin < r)
            q[hit] = oo + u[hit] * tmin[hit, None]
        else:
            gz = sb.ground_z(plane, p[:, 0], p[:, 1])
            inside = (np.abs(po[:, 0]) <= sx / 2) & (np.abs(po[:, 1]) <= sy / 2) & (np.abs(p[:, 2] - gz) < 0.08)
            tb = (zg + H - oo[2]) / u[:, 2]
            tx = (np.where(u[:, 0] > 0, sx / 2, -sx / 2) - oo[0]) / u[:, 0]
            ty = (np.where(u[:, 1] > 0, sy / 2, -sy / 2) - oo[1]) / u[:, 1]
            cand = np.stack([np.where(tb > 0, tb, np.inf), np.where(tx > 0, tx, np.inf),
                             np.where(ty > 0, ty, np.inf)], 1)
            t = np.where(inside, np.maximum(np.min(cand, 1), r), r)   # never pull a point closer than the floor
            q[inside] = oo + u[inside] * t[inside, None]
    return from_o(q)


def foot_pts(cx, cy, th, sx, sy, step=0.05, pad=0.0):
    """sample points of a (padded) rotated footprint, in the same frame as (cx, cy)."""
    xs = np.arange(-sx / 2 - pad, sx / 2 + pad + 1e-9, step)
    ys = np.arange(-sy / 2 - pad, sy / 2 + pad + 1e-9, step)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    c, s = math.cos(th), math.sin(th)
    return np.c_[cx + c * X.ravel() - s * Y.ravel(), cy + s * X.ravel() + c * Y.ravel()]


def grid_idx(P):
    n, res = CFG.size, CFG.res
    r = np.floor(P[:, 0] / res + n / 2).astype(int)
    c = np.floor(P[:, 1] / res + n / 2).astype(int)
    ok = (r >= 0) & (r < n) & (c >= 0) & (c < n)
    return (r * n + c)[ok]


def category(det, unc, unk):
    return "detected" if det else ("uncertain" if unc else ("unknown" if unk else "clear"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--frames", type=Path, required=True)
    ap.add_argument("--spacing", type=float, default=6.0)
    ap.add_argument("--eval-stride", type=int, default=2)
    ap.add_argument("--max-s", type=float, default=1e9)
    ap.add_argument("--yaw-drift-deg-per-10m", type=float, default=0.0)
    ap.add_argument("--xy-drift-pct", type=float, default=0.0)
    ap.add_argument("--review", type=int, default=0)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    import cupy as cp
    import emc
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore

    mount = Mount.from_frames(Frames.load(a.frames))
    Rbl = np.array([mount.fwd, mount.left, mount.up], float)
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
            OR.append(quat_R(q.x, q.y, q.z, q.w) @ C_POSE_LIDAR)
    OT, OP, OR = np.array(OT), np.array(OP), np.array(OR)
    up_w = np.einsum("nij,j->ni", OR, up_l).mean(0)
    L = rot_a_to_b(up_w, np.array([0.0, 0.0, 1.0]))
    V = np.diff(OP, axis=0)
    spd = np.r_[np.linalg.norm(V[:, :2], axis=1) / np.maximum(np.diff(OT) / 1e9, 1e-3), 0.0]
    moving = spd > 0.15
    RL = np.einsum("ij,njk->nik", L, OR)
    PL = OP @ L.T
    RB = np.einsum("nij,kj->nik", RL, Rbl)
    PB = PL - np.einsum("nij,j->ni", RB, o)
    YAW = np.arctan2(RB[:, 1, 0], RB[:, 0, 0])
    seg = np.r_[0, np.cumsum(np.linalg.norm(np.diff(PB[:, :2], axis=0), axis=1))]
    # pose drift (estimated pose handed to the maps); identity when both rates are 0
    P0 = PB[0, :2].copy()
    dyaw = np.radians(a.yaw_drift_deg_per_10m) * seg / 10.0
    off = a.xy_drift_pct / 100.0 * seg

    def est(k):
        cz, sz = math.cos(dyaw[k]), math.sin(dyaw[k])
        Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1.0]])
        pb = PB[k].copy()
        pb[:2] = P0 + Rz[:2, :2] @ (PB[k, :2] - P0) + np.array([off[k], 0.0])
        pl = PL[k].copy()
        pl[:2] = P0 + Rz[:2, :2] @ (PL[k, :2] - P0) + np.array([off[k], 0.0])
        return Rz @ RB[k], pb, Rz @ RL[k], pl, YAW[k] + dyaw[k]

    # world-fixed objects on the driven path, yaw = path heading there
    objs, s = [], 3.0
    while s < seg[-1] - 1:
        k = int(np.searchsorted(seg, s))
        kind = ORDER[len(objs) % len(ORDER)]
        objs.append({"id": len(objs), "kind": kind, "xy": PB[k, :2].tolist(), "yaw": float(YAW[k]),
                     "path_s": round(float(s), 1)})
        s += a.spacing
    OBJXY = np.array([ob["xy"] for ob in objs])

    OVR = {"map_length": 10.0}
    mA, prm = emc.make(OVR)
    mB, _ = emc.make(OVR)
    res = mA.resolution
    nC = mA.cell_n - 2
    cc = (nC - 1) / 2
    clk = Clock()
    views = {}
    for nm in ("A", "B"):
        v = obs.ObstacleView(monotonic=clk)
        v.band_policy = "legacy"
        v.latency_s = 0.0
        v.on_connect()
        views[nm] = v
    meth = ("prod_frame", "prod_view", "emc_geom05", "emc_geom10", "emc_trav", "emc_trav_obs", "E05_geom10", "E05_trav")
    recs = []
    corr = {"emc": [], "prod_view_unknown": []}
    smear = {"emc_geom10_cells_1p5m": [], "emc_trav_cells_1p5m": []}
    times = {"emc_update_ms": [], "prod_classify_ms": [], "prod_view_lookup_ms": []}
    review, rv_every = [], None
    n_used = n_skip = n_eval = 0
    t_start = None
    with AnyReader([a.bag], default_typestore=ts) as rd:
        lc = [c for c in rd.connections if c.topic == "/front_lidar"]
        n_scans = sum(c.msgcount for c in lc)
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
            Rwe, pwe, RLe, PLe, yawe = est(k)
            yb = YAW[k]
            d = OBJXY - pwb[:2]
            cb = np.c_[math.cos(yb) * d[:, 0] + math.sin(yb) * d[:, 1], -math.sin(yb) * d[:, 0] + math.cos(yb) * d[:, 1]]
            rng = np.hypot(cb[:, 0], cb[:, 1])
            near_ids = np.nonzero(rng < 6.5)[0]
            qb = pb
            for j in near_ids:
                ob = objs[j]
                qb = insert_obj(qb, o, plane, KINDS[ob["kind"]], float(cb[j, 0]), float(cb[j, 1]), ob["yaw"] - yb)
            keep = ~sb.body_mask(pb)
            pl_in = pl[keep]
            ql = ((qb - o) @ Rbl)[keep]
            t0 = time.perf_counter()
            for mm, pts in ((mA, pl_in), (mB, ql)):
                mm.move_to(pwe.copy(), Rwe)
                mm.input_pointcloud(cp.asarray(pts), ["x", "y", "z"], cp.asarray(RLe), cp.asarray(PLe.copy()), 0, 0)
                if n_used % 2 == 0:
                    mm.update_variance()
                mm.update_time()
            cp.cuda.Stream.null.synchronize()
            times["emc_update_ms"].append((time.perf_counter() - t0) * 1e3 / 2)
            # production: per-frame grids -> ObstacleView (estimated pose)
            ts_s = t / 1e9
            clk.t = ts_s
            grids = {}
            for nm, P in (("A", pb), ("B", qb)):
                t0 = time.perf_counter()
                occ, known, sus = classify_full(P, plane[1], CFG, plane[0])
                if nm == "A":
                    times["prod_classify_ms"].append((time.perf_counter() - t0) * 1e3)
                grids[nm] = (np.frombuffer(occ, np.uint8) | np.frombuffer(sus, np.uint8), np.frombuffer(known, np.uint8))
                v = views[nm]
                v.note_odom(float(pwe[0]), float(pwe[1]), float(yawe))
                v.on_grid(Grid(seq=n_used + 1, stamp_ns=0, res=CFG.res, size=CFG.size,
                               occ=pack_bits(occ, CFG.size), known=pack_bits(known, CFG.size),
                               suspect=pack_bits(sus, CFG.size), rear=False, rear_cal=False, check="ok"))
            n_used += 1
            if n_used % a.eval_stride or not moving[k]:
                continue
            n_eval += 1
            pose_now = (float(pwe[0]), float(pwe[1]), float(yawe))
            # emc layers via the upstream getters (they flip both axes; raw elevation_map arrays are NOT flipped):
            # elevation = NaN where not is_valid; is_upper_bound = NaN where neither valid nor upper bound
            lay = {}
            for nm, mm in (("A", mA), ("B", mB)):
                el = emc.layer(mm, "elevation")
                lay[nm] = {"valid": np.isfinite(el), "ub": np.nan_to_num(emc.layer(mm, "is_upper_bound"), nan=0.0) > 0.5,
                           "elev": el, "trav": emc.layer(mm, "traversability")}
            ctr = cp.asnumpy(mB.center)
            I, J = np.meshgrid(np.arange(nC), np.arange(nC), indexing="ij")
            X = ctr[0] + (cc - I) * res
            Y = ctr[1] + (cc - J) * res
            # forward corridor states on map A (estimated pose)
            ce, se = math.cos(yawe), math.sin(yawe)
            lx = ce * (X - pwe[0]) + se * (Y - pwe[1])
            ly = -se * (X - pwe[0]) + ce * (Y - pwe[1])
            cor = (lx >= FRONT + 0.5) & (lx <= FRONT + 3.0) & (np.abs(ly) <= 0.35)
            if cor.sum():
                vA, uA = lay["A"]["valid"][cor], lay["A"]["ub"][cor]
                corr["emc"].append([float(vA.mean()), float((uA & ~vA).mean()), float((~vA & ~uA).mean())])
            cx_ = np.arange(FRONT + 0.5, FRONT + 3.0, 0.1)
            cy_ = np.arange(-0.35, 0.351, 0.1)
            CP = [(float(x), float(y)) for x in cx_ for y in cy_]
            t0 = time.perf_counter()
            _, unkA = views["A"].lookup(CP, pose_now)
            times["prod_view_lookup_ms"].append((time.perf_counter() - t0) * 1e3)
            corr["prod_view_unknown"].append(len(unkA) / len(CP))
            spd_k = float(spd[k])
            sbin = next((f"{lo}-{hi}" for lo, hi in SPEED_BINS if lo <= spd_k < hi), None)
            for j in near_ids:
                x_b, y_b = cb[j]
                if x_b <= 0 or abs(math.degrees(math.atan2(y_b, x_b))) > 30:
                    continue
                b = next((f"{lo}-{hi}" for lo, hi in BINS if lo <= x_b - FRONT < hi), None)
                if b is None:
                    continue
                ob = objs[j]
                sx, sy, H = KINDS[ob["kind"]]
                th_b = ob["yaw"] - yb
                # E01 per frame (true base frame: a single scan has no pose)
                fp = foot_pts(float(x_b), float(y_b), th_b, sx, sy)
                ix = np.unique(grid_idx(fp))
                oA, kA = grids["A"]
                oB, kB = grids["B"]
                st = {"prod_frame": category(bool((oB[ix] & ~oA[ix]).any()), False, not bool(kB[ix].any()))}
                # where the robot believes the object is now (estimated pose x true relative position)
                wx = pwe[0] + ce * x_b - se * y_b
                wy = pwe[1] + se * x_b + ce * y_b
                th_w = yawe + th_b
                # E02 production view, footprint points in the current body frame
                P = [tuple(map(float, q)) for q in fp]
                hB, uB = views["B"].lookup(P, pose_now)
                hA, _ = views["A"].lookup(P, pose_now)
                newhit = bool(set(hB) - set(hA))
                st["prod_view"] = category(newhit, False, len(uB) == len(P))
                # emc on the object's footprint (+0.05 m pad), map cells
                cw, sw = math.cos(th_w), math.sin(th_w)
                ox = cw * (X - wx) + sw * (Y - wy)
                oy = -sw * (X - wx) + cw * (Y - wy)
                area = (np.abs(ox) <= sx / 2 + 0.05) & (np.abs(oy) <= sy / 2 + 0.05)
                if not area.any():
                    continue
                gzb = sb.ground_z(plane, float(x_b), float(y_b))
                zg_w = float((Rwe @ np.array([x_b, y_b, gzb]) + pwe)[2])
                LA, LB = lay["A"], lay["B"]
                vB, ubB = LB["valid"][area], LB["ub"][area]
                unc = bool((ubB & ~vB).any())
                unk = not bool((vB | ubB).any())
                for h in GEOM_H:
                    sgn = 1.0 if H > 0 else -1.0
                    fB = vB & (sgn * (LB["elev"][area] - zg_w) >= h)
                    fA = LA["valid"][area] & (sgn * (LA["elev"][area] - zg_w) >= h)
                    st[f"emc_geom{int(h * 100):02d}"] = category(bool((fB & ~fA).any()), unc, unk)
                tB = np.nan_to_num(LB["trav"][area], nan=1.0) < prm.safe_thresh
                tA = np.nan_to_num(LA["trav"][area], nan=1.0) < prm.safe_thresh
                st["emc_trav"] = category(bool((tB & ~tA).any()), unc, unk)
                # the same, counting only flagged cells whose height was OBSERVED (not ray-inferred upper bounds)
                st["emc_trav_obs"] = category(bool((tB & ~tA & vB).any()), unc, unk)
                for comb, e in (("E05_geom10", "emc_geom10"), ("E05_trav", "emc_trav")):
                    if "detected" in (st["prod_view"], st[e]):
                        st[comb] = "detected"
                    elif "uncertain" in (st["prod_view"], st[e]):
                        st[comb] = "uncertain"
                    elif st["prod_view"] == "unknown" and st[e] == "unknown":
                        st[comb] = "unknown"
                    else:
                        st[comb] = "clear"
                near15 = np.hypot(X - wx, Y - wy) <= 1.5
                gB = LB["valid"] & near15 & (np.abs(LB["elev"] - zg_w) >= 0.10)
                gA = LA["valid"] & near15 & (np.abs(LA["elev"] - zg_w) >= 0.10)
                smear["emc_geom10_cells_1p5m"].append(int((gB & ~gA).sum()))
                tBn = (np.nan_to_num(LB["trav"], nan=1.0) < prm.safe_thresh) & near15
                tAn = (np.nan_to_num(LA["trav"], nan=1.0) < prm.safe_thresh) & near15
                smear["emc_trav_cells_1p5m"].append(int((tBn & ~tAn).sum()))
                recs.append({"obj": int(ob["id"]), "kind": ob["kind"], "bin": b, "speed": round(spd_k, 2),
                             "sbin": sbin, **st})
            if a.review:
                if rv_every is None:
                    rv_every = max(1, int(np.sum(moving) / max(1, a.eval_stride) / a.review))
                if n_eval % rv_every == 0 and len(review) < a.review:
                    win = np.hypot(X - pwe[0], Y - pwe[1]) <= 3.5
                    gx = np.arange(-3.0, 3.0, 0.1)
                    GP = [(float(x), float(y)) for x in gx for y in gx]
                    hv, uv = views["A"].lookup(GP, pose_now)
                    lab = np.zeros(len(GP), np.int8)
                    lab[hv] = 1
                    lab[uv] = -1
                    sel = np.hypot(pb[:, 0], pb[:, 1]) <= 4.0
                    review.append({"t": ts_s, "pose": pose_now, "emc_valid": LA["valid"] & win, "emc_ub": LA["ub"] & win,
                                   "emc_elev": np.where(win, LA["elev"], np.nan),
                                   "emc_trav": np.where(win, LA["trav"], np.nan),
                                   "emc_xy0": [float(X[0, 0]), float(Y[0, 0]), res], "prod_view": lab.reshape(len(gx), len(gx)),
                                   "pts_base": pb[sel].astype(np.float32), "plane": [*map(float, plane[0]), float(plane[1])]})

    def tab(key):
        out = {}
        for kind in ORDER:
            out[kind] = {}
            for lo, hi in BINS:
                b = f"{lo}-{hi}"
                rr = [r for r in recs if r["kind"] == kind and r["bin"] == b]
                out[kind][b] = {"n": len(rr), **{s_: sum(r[key] == s_ for r in rr) for s_ in STATES}}
        return out

    def speed_tab(key):
        out = {}
        for lo, hi in SPEED_BINS:
            sb_ = f"{lo}-{hi}"
            rr = [r for r in recs if r["sbin"] == sb_ and r["bin"] in ("1.0-2.0", "2.0-3.0")]
            out[sb_] = {"n": len(rr), **{s_: sum(r[key] == s_ for r in rr) for s_ in STATES}}
        return out

    pct = lambda v, q: round(float(np.percentile(v, q)), 3) if len(v) else None  # noqa: E731
    E = np.array(corr["emc"]) if corr["emc"] else np.zeros((0, 3))
    out = {"exp": "E-B06-ELEV-02", "bag": str(a.bag), "frames_file": str(a.frames), "scans": n_scans,
           "scans_used": n_used, "scans_skipped": n_skip, "eval_frames_moving": n_eval,
           "path_len_m": round(float(seg[-1]), 1), "objects": objs,
           "pose_drift": {"yaw_deg_per_10m": a.yaw_drift_deg_per_10m, "xy_pct": a.xy_drift_pct},
           "emc_upstream": {"src": str(emc.EMC), "commit": "20a8a26b", "resolution": res, "map_length": prm.map_length,
                            "safe_thresh": prm.safe_thresh, "overrides": OVR},
           "prod_view": {"band_policy": "legacy", "latency_s": 0.0, "memory_s": obs.MEMORY_S},
           "states": {m_: tab(m_) for m_ in meth},
           "states_by_speed_1to3m": {m_: speed_tab(m_) for m_ in meth},
           "forward_corridor_map_A": {
               "note": "share of the corridor (|y|<=0.35, 0.5-3.0 m ahead of the front); no truth",
               "emc_observed_median": pct(E[:, 0], 50) if len(E) else None,
               "emc_upper_bound_only_median": pct(E[:, 1], 50) if len(E) else None,
               "emc_unknown_median_p95": [pct(E[:, 2], 50), pct(E[:, 2], 95)] if len(E) else None,
               "prod_view_unknown_median_p95": [pct(corr["prod_view_unknown"], 50),
                                                pct(corr["prod_view_unknown"], 95)]},
           "smear_new_cells_within_1p5m": {k_: {"median": pct(v_, 50), "p95": pct(v_, 95)} for k_, v_ in smear.items()},
           "time_ms": {k_: {"median": pct(v_, 50), "p95": pct(v_, 95)} for k_, v_ in times.items()},
           "gpu": "RTX 4060 8GB (desktop); Orin not measured", "records": recs}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    if review:
        np.savez_compressed(a.out.parent / "review_A.npz", **{f"{k_}_{i_}": np.asarray(v_)
                                                             for i_, r_ in enumerate(review) for k_, v_ in r_.items()})
    print(json.dumps({k_: out[k_] for k_ in ("scans_used", "scans_skipped", "eval_frames_moving", "path_len_m",
                                             "forward_corridor_map_A", "time_ms")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
