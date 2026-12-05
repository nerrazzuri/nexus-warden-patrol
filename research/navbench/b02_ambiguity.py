#!/usr/bin/env python3
"""E-B02-AMB: is the 12-03 B02 location geometrically ambiguous, and does more input (multi-frame, rear LiDAR,
3D multi-band) separate the two stable candidates A and B that MOLA / Super-LIO converge to?

Research only. Reads the bag directly (rosbags, no DDS, no ROS graph) so it cannot disturb other replays.
Independent of the production localizer: own candidate generator (multi-band BEV correlation, both LiDARs) and
own refinement (small_gicp GICP). NO GROUND TRUTH exists for this slice: outputs are discriminability / ambiguity
measures, never "which candidate is correct".

Outputs (out dir): result.json (all numbers), candidates.tsv, bev_*.png (optional sanity images).
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np

from rosbags.highlevel import AnyReader
from rosbags.typesys import Stores, get_typestore

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/localizer/src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/contract/src"))
from nexwar_localizer.frames import Frames, quat_to_mat  # noqa: E402  (pure python, production frame math reused)

FIELD_DT = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("intensity", "<f4"), ("ring", "<u2"),
                     ("timestamp", "<f8")])


def read_clouds(bag: Path, topic: str, i0: int, n: int) -> list[np.ndarray]:
    ts = get_typestore(Stores.ROS2_HUMBLE)
    out = []
    with AnyReader([bag], default_typestore=ts) as r:
        con = [c for c in r.connections if c.topic == topic]
        for k, (c, t, raw) in enumerate(r.messages(connections=con)):
            if k < i0:
                continue
            if len(out) >= n:
                break
            m = r.deserialize(raw, c.msgtype)
            assert m.point_step == 26, m.point_step
            a = np.frombuffer(bytes(m.data), dtype=FIELD_DT, count=m.width * m.height)
            p = np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float64)
            p = p[np.isfinite(p).all(1)]
            r2 = (p ** 2).sum(1)
            out.append(p[(r2 > 0.6 ** 2) & (r2 < 60 ** 2)])        # drop self-hits and far noise
    return out


def voxel(p: np.ndarray, v: float) -> np.ndarray:
    if len(p) == 0:
        return p
    k = np.floor(p / v).astype(np.int64)
    _, idx = np.unique(k, axis=0, return_index=True)
    return p[np.sort(idx)]


def T_of(R: np.ndarray, t: np.ndarray) -> np.ndarray:
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = R, t
    return T


def tf(T: np.ndarray, p: np.ndarray) -> np.ndarray:
    return p @ T[:3, :3].T + T[:3, 3]


# ------------------------------------------------------------------ BEV multi-band correlation (candidate generator)
BANDS = [(0.3, 0.9), (0.9, 1.6), (1.6, 3.0), (3.0, 8.0)]       # height above local ground (m)


def ground_height_grid(xy: np.ndarray, z: np.ndarray, res: float, origin: np.ndarray, shape) -> np.ndarray:
    """Per-cell low percentile of z as local ground, filled by nearby cells (coarse, robust enough for banding)."""
    ij = np.floor((xy - origin) / res).astype(int)
    ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < shape[0]) & (ij[:, 1] < shape[1])
    g = np.full(shape, np.inf)
    np.minimum.at(g, (ij[ok, 0], ij[ok, 1]), z[ok])
    # fill holes / remove spikes with a coarse min-filter then nearest fill
    from scipy import ndimage
    g2 = np.where(np.isfinite(g), g, 1e9)
    # 25th-percentile-like robustness is overkill here; a min over 0.2*9=1.8 m then ignore empty cells
    coarse = ndimage.minimum_filter(g2, size=9, mode="nearest")
    coarse[coarse > 1e8] = np.nan
    if np.isnan(coarse).any():
        idx = ndimage.distance_transform_edt(np.isnan(coarse), return_distances=False, return_indices=True)
        coarse = coarse[tuple(idx)]
    return coarse


def band_images(p_level: np.ndarray, res: float, origin: np.ndarray, shape, ground: np.ndarray | None,
                ground_z: float | None = None) -> np.ndarray:
    ij = np.floor((p_level[:, :2] - origin) / res).astype(int)
    ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < shape[0]) & (ij[:, 1] < shape[1])
    ij, z = ij[ok], p_level[ok, 2]
    h = z - (ground[ij[:, 0], ij[:, 1]] if ground is not None else ground_z)
    imgs = np.zeros((len(BANDS), *shape), np.float32)
    for b, (lo, hi) in enumerate(BANDS):
        s = (h >= lo) & (h < hi)
        imgs[b, ij[s, 0], ij[s, 1]] = 1.0
    return imgs


def rot2(yaw: float) -> np.ndarray:
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, -s], [s, c]])


def correlate(map_imgs: np.ndarray, scan_level: np.ndarray, scan_ground_z: float, res: float, yaws: np.ndarray,
              valid: np.ndarray, topk: int, nms_m: float, nms_deg: float):
    """For each yaw: rasterize the levelled scan (sensor at origin) and FFT-correlate with each band of the map.
    Score = matched scan cells / scan cells (fraction), summed over bands weighted by cell counts."""
    from scipy import ndimage, signal
    R = int(math.ceil(45 / res))
    shape = (2 * R + 1, 2 * R + 1)
    origin = np.array([-R * res - res / 2, -R * res - res / 2])
    mdil = np.stack([ndimage.binary_dilation(m > 0, iterations=1).astype(np.float32) for m in map_imgs])
    peaks = []
    for yaw in yaws:
        pts = scan_level.copy()
        pts[:, :2] = pts[:, :2] @ rot2(yaw).T
        s = band_images(pts, res, origin, shape, None, scan_ground_z)
        n = s.sum()
        if n == 0:
            continue
        acc = np.zeros(map_imgs.shape[1:], np.float32)
        for b in range(len(BANDS)):
            if s[b].sum() == 0:
                continue
            # correlation = convolution with flipped kernel; result index = sensor cell in map grid
            acc += signal.fftconvolve(mdil[b], s[b][::-1, ::-1], mode="same")
        acc = acc / n
        acc[~valid] = 0
        # local peaks
        flat = np.argsort(acc, axis=None)[::-1][: topk * 50]
        for f in flat:
            i, j = np.unravel_index(f, acc.shape)
            peaks.append((float(acc[i, j]), int(i), int(j), float(yaw)))
    peaks.sort(reverse=True)
    kept = []
    for sc, i, j, yaw in peaks:
        if all(math.hypot((i - k[1]) * res, (j - k[2]) * res) > nms_m or
               abs((yaw - k[3] + math.pi) % (2 * math.pi) - math.pi) > math.radians(nms_deg) for k in kept):
            kept.append((sc, i, j, yaw))
        if len(kept) >= topk:
            break
    return kept


# ------------------------------------------------------------------ refinement + scoring
def refine(scan_F: np.ndarray, map_W, map_tree, T0: np.ndarray, max_corr: float = 1.0):
    import small_gicp
    src = small_gicp.PointCloud(scan_F)
    small_gicp.estimate_covariances(src, num_neighbors=10)
    T = T0
    for mc in (max_corr * 2, max_corr, max_corr / 2):
        res = small_gicp.align(map_W, src, map_tree, init_T_target_source=T,
                               registration_type="GICP", max_correspondence_distance=mc, num_threads=4)
        T = res.T_target_source
    H = np.asarray(res.H)                       # 6x6 information (rot, trans)
    return T, res, H


def score(scan_F: np.ndarray, T: np.ndarray, kd, thr=(0.1, 0.2, 0.3, 0.5)) -> dict:
    d, _ = kd.query(tf(T, scan_F), k=1, distance_upper_bound=2.0)
    out = {f"inlier@{t}": float(np.mean(d < t)) for t in thr}
    fin = d[np.isfinite(d)]
    out["median_d"] = float(np.median(fin)) if len(fin) else None
    out["p90_d"] = float(np.percentile(fin, 90)) if len(fin) else None
    return out


def degeneracy(H: np.ndarray) -> dict:
    Ht = H[3:, 3:]
    w, v = np.linalg.eigh(Ht)
    Hr = H[:3, :3]
    wr = np.linalg.eigvalsh(Hr)
    return {"trans_eig": [float(x) for x in w], "trans_cond": float(w[-1] / max(w[0], 1e-9)),
            "weakest_trans_dir": [float(x) for x in v[:, 0]], "rot_eig": [float(x) for x in wr]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", required=True, type=Path)
    ap.add_argument("--map", required=True, type=Path, help="map dir with superlio_map.pcd, frames.json")
    ap.add_argument("--lidars", required=True, type=Path, help="lidars.json with T_front_rear")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--start", type=int, default=100, help="first front frame index")
    ap.add_argument("--frames", type=int, default=30)
    ap.add_argument("--res", type=float, default=0.2)
    ap.add_argument("--yaw-step", type=float, default=2.0)
    ap.add_argument("--topk", type=int, default=12)
    ap.add_argument("--named", default="A:-0.93,-5.79,5;B:-1.69,0.20,4.5;prior:-1.0,-0.91,8.02;glob:-1.8,-4.3,8.02",
                    help="name:x,y,yaw_deg;... map-plane body-centre poses to evaluate (A/B from MOLA init-grid, "
                         "prior = operator pose 15:11:49 yaw 0.14 rad, glob = site global search 15:05; yaw for glob unknown -> prior's)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    import open3d as o3d
    from scipy.spatial import cKDTree
    import small_gicp

    fr = Frames.load(a.map / "frames.json")
    L = np.array(fr.level_matrix())
    pcd = o3d.io.read_point_cloud(str(a.map / "superlio_map.pcd"))
    map_W = np.asarray(pcd.points, dtype=np.float64)
    map_L = map_W @ L.T
    kd = cKDTree(map_W)
    tgt = small_gicp.PointCloud(map_W)
    small_gicp.estimate_covariances(tgt, num_neighbors=10)
    tree = small_gicp.KdTree(tgt)

    T_fr = np.array(json.loads(a.lidars.read_text())["T_front_rear"])
    fronts = read_clouds(a.bag, "/front_lidar", a.start, a.frames)
    rears = read_clouds(a.bag, "/rear_lidar", a.start, a.frames)
    front = voxel(np.vstack(fronts), 0.1)
    rear = voxel(tf(T_fr, np.vstack(rears)), 0.1)

    # --- self-check of the 10-08 rear extrinsic on this slice: align rear->front, report correction
    sf = small_gicp.PointCloud(front)
    small_gicp.estimate_covariances(sf, num_neighbors=10)
    sr = small_gicp.PointCloud(rear)
    small_gicp.estimate_covariances(sr, num_neighbors=10)
    rr = small_gicp.align(sf, sr, small_gicp.KdTree(sf), registration_type="GICP", max_correspondence_distance=0.5,
                          num_threads=4)
    dT = rr.T_target_source
    extr = {"correction_m": float(np.linalg.norm(dT[:3, 3])),
            "correction_deg": float(math.degrees(math.acos(max(-1, min(1, (np.trace(dT[:3, :3]) - 1) / 2))))),
            "inliers": int(rr.num_inliers), "converged": bool(rr.converged)}

    # levelled scan frame for the generator: sensor basis (fwd, left, up) from frames.json
    B = np.array(fr._sensor_basis())            # columns: fwd,left,up in lidar frame
    to_level = B.T                               # lidar -> (fwd,left,up)
    scans = {"front1": voxel(fronts[0], 0.1), "front": front, "both": voxel(np.vstack([front, rear]), 0.1)}
    # sensor height above local ground in the scan: robust low percentile of up-coordinate within 6 m
    res_all = {"inputs": {"bag": str(a.bag), "map": str(a.map), "lidars": str(a.lidars), "start": a.start,
                          "frames": a.frames, "front_frames_read": len(fronts), "rear_frames_read": len(rears),
                          "map_points": int(len(map_W))},
               "rear_extrinsic_selfcheck": extr, "variants": {}}

    # map raster
    res = a.res
    lo = map_L[:, :2].min(0) - 5
    hi = map_L[:, :2].max(0) + 5
    shape = tuple(np.ceil((hi - lo) / res).astype(int))
    ground = ground_height_grid(map_L[:, :2], map_L[:, 2], res, lo, shape)
    map_imgs = band_images(map_L, res, lo, shape, ground)
    # valid sensor positions: cells within 1.5 m of mapped ground returns (robot must stand on mapped floor)
    from scipy import ndimage
    gmask = np.zeros(shape, bool)
    ij = np.floor((map_L[:, :2] - lo) / res).astype(int)
    hab = map_L[:, 2] - ground[ij[:, 0], ij[:, 1]]
    g = ij[np.abs(hab) < 0.15]
    gmask[g[:, 0], g[:, 1]] = True
    valid = ndimage.binary_dilation(gmask, iterations=int(1.0 / res))

    named = {}
    for item in a.named.split(";"):
        k, v = item.split(":")
        x, y, yd = (float(s) for s in v.split(","))
        named[k] = (x, y, math.radians(yd))

    yaws = np.radians(np.arange(0, 360, a.yaw_step))
    for vname, scan_F in scans.items():
        t0 = time.time()
        sl = scan_F @ to_level.T
        near = sl[np.hypot(sl[:, 0], sl[:, 1]) < 6]
        gz = float(np.percentile(near[:, 2], 5)) if len(near) else -0.5
        sl_lvl = sl.copy()
        peaks = correlate(map_imgs, sl_lvl, gz, res, yaws, valid, a.topk, nms_m=2.0, nms_deg=25)
        t_gen = time.time() - t0
        cands = []
        def eval_pose(name, x_s, y_s, yaw):
            """x_s,y_s = SENSOR position in map plane (generator output) -> convert to body-centre pose."""
            dx, dy = fr.sensor_in_base
            c, s = math.cos(yaw), math.sin(yaw)
            xb, yb = x_s - (c * dx - s * dy), y_s - (s * dx + c * dy)
            return eval_body(name, xb, yb, yaw)

        def eval_body(name, xb, yb, yaw):
            p, q = fr.to_mola(xb, yb, yaw)
            T0 = T_of(np.array(quat_to_mat(q)), np.array(p))
            # put scan ground at the map's local ground under the start pose (fixes the mean-height init issue)
            pl = L @ np.array(p)
            ci = np.clip(np.floor((pl[:2] - lo) / res).astype(int), 0, np.array(shape) - 1)
            z_ground_map = ground[ci[0], ci[1]]
            dz_needed = (z_ground_map - gz) - pl[2]
            T0[:3, 3] = T0[:3, 3] + L.T @ np.array([0, 0, dz_needed])
            T, rr2, H = refine(scan_F, tgt, tree, T0)
            Rw = T[:3, :3]
            qq = _mat_to_quat(Rw)
            x2, y2, yaw2 = fr.to_map2d(T[:3, 3], qq)
            sc = score(scan_F, T, kd)
            return {"name": name, "init": [round(xb, 3), round(yb, 3), round(math.degrees(yaw), 1)],
                    "final": [round(x2, 3), round(y2, 3), round(math.degrees(yaw2), 2)],
                    "moved_m": round(math.hypot(x2 - xb, y2 - yb), 3),
                    "turned_deg": round(abs((math.degrees(yaw2 - yaw) + 180) % 360 - 180), 2),
                    "gicp_error": float(rr2.error), "gicp_inliers": int(rr2.num_inliers), **sc,
                    "degeneracy": degeneracy(H)}

        for rank, (sc, i, j, yaw) in enumerate(peaks):
            xs, ys = lo[0] + (i + 0.5) * res, lo[1] + (j + 0.5) * res
            r = eval_pose(f"peak{rank}", xs, ys, yaw)
            r["bev_score"] = round(sc, 4)
            cands.append(r)
        for k, (x, y, yaw) in named.items():
            r = eval_body(k, x, y, yaw)
            cands.append(r)
        # cluster refined results (distinct solutions = >1 m apart or >10 deg)
        sols = []
        for c in sorted([c for c in cands], key=lambda c: -c["inlier@0.2"]):
            for s in sols:
                if math.hypot(c["final"][0] - s["final"][0], c["final"][1] - s["final"][1]) < 1.0 and \
                        abs((c["final"][2] - s["final"][2] + 180) % 360 - 180) < 10:
                    s["members"].append(c["name"])
                    break
            else:
                sols.append({"final": c["final"], "inlier@0.2": c["inlier@0.2"], "inlier@0.1": c["inlier@0.1"],
                             "median_d": c["median_d"], "members": [c["name"]]})
        best = sols[0]["inlier@0.2"] if sols else 0
        second = sols[1]["inlier@0.2"] if len(sols) > 1 else 0
        res_all["variants"][vname] = {
            "scan_points": int(len(scan_F)), "generator_s": round(t_gen, 1), "total_s": round(time.time() - t0, 1),
            "scan_ground_z_level": gz, "candidates": cands, "solutions": sols,
            "ambiguity_ratio_inlier0.2": round(second / best, 3) if best else None}
        print(vname, "solutions:", [(s["final"], round(s["inlier@0.2"], 3), s["members"][:4]) for s in sols[:6]],
              flush=True)

    res_all["wall_s"] = round(time.time() - t_start, 1)
    (a.out / "result.json").write_text(json.dumps(res_all, indent=1, ensure_ascii=False))
    with (a.out / "candidates.tsv").open("w") as f:
        f.write("variant\tname\tinit\tfinal\tmoved_m\tturned_deg\tinlier@0.1\tinlier@0.2\tinlier@0.5\tmedian_d\ttrans_cond\n")
        for v, d in res_all["variants"].items():
            for c in d["candidates"]:
                f.write(f"{v}\t{c['name']}\t{c['init']}\t{c['final']}\t{c['moved_m']}\t{c['turned_deg']}\t"
                        f"{c['inlier@0.1']:.3f}\t{c['inlier@0.2']:.3f}\t{c['inlier@0.5']:.3f}\t{c['median_d']:.3f}\t"
                        f"{c['degeneracy']['trans_cond']:.1f}\n")
    return 0


def _mat_to_quat(R: np.ndarray):
    from nexwar_localizer.frames import mat_to_quat
    return mat_to_quat(tuple(tuple(float(v) for v in row) for row in R))


if __name__ == "__main__":
    raise SystemExit(main())
