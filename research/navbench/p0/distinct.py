#!/usr/bin/env python3
"""REJECTED 12-06 (kept for the record; do not use its numbers): the synthetic proxy is biased toward 3D. Map-made
scans give a 3D inlier ~1.0 at the truth by construction (the scan points ARE map points), while the production 2D
fit of the same scan is only 0.17-0.29 (0.25 m map voxels vs the 0.1 m fit sigma) -> every position came out
"2D ambiguous, 3D distinct" (smoke, MALL3, 5/5). Distinctiveness is measured on REAL queries instead
(evaluate.py probes r2/r3, plot_probes.py).

Original intent: E-P0-GLOC deliverable 4: map distinctiveness (research PROXY: synthetic scans made from the map itself, so no
dynamic objects / map change -> optimistic; it measures what the MAP REPRESENTATION can tell apart).

Grid of free-floor positions (--step m), one random heading each (fixed seed):
  S       = map-visible points around (x, y) in the sensor frame (reloc_bench Map.visible: first hit per 1-deg
            bearing on the low bands + 0.3 m, radius 30 m, no ground)
  2D      production wall layer of S -> production globalloc search (all candidates); f_true = production fit at
            the true pose; r2 = best fit among candidates >= 3 m away / f_true
  3D      every far candidate (>= 3 m) refined by GICP (same as run_methods) -> 3D inlier; i_true = inlier refined
            from the true pose; r3 = best far inlier / i_true. Also the T2 multi-band top-12 far hypotheses
            (wider 3D rival search than the 2D candidates alone)
  class   A: r2 >= 0.9 & r3 < 0.9 (2D ambiguous, 3D distinct)  B: both >= 0.9  C: both < 0.9  D: r2 < 0.9 & r3 >= 0.9
Outputs grid.jsonl, summary.json and distinct.png (classes on the floor map).
"""
from __future__ import annotations

import argparse, json, math, time
from pathlib import Path

import numpy as np

import common as C
from prod2d import Prod2D, wall_points


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--step", type=float, default=3.0)
    ap.add_argument("--seed", type=int, default=11)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    m = C.Map(a.map)
    p2 = Prod2D(a.map)
    xs = np.arange(m.gx[0] + a.step / 2, m.gx[-1], a.step)
    ys = np.arange(m.gy[0] + a.step / 2, m.gy[-1], a.step)
    pos = [(float(x), float(y)) for x in xs for y in ys if m.floor_free(x, y)]
    a.out.mkdir(parents=True, exist_ok=True)
    fo = (a.out / "grid.jsonl").open("w")
    rows = []
    t_all = time.time()
    for n, (x, y) in enumerate(pos):
        V = m.visible(x, y)
        if V is None or len(V) < 200:
            continue
        th = float(rng.uniform(-180, 180))
        S = C.RB.to_sensor(V, x, y, m.ground(x, y) + C.HS, th)
        pts = wall_points(S)
        row = {"x": round(x, 2), "y": round(y, 2), "yaw": round(th, 1), "n": len(S), "wall_pts": len(pts)}
        if len(pts) < 20:
            row["cls"] = "?"
            row["why"] = "too few wall points"
        else:
            T0 = C.RB.pose_T(x, y, m.ground(x, y) + C.HS, th)
            f_true = p2.fit(pts, (x, y, math.radians(th)))
            try:
                cands = p2.m.search(pts)
            except Exception:  # noqa: BLE001
                cands = []
            far2 = [c for c in cands if math.hypot(c.x - x, c.y - y) >= 3.0]
            r2 = (max(c.fit for c in far2) / f_true) if (far2 and f_true > 0) else 0.0
            _, i_true = m.refine(S, T0)
            h2, _ = C.RB.correlate(m, S, np.arange(-180, 180, 5.0))
            far_T = [C.RB.pose_T(c.x, c.y, m.ground(c.x, c.y) + C.HS, math.degrees(c.yaw)) for c in far2[:6]]
            far_T += [C.RB.pose_T(hx, hy, m.ground(hx, hy) + C.HS, hyw) for (hx, hy, hyw, *_r) in h2
                      if math.hypot(hx - x, hy - y) >= 3.0][:6]
            far3 = []
            for Tc in far_T:
                Tr, inl = m.refine(S, Tc)
                if C.pose_err(Tr, T0)[0] >= 2.0:       # refined back onto the truth = not a rival
                    far3.append(inl)
            r3 = (max(far3) / i_true) if (far3 and i_true > 0) else 0.0
            row.update(f_true=round(f_true, 3), r2=round(r2, 3), i_true=round(i_true, 3), r3=round(r3, 3),
                       n_far2=len(far2), n_far3=len(far3),
                       cls={(True, False): "A", (True, True): "B", (False, False): "C", (False, True): "D"}[
                           (r2 >= 0.9, r3 >= 0.9)])
        rows.append(row)
        fo.write(json.dumps(row) + "\n")
        fo.flush()
        if n % 20 == 0:
            print(n, len(pos), row, flush=True)
    fo.close()
    from collections import Counter
    cnt = Counter(r["cls"] for r in rows)
    known = [r for r in rows if r["cls"] != "?"]
    amb2 = [r for r in known if r["r2"] >= 0.9]
    summ = {"map": str(a.map), "step_m": a.step, "positions": len(rows), "classes": dict(cnt),
            "ambiguous_2d": len(amb2), "of_which_3d_distinct": sum(r["cls"] == "A" for r in amb2),
            "share_2d_ambiguous": round(len(amb2) / max(len(known), 1), 3),
            "share_2d_amb_resolved_by_3d": round(sum(r["cls"] == "A" for r in amb2) / max(len(amb2), 1), 3),
            "f_true_p10_p50": [round(float(np.percentile([r["f_true"] for r in known], q)), 3) for q in (10, 50)] if known else None,
            "i_true_p10_p50": [round(float(np.percentile([r["i_true"] for r in known], q)), 3) for q in (10, 50)] if known else None,
            "wall_s": round(time.time() - t_all, 1),
            "note": "PROXY: synthetic scans from the map itself (no dynamics, no map change) -> optimistic for both 2D and 3D"}
    (a.out / "summary.json").write_text(json.dumps(summ, indent=1, ensure_ascii=False))
    print(json.dumps(summ, ensure_ascii=False))
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        free, fres, forg = m.free, m.fres, m.forg
        fig, ax = plt.subplots(figsize=(10, 10 * free.shape[0] / max(free.shape[1], 1)))
        ext = [forg[0], forg[0] + free.shape[1] * fres, forg[1], forg[1] + free.shape[0] * fres]
        ax.imshow(free, origin="lower", extent=ext, cmap="Greys", alpha=0.35)
        col = {"A": "#1b9e77", "B": "#d95f02", "C": "#bbbbbb", "D": "#7570b3", "?": "#000000"}
        lab = {"A": "A 2D ambiguous, 3D distinct", "B": "B ambiguous in 2D and 3D", "C": "C distinct in both",
               "D": "D 3D ambiguous only", "?": "? too few wall points"}
        for k in "CDBA?":
            P = [(r["x"], r["y"]) for r in rows if r["cls"] == k]
            if P:
                P = np.array(P)
                ax.scatter(P[:, 0], P[:, 1], s=18, c=col[k], label=f"{lab[k]} ({len(P)})")
        ax.set_aspect("equal")
        ax.legend(loc="upper right", fontsize=8)
        ax.set_title(f"{a.map.name}: map distinctiveness (proxy, synthetic map scans, {a.step:g} m grid)")
        fig.savefig(a.out / "distinct.png", dpi=110, bbox_inches="tight")
    except Exception as e:  # noqa: BLE001
        print("plot failed", e)


if __name__ == "__main__":
    main()
