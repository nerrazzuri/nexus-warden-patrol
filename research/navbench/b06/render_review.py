#!/usr/bin/env python3
"""E-B06-ELEV-02 human adjudication sheets (map A = UNMODIFIED real scans; nothing here is truth).
For each review frame, four panels in the robot's frame (x forward = up in the image, +-3 m, 2 cm pixels):
  1 scan points (height above the scan's own ground plane: blue < -0.05 < gray < 0.05 < green < 0.15 < red)
  2 elevation map STATES: gray observed, yellow upper-bound only (height uncertain), black unknown,
    red observed and |height - local ground| >= 0.10 m (local ground = median observed height within 1 m of the robot)
  3 upstream traversability < 0.7 (ANYmal CNN): red; NaN (unknown): black; else gray
  4 production ObstacleView lookup (what the guard sees): red blocked, black unknown, gray free
Body outline drawn in white. A reviewer marks, per frame, whether the red cells in panels 2-4 are real obstacles
(labels.csv template written next to the images). Usage: render_review.py RUN_DIR
"""
import csv, math, sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

R, PX = 3.0, 0.02
N = int(2 * R / PX)


def grid():
    a = (np.arange(N) + 0.5) * PX - R
    U, V = np.meshgrid(a[::-1], a[::-1], indexing="ij")          # row 0 = +x (ahead), col 0 = +y (left)
    return U, V


def panel(rgb):
    return Image.fromarray(rgb.astype(np.uint8))


def body(dr, x0):
    hl, hw = 0.465, 0.24
    pts = [(hw, hl), (-hw, hl), (-hw, -hl), (hw, -hl), (hw, hl)]
    dr.line([(x0 + (R - y) / PX, (R - x) / PX) for y, x in pts], fill=(255, 255, 255), width=1)


def main(run):
    run = Path(run)
    z = np.load(run / "review_A.npz")
    n = len([k for k in z.files if k.startswith("t_")])
    out = run / "review"
    out.mkdir(exist_ok=True)
    U, V = grid()
    rows = []
    for i in range(n):
        x, y, yaw = z[f"pose_{i}"]
        c, s = math.cos(yaw), math.sin(yaw)
        WX, WY = x + c * U - s * V, y + s * U + c * V
        X00, Y00, res = z[f"emc_xy0_{i}"]
        I = np.round((X00 - WX) / res).astype(int)
        J = np.round((Y00 - WY) / res).astype(int)
        val, ub, el, tr = z[f"emc_valid_{i}"], z[f"emc_ub_{i}"], z[f"emc_elev_{i}"], z[f"emc_trav_{i}"]
        ok = (I >= 0) & (I < val.shape[0]) & (J >= 0) & (J < val.shape[1])
        Ii, Jj = np.clip(I, 0, val.shape[0] - 1), np.clip(J, 0, val.shape[1] - 1)
        v_, u_, e_, t_ = val[Ii, Jj] & ok, ub[Ii, Jj] & ok, el[Ii, Jj], tr[Ii, Jj]
        near = v_ & (np.hypot(U, V) <= 1.0)
        g0 = float(np.nanmedian(e_[near])) if near.any() else np.nan
        # panel 1: points
        P = z[f"pts_base_{i}"]
        pl = z[f"plane_{i}"]
        nrm, h = pl[:3], pl[3]
        hgt = (P @ nrm + h) if nrm[2] > 0 else -(P @ nrm + h)
        p1 = np.zeros((N, N, 3))
        r_ = ((R - P[:, 0]) / PX).astype(int)
        c_ = ((R - P[:, 1]) / PX).astype(int)
        m = (r_ >= 0) & (r_ < N) & (c_ >= 0) & (c_ < N)
        col = np.where(hgt[:, None] < -0.05, [60, 60, 255], np.where(hgt[:, None] < 0.05, [120, 120, 120],
                       np.where(hgt[:, None] < 0.15, [60, 200, 60], [255, 50, 50])))
        p1[r_[m], c_[m]] = col[m]
        # panel 2: states
        p2 = np.zeros((N, N, 3))
        p2[v_] = [120, 120, 120]
        p2[u_ & ~v_] = [230, 200, 40]
        geo = v_ & (np.abs(e_ - g0) >= 0.10) if np.isfinite(g0) else np.zeros_like(v_)
        p2[geo] = [255, 50, 50]
        # panel 3: traversability
        p3 = np.zeros((N, N, 3))
        fin = np.isfinite(t_) & ok
        p3[fin] = [120, 120, 120]
        unsafe = fin & (t_ < 0.7)
        p3[unsafe] = [255, 50, 50]
        # panel 4: production lookup (60 x 60 at 0.1 m: gx = arange(-3, 3, 0.1) for x and y)
        lab = z[f"prod_view_{i}"]
        a10 = np.floor((U + 3.0) / 0.1).astype(int).clip(0, 59)
        b10 = np.floor((V + 3.0) / 0.1).astype(int).clip(0, 59)
        L = lab[a10, b10]
        p4 = np.full((N, N, 3), 120.0)
        p4[L == -1] = [0, 0, 0]
        p4[L == 1] = [255, 50, 50]
        img = Image.new("RGB", (4 * N + 30, N + 20), (30, 30, 30))
        dr = ImageDraw.Draw(img)
        for k, p in enumerate((p1, p2, p3, p4)):
            img.paste(panel(p), (k * (N + 10), 20))
            body(dr, k * (N + 10))
        for k, tt in enumerate(("scan height", "emc states (red geom>=0.10)", "emc trav<0.7", "prod ObstacleView")):
            dr.text((k * (N + 10) + 4, 4), tt, fill=(255, 255, 255))
        f = out / f"frame{i:02d}.png"
        img.save(f)
        rows.append({"frame": i, "t": round(float(z[f"t_{i}"]), 2), "png": f.name,
                     "emc_geom_red_cells": int(geo.sum()), "emc_trav_red_cells": int(unsafe.sum()),
                     "prod_red_cells": int((L == 1).sum()), "prod_unknown_cells": int((L == -1).sum()),
                     "emc_geom_red_is_real(Y/N/partly/?)": "", "emc_trav_red_is_real": "", "prod_red_is_real": "",
                     "notes": ""})
    with open(out / "labels.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(out, len(rows))


if __name__ == "__main__":
    main(sys.argv[1])
