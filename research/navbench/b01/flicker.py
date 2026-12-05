#!/usr/bin/env python3
"""E-B01-BAND-04: why does the production `sealed` seal break while the robot stands still?
(review §3: "调查单格闪烁原因"). Research diagnostics only; the seal decision uses production code.

For every still-robot frame where production ObstacleView._seal_note re-seals because the scene
changed (back = 0), list the cells that triggered production _seal_changed (both directions) and
describe each: range and bearing from the robot, whether it sits on the known/unknown boundary of the
reference frame, whether the occupied cell is isolated (no occupied 8-neighbour), and how many of
the next 5 frames still show it occupied (persistence; a real new object persists, flicker does not).
"""
from __future__ import annotations

import argparse, json, math, sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
for _p in ("packages/contract/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / _p))
from nexwar_agent.obstacles import SEAL_R, ObstacleView, _dilate, _Frame  # noqa: E402


def cells(a, b):
    """Production _seal_changed geometry, returning the triggering cells of b (local row, col)."""
    n = b.size
    c = (np.arange(n) - n / 2 + 0.5) * b.res
    LX = np.broadcast_to(c[:, None], (n, n)).ravel()
    LY = np.broadcast_to(c[None, :], (n, n)).ravel()
    sel = np.nonzero((b.occ == 1) & (np.hypot(LX, LY) <= SEAL_R))[0]
    if not len(sel):
        return []
    lx, ly = LX[sel], LY[sel]
    cb, sb = math.cos(b.pose[2]), math.sin(b.pose[2])
    wx, wy = b.pose[0] + cb * lx - sb * ly, b.pose[1] + sb * lx + cb * ly
    ca, sa = math.cos(a.pose[2]), math.sin(a.pose[2])
    dx, dy = wx - a.pose[0], wy - a.pose[1]
    ax, ay = ca * dx + sa * dy, -sa * dx + ca * dy
    m = a.size
    r = np.floor(ax / a.res + m / 2).astype(int)
    k = np.floor(ay / a.res + m / 2).astype(int)
    inb = (r >= 0) & (r < m) & (k >= 0) & (k < m)
    idx = r * m + k
    near = _dilate(a.occ.reshape(m, m).astype(bool)).ravel()
    unk = (a.known.reshape(m, m) == 0)
    edge = _dilate(unk).ravel()                       # a known cell next to an unknown one
    out = []
    for j in np.nonzero(inb)[0]:
        if a.known[idx[j]] == 1 and not near[idx[j]]:
            out.append({"cell": int(sel[j]), "x": float(lx[j]), "y": float(ly[j]),
                        "ref_edge": bool(edge[idx[j]])})
    return out


def isolated(f, cell):
    n = f.size
    o = f.occ.reshape(n, n)
    r, k = divmod(cell, n)
    win = o[max(r - 1, 0):r + 2, max(k - 1, 0):k + 2]
    return int(win.sum()) - 1 == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    a = ap.parse_args()
    z = np.load(a.run / "grids.npz")
    n, res = int(z["size"]), float(z["res"])
    ok = np.nonzero((z["check"] == "ok") & np.isfinite(z["pose"]).all(1))[0]
    frames = [_Frame(at=float(z["t"][i]), pose=tuple(float(x) for x in z["pose"][i]),
                     occ=np.unpackbits(z["occ"][i])[:n * n].astype(np.uint8),
                     known=np.unpackbits(z["known"][i])[:n * n].astype(np.uint8), size=n, res=res)
              for i in ok]
    v = ObstacleView(monotonic=lambda: 0.0)
    v.band_policy = "sealed"
    rows = []
    prev = None
    for fi, f in enumerate(frames):
        ref0 = v._seal_ref
        v._seal_note(f)
        still = prev is not None and math.hypot(f.pose[0] - prev.pose[0], f.pose[1] - prev.pose[1]) < 0.02 \
            and abs(f.pose[2] - prev.pose[2]) < 0.02
        prev = f
        if not (still and ref0 is not None and v._seal_ref is f and v._seal_back == 0):
            continue
        for direction, (A, B) in (("appear", (ref0, f)), ("vanish", (f, ref0))):
            for c in cells(A, B):
                rng = math.hypot(c["x"], c["y"])
                brg = math.degrees(math.atan2(c["y"], c["x"]))
                if direction == "appear":
                    pers = sum(int(g.occ[c["cell"]]) for g in frames[fi + 1:fi + 6]
                               if math.hypot(g.pose[0] - f.pose[0], g.pose[1] - f.pose[1]) < 0.02)
                    iso = isolated(f, c["cell"])
                else:
                    pers, iso = None, isolated(ref0, c["cell"])
                rows.append({"frame": fi, "dir": direction, "range_m": round(rng, 2), "bearing_deg": round(brg),
                             "ref_edge": c["ref_edge"], "isolated": iso, "persist_next5": pers})
    out = {"run": a.run.name, "breaks": len({r["frame"] for r in rows}), "cells": len(rows)}
    if rows:
        R = np.array([r["range_m"] for r in rows])
        B = np.abs(np.array([r["bearing_deg"] for r in rows]))
        app = [r for r in rows if r["dir"] == "appear"]
        out.update({
            "frac_appear": round(len(app) / len(rows), 3),
            "range_q10_50_90": np.quantile(R, [0.1, 0.5, 0.9]).round(2).tolist(),
            "frac_range_gt_2m": round(float(np.mean(R > 2.0)), 3),
            "bearing_hist_deg": {f"{lo}-{lo + 30}": int(np.sum((B >= lo) & (B < lo + 30))) for lo in range(0, 180, 30)},
            "frac_ref_edge": round(float(np.mean([r["ref_edge"] for r in rows])), 3),
            "frac_isolated": round(float(np.mean([r["isolated"] for r in rows])), 3),
            "appear_persist_next5_hist": {str(k): sum(1 for r in app if r["persist_next5"] == k) for k in range(6)},
        })
    print(json.dumps(out, ensure_ascii=False))
    (a.run / "flicker.json").write_text(json.dumps({"summary": out, "rows": rows[:5000]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
