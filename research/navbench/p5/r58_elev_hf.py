#!/usr/bin/env python3
"""R58 (phase 5): high-value terrain counterexamples on top of E-B06-ELEV-02 (research/navbench/b06/elev_bench2.py,
unchanged; this wrapper only swaps in-memory the object table and the insertion function):
  ramp05 / ramp10 / ramp15   ramp 2.0 m long (along the path) x 1.6 m wide rising from the ground at 5 / 10 / 15 deg
                            and ENDING IN A DROP back to the ground (worst case: a raised slab entered by a slope)
  pit45_d30_w100            pit 1.0 x 1.0 m at the rim, 0.30 m deep, 45 deg walls (flat bottom 0.4 m)
  pit45_d50_w150            pit 1.5 x 1.5 m at the rim, 0.50 m deep, 45 deg walls (flat bottom 0.5 m)
plus the round-2 low10 / curb12 / hole_d50_w30 as anchors. Insertion is ray-consistent by marching each ray that
crosses the footprint against the height field (0.01 m steps, first crossing), so occlusion behind a rise and the
invisible bottom of a pit come out as in round 2. Same causality / A-B pairing / states as round 2.
No capability profile for D1 Max: 'detected' on a ramp is reported, not judged as false or true.
Usage: r58_elev_hf.py <elev_bench2 args>
"""
import math, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "b06"))
import elev_bench2 as EB  # noqa: E402
import seg_bench as sb  # noqa: E402

HF = {  # sx (along path), sy, H (max height, < 0 depth) and the height function h(xo, yo) in the object frame
    "ramp05": (2.0, 1.6, 2.0 * math.tan(math.radians(5))),
    "ramp10": (2.0, 1.6, 2.0 * math.tan(math.radians(10))),
    "ramp15": (2.0, 1.6, 2.0 * math.tan(math.radians(15))),
    "pit45_d30_w100": (1.0, 1.0, -0.30),
    "pit45_d50_w150": (1.5, 1.5, -0.50)}


def hfun(kind, xo, yo):
    sx, sy, H = HF[kind]
    inside = (np.abs(xo) <= sx / 2) & (np.abs(yo) <= sy / 2)
    if kind.startswith("ramp"):
        return np.where(inside, (xo + sx / 2) / sx * H, 0.0)
    edge = np.minimum(sx / 2 - np.abs(xo), sy / 2 - np.abs(yo))      # distance to the rim, inside
    return np.where(inside, -np.minimum(-H, np.maximum(edge, 0.0)), 0.0)   # 45 deg: depth = distance to rim


_orig = EB.insert_obj


def insert_any(p, o, plane, dims, cx, cy, th):
    kind = next((k for k, v in HF.items() if v == tuple(dims)), None)
    if kind is None:
        return _orig(p, o, plane, dims, cx, cy, th)
    sx, sy, H = dims
    c, s = math.cos(th), math.sin(th)
    zg = sb.ground_z(plane, cx, cy)
    oo = np.asarray(o, float)
    dx, dy = p[:, 0] - cx, p[:, 1] - cy
    xo, yo = c * dx + s * dy, -s * dx + c * dy
    gz = sb.ground_z(plane, p[:, 0], p[:, 1])
    # ray (3D) in the object frame; horizontal slab test against the footprint -> [t_in, t_out] per ray
    d3 = p - oo
    r = np.linalg.norm(d3, axis=1)
    u = d3 / np.maximum(r, 1e-9)[:, None]
    ox_, oy_ = c * (oo[0] - cx) + s * (oo[1] - cy), -s * (oo[0] - cx) + c * (oo[1] - cy)
    ux, uy = c * u[:, 0] + s * u[:, 1], -s * u[:, 0] + c * u[:, 1]
    with np.errstate(divide="ignore", invalid="ignore"):
        tx1, tx2 = (-sx / 2 - ox_) / ux, (sx / 2 - ox_) / ux
        ty1, ty2 = (-sy / 2 - oy_) / uy, (sy / 2 - oy_) / uy
    tin = np.maximum(np.nan_to_num(np.minimum(tx1, tx2), nan=-np.inf), np.nan_to_num(np.minimum(ty1, ty2), nan=-np.inf))
    tout = np.minimum(np.nan_to_num(np.maximum(tx1, tx2), nan=np.inf), np.nan_to_num(np.maximum(ty1, ty2), nan=np.inf))
    tin = np.maximum(tin, 0.3)
    if H > 0:   # a rise can only intercept a ray before its return
        cand = (tout > tin) & (tin < r)
        tout = np.minimum(tout, r)
    else:       # a pit only changes ground returns that land inside the footprint (the ray continues below ground)
        cand = (tout > tin) & (np.abs(xo) <= sx / 2) & (np.abs(yo) <= sy / 2) & (np.abs(p[:, 2] - gz) < 0.15)
    idx = np.nonzero(cand)[0]
    q = p.copy()
    if not len(idx):
        return q
    NS = 200
    for k0 in range(0, len(idx), 8192):
        ii = idx[k0:k0 + 8192]
        T = tin[ii, None] + (tout[ii] - tin[ii])[:, None] * np.linspace(0.0, 1.0, NS)[None, :]
        X = oo + u[ii, None, :] * T[..., None]
        ddx, ddy = X[..., 0] - cx, X[..., 1] - cy
        surf = zg + hfun(kind, c * ddx + s * ddy, -s * ddx + c * ddy)
        below = X[..., 2] <= surf
        hit = below.any(1)
        tt = T[np.arange(len(ii)), np.argmax(below, 1)]
        if H > 0:
            new = np.where(hit, np.minimum(tt, r[ii]), r[ii])          # a rise only shortens rays
        else:
            new = np.where(hit, np.maximum(tt, r[ii]), r[ii])          # never closer than the floor
        q[ii] = oo + u[ii] * new[:, None]
    return q


EB.insert_obj = insert_any
EB.KINDS = {"low10": EB.KINDS["low10"], "curb12": EB.KINDS["curb12"], "hole_d50_w30": EB.KINDS["hole_d50_w30"], **HF}
EB.ORDER = list(EB.KINDS)

if __name__ == "__main__":
    sys.argv[0] = str(HERE)
    EB.main()
