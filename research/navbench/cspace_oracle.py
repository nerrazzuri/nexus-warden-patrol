#!/usr/bin/env python3
"""Independent geometric feasibility oracle for B04/B05 (research only; shares NO code with production planners).

Given an occupancy map (ROS map_server pgm + yaml) and a rectangular footprint, it labels start->goal queries:

  SHOULD_PASS    a path exists under a STRICT (under-approximating) motion model:
                 16 lattice-exact headings, translation only along the body axis (fwd/back), in-place rotation with
                 the full swept area between headings checked. The real robot (can also arc) can do at least this.
  SHOULD_REJECT  no path exists even under a RELAXED (over-approximating) model: holonomic translation at 72 headings,
                 rotation between neighbours, footprint SHRUNK by the discretisation error bound. If even that is
                 disconnected, no real path exists for the given footprint.
  UNDETERMINED   between the two (narrow-passage grey zone) -> reported separately, never counted as pass/fail.

and checks a given path (list of x,y,yaw): densified swept collision + min clearance (body rectangle to nearest
obstacle cell). Unknown cells are treated as obstacles by default (spec §3: blind/unknown is not assumed safe).

The labels are about geometry only (static map, given footprint); they are not about perception, control or terrain.
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import ndimage, signal

LATTICE16 = [(1, 0), (2, 1), (1, 1), (1, 2), (0, 1), (-1, 2), (-1, 1), (-2, 1),
             (-1, 0), (-2, -1), (-1, -1), (-1, -2), (0, -1), (1, -2), (1, -1), (2, -1)]


@dataclass
class Grid:
    occ: np.ndarray          # bool [nx, ny]  (x index first)
    res: float
    origin: np.ndarray       # world xy of cell (0,0) corner
    coarsened: bool = False  # True if block-reduced with ANY (adds up to one cell of over-blocking)

    def to_cell(self, x, y):
        return int(math.floor((x - self.origin[0]) / self.res)), int(math.floor((y - self.origin[1]) / self.res))

    def to_world(self, i, j):
        return self.origin[0] + (i + 0.5) * self.res, self.origin[1] + (j + 0.5) * self.res


def coarsen(g: Grid, res: float) -> Grid:
    """Block-reduce with ANY (a coarse cell is blocked if any fine cell is). Over-blocks by < one coarse cell, which
    the relaxed model's shrink (includes +1 res) absorbs and which only makes the strict model more conservative."""
    f = int(round(res / g.res))
    if f <= 1:
        return g
    nx, ny = (g.occ.shape[0] + f - 1) // f, (g.occ.shape[1] + f - 1) // f
    pad = np.ones((nx * f, ny * f), bool)
    pad[:g.occ.shape[0], :g.occ.shape[1]] = g.occ
    return Grid(pad.reshape(nx, f, ny, f).any(axis=(1, 3)), g.res * f, g.origin.copy(), True)


def load_map(yaml_path: Path, unknown_is_obstacle: bool = True) -> Grid:
    import yaml
    from PIL import Image
    meta = yaml.safe_load(yaml_path.read_text())
    img = np.array(Image.open(yaml_path.parent / meta["image"]))
    if img.ndim == 3:
        img = img[..., 0]
    neg = int(meta.get("negate", 0))
    p = (255 - img if not neg else img) / 255.0            # occupancy probability per map_server convention
    occ = p > float(meta.get("occupied_thresh", 0.65))
    free = p < float(meta.get("free_thresh", 0.196))
    blocked = occ | (~free if unknown_is_obstacle else np.zeros_like(occ))
    # image row 0 = top (max y); convert to [x, y]
    blocked = np.flipud(blocked).T.copy()
    return Grid(blocked, float(meta["resolution"]), np.array(meta["origin"][:2], float))


def rect_kernel(half_len: float, half_wid: float, yaw: float, res: float, conservative: bool = True) -> np.ndarray:
    """Cells whose centre lies inside the rotated rectangle (centred kernel, odd size). conservative=True pads by
    half a cell diagonal so cell-centre sampling never under-covers the true rectangle (strict model);
    False = plain centre sampling (relaxed model, which is shrunk separately)."""
    pad = res * math.sqrt(2) / 2 if conservative else 0.0
    hl, hw = half_len + pad, half_wid + pad
    r = math.hypot(hl, hw)
    n = int(math.ceil(r / res))
    ii, jj = np.mgrid[-n:n + 1, -n:n + 1]
    x, y = ii * res, jj * res
    c, s = math.cos(yaw), math.sin(yaw)
    u = c * x + s * y
    v = -s * x + c * y
    return (np.abs(u) <= hl) & (np.abs(v) <= hw)


def collide_map(occ: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """True where a footprint centred at that cell overlaps an obstacle cell."""
    out = signal.fftconvolve(occ.astype(np.float32), kernel.astype(np.float32)[::-1, ::-1], mode="same")
    return out > 0.5


class Oracle:
    def __init__(self, grid: Grid, half_len: float, half_wid: float, strict_pad: float = 0.0):
        self.g = grid
        self.hl, self.hw = half_len, half_wid
        res = grid.res
        # ---------- strict model: 16 lattice headings
        self.h16 = [math.atan2(dy, dx) for dx, dy in LATTICE16]
        self.free16 = []
        for yaw in self.h16:
            k = rect_kernel(half_len + strict_pad, half_wid + strict_pad, yaw, res)
            self.free16.append(~collide_map(grid.occ, k))
        # rotation sweep between heading m and m+1 (union of rectangles every 1 deg)
        self.rot16 = []
        for m in range(16):
            a0 = self.h16[m]
            a1 = self.h16[(m + 1) % 16]
            d = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
            steps = max(2, int(abs(math.degrees(d)) / 1.0) + 1)
            ker = None
            for t in np.linspace(0, 1, steps):
                kk = rect_kernel(half_len + strict_pad, half_wid + strict_pad, a0 + t * d, res)
                if ker is None:
                    ker = kk
                else:  # kernels may differ in size: pad to the larger
                    n = max(ker.shape[0], kk.shape[0])
                    ker = _pad(ker, n) | _pad(kk, n)
            self.rot16.append(~collide_map(grid.occ, ker))
        # ---------- relaxed model: 72 headings, shrunk footprint
        # rotation sampling (2.5 deg) + position sampling (half cell diagonal) + coarsening over-block (one cell)
        shrink = (math.hypot(half_len, half_wid) * math.radians(2.5) + res * math.sqrt(2) / 2
                  + (res if grid.coarsened else 0.0))
        self.shrink = shrink
        self.h72 = [math.radians(5 * k) for k in range(72)]
        self.free72 = np.stack([~collide_map(grid.occ, rect_kernel(max(0.01, half_len - shrink),
                                                                    max(0.01, half_wid - shrink), a, res,
                                                                    conservative=False))
                                for a in self.h72])
        self._relaxed_labels = None

    # ------------------------------------------------------------ relaxed connectivity (for SHOULD_REJECT)
    def relaxed_labels(self):
        if self._relaxed_labels is None:
            st = np.zeros((3, 3, 3), bool)
            st[1, 1, :] = st[1, :, 1] = st[:, 1, 1] = True
            st[1] = ndimage.generate_binary_structure(2, 2)        # 8-connected translation within a heading
            lab, n = ndimage.label(self.free72, structure=st)
            # wrap heading 71 <-> 0
            a, b = lab[0], lab[-1]
            pairs = np.unique(np.stack([a[(a > 0) & (b > 0)], b[(a > 0) & (b > 0)]], 1), axis=0)
            parent = np.arange(n + 1)

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            for p, q in pairs:
                rp, rq = find(p), find(q)
                if rp != rq:
                    parent[rq] = rp
            roots = np.array([find(i) for i in range(n + 1)])
            self._relaxed_labels = roots[lab]
        return self._relaxed_labels

    def relaxed_component(self, x, y):
        i, j = self.g.to_cell(x, y)
        lab = self.relaxed_labels()
        if not (0 <= i < lab.shape[1] and 0 <= j < lab.shape[2]):
            return set()
        return set(int(v) for v in np.unique(lab[:, i, j]) if v > 0)

    # ------------------------------------------------------------ strict reachability (for SHOULD_PASS)
    def strict_reach(self, x, y, yaw=None, max_iter=100000):
        """Wavefront over (heading, i, j). Start with given yaw (nearest lattice heading) or all free headings."""
        i, j = self.g.to_cell(x, y)
        R = np.zeros((16, *self.g.occ.shape), bool)
        hs = range(16) if yaw is None else [int(np.argmin([abs((h - yaw + math.pi) % (2 * math.pi) - math.pi)
                                                          for h in self.h16]))]
        for m in hs:
            if self.free16[m][i, j]:
                R[m, i, j] = True
        if not R.any():
            return R, 0
        it = 0
        while it < max_iter:
            it += 1
            new = R.copy()
            for m, (dx, dy) in enumerate(LATTICE16):
                f = self.free16[m]
                for sgn in (1, -1):                                    # forward / backward along body axis
                    sh = _shift(R[m], sgn * dx, sgn * dy)
                    new[m] |= sh & f
                # rotate m <-> m+1 if the sweep area is free
                m2 = (m + 1) % 16
                rot = self.rot16[m]
                new[m2] |= R[m] & rot
                new[m] |= R[m2] & rot
            if (new == R).all():
                break
            R = new
        return R, it


def _pad(k: np.ndarray, n: int) -> np.ndarray:
    p = (n - k.shape[0]) // 2
    return np.pad(k, p) if p > 0 else k


def _shift(a: np.ndarray, dx: int, dy: int) -> np.ndarray:
    out = np.zeros_like(a)
    xs = slice(max(dx, 0), a.shape[0] + min(dx, 0))
    xd = slice(max(-dx, 0), a.shape[0] + min(-dx, 0))
    ys = slice(max(dy, 0), a.shape[1] + min(dy, 0))
    yd = slice(max(-dy, 0), a.shape[1] + min(-dy, 0))
    out[xs, ys] = a[xd, yd]
    return out


# ---------------------------------------------------------------- path checking
def check_path(grid: Grid, poses, half_len: float, half_wid: float, step: float = 0.02, dyaw: float = math.radians(2)):
    """Densify the pose list (linear xy, shortest-angle yaw) and report swept collision and minimum clearance
    (distance from body rectangle boundary to nearest blocked cell centre; negative = overlap)."""
    edt = ndimage.distance_transform_edt(~grid.occ) * grid.res
    dens = []
    for (x0, y0, a0), (x1, y1, a1) in zip(poses, poses[1:]):
        d = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
        n = max(1, int(math.ceil(max(math.hypot(x1 - x0, y1 - y0) / step, abs(d) / dyaw))))
        for t in np.linspace(0, 1, n, endpoint=False):
            dens.append((x0 + t * (x1 - x0), y0 + t * (y1 - y0), a0 + t * d))
    dens.append(tuple(poses[-1]))
    # body sample points (perimeter + interior lattice) in body frame
    us = np.arange(-half_len, half_len + 1e-9, grid.res / 2)
    vs = np.arange(-half_wid, half_wid + 1e-9, grid.res / 2)
    U, V = np.meshgrid(us, vs, indexing="ij")
    pts = np.stack([U.ravel(), V.ravel()], 1)
    min_clear, worst, ncoll = math.inf, None, 0
    for x, y, a in dens:
        c, s = math.cos(a), math.sin(a)
        w = pts @ np.array([[c, s], [-s, c]]) + np.array([x, y])
        ij = np.floor((w - grid.origin) / grid.res).astype(int)
        ok = (ij[:, 0] >= 0) & (ij[:, 1] >= 0) & (ij[:, 0] < grid.occ.shape[0]) & (ij[:, 1] < grid.occ.shape[1])
        if not ok.all():
            ncoll += 1
            min_clear = min(min_clear, -1.0)
            continue
        inside = grid.occ[ij[:, 0], ij[:, 1]]
        if inside.any():
            ncoll += 1
            cl = -grid.res
        else:
            cl = float(edt[ij[:, 0], ij[:, 1]].min()) - grid.res / 2
        if cl < min_clear:
            min_clear, worst = cl, (round(x, 3), round(y, 3), round(math.degrees(a), 1))
    return {"poses_checked": len(dens), "collisions": ncoll, "min_clearance_m": round(min_clear, 3),
            "worst_pose": worst}


def classify(oracle: Oracle, start, goal, strict_cache=None):
    sx, sy, syaw = start
    gx, gy, gyaw = goal
    cs, cg = oracle.relaxed_component(sx, sy), oracle.relaxed_component(gx, gy)
    if not cs or not cg or not (cs & cg):
        return "SHOULD_REJECT", {"relaxed_shrink_m": round(oracle.shrink, 3)}
    key = (round(sx, 2), round(sy, 2), None if syaw is None else round(syaw, 2))
    if strict_cache is not None and key in strict_cache:
        R, it = strict_cache[key]
    else:
        R, it = oracle.strict_reach(sx, sy, syaw)
        if strict_cache is not None:
            strict_cache[key] = (R, it)
    i, j = oracle.g.to_cell(gx, gy)
    hit = bool(R[:, i, j].any()) if (0 <= i < R.shape[1] and 0 <= j < R.shape[2]) else False
    return ("SHOULD_PASS" if hit else "UNDETERMINED"), {"strict_iters": it}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", required=True, type=Path, help="map yaml (map_server format)")
    ap.add_argument("--half-len", type=float, default=0.515)
    ap.add_argument("--half-wid", type=float, default=0.29)
    ap.add_argument("--res", type=float, default=0.1, help="oracle grid resolution (coarsened with ANY)")
    ap.add_argument("--queries", type=Path, help="json list of {id,start:[x,y,yaw|null],goal:[x,y,yaw|null]}")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    g = coarsen(load_map(a.map), a.res)
    o = Oracle(g, a.half_len, a.half_wid)
    qs = json.loads(a.queries.read_text())
    cache: dict = {}
    res = []
    for q in qs:
        lab, info = classify(o, q["start"], q["goal"], cache)
        res.append({"id": q["id"], "label": lab, **info})
    a.out.write_text(json.dumps({"map": str(a.map), "half_len": a.half_len, "half_wid": a.half_wid,
                                 "results": res}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
