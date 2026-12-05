#!/usr/bin/env python3
"""E-P0-GLOC follow-up (EXPLORATORY, added after the freeze): can the 3D gate tell a position that is fixed from one that
slides along a degenerate corridor?

Why: the frozen gate only counts rivals > 2 m / 20 deg away. On SD1203-POC-amb (reference windows themselves along-track
ambiguous) the pooled U3 gate still accepted 21/41 L queries. A slide of 0.4-1.5 m is invisible to it.

Per query (form L, pooled U3 best pose, no new search):
  slide1   max over 8 horizontal directions of inlier(best shifted 1 m) / inlier(best)   (1.0 = no drop: degenerate)
  hmin     smallest eigenvalue of the GICP Hessian's x-y translation block / num_inliers  (small_gicp H, order rx ry rz tx ty tz)
Threshold for a degeneracy gate is chosen on the TUNE sites only (ROUTE2, ROUTE2-static), then applied unchanged.
Usage: degen.py P0_RUNS_DIR --tune ROUTE2,ROUTE2-static --out DIR  SITE=MAPDIR [...]
"""
import argparse, json, math, sys
from pathlib import Path

import numpy as np

import common as C
import evaluate as E
from run_methods import T_of


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", type=Path)
    ap.add_argument("--tune", default="ROUTE2,ROUTE2-static")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("sites", nargs="+")
    a = ap.parse_args()
    import small_gicp
    a.out.mkdir(parents=True, exist_ok=True)
    rows_out = []
    for arg in a.sites:
        site, mdir = arg.split("=", 1)
        m = C.Map(Path(mdir))
        qd = a.runs / "q" / site
        Q = np.load(qd / "queries.npz", allow_pickle=True)["L"]
        for x in open(a.runs / "m" / site / "rows_L.jsonl"):
            r = json.loads(x)
            r["site"] = site
            p = E.pool(r, E.POOLS["U3"])
            j = E.judge(dict(r, U3=p), "U3", E.FROZEN_TAU) if p else None
            if not p:
                continue
            src = np.asarray(Q[r["q"]], dtype=np.float64)
            T, inl = m.refine(src, T_of(*p["best"], m))
            s, _ = small_gicp.preprocess_points(src, downsampling_resolution=0.2)
            res = small_gicp.align(m.target, s, m.target_tree, init_T_target_source=T,
                                   registration_type="GICP", max_correspondence_distance=0.3)
            Ht = np.asarray(res.H)[3:5, 3:5]
            hmin = float(np.linalg.eigvalsh(Ht)[0] / max(res.num_inliers, 1))
            sl = []
            for k in range(8):
                ang = k * math.pi / 4
                Ts = T.copy(); Ts[0, 3] += math.cos(ang); Ts[1, 3] += math.sin(ang)
                sl.append(m.inlier(src, Ts) / max(inl, 1e-6))
            rows_out.append({"site": site, "q": r["q"], "amb_set": site.endswith("-amb"), "tune": site in a.tune.split(","),
                             "inlier": round(inl, 3), "amb": p["amb"], "slide1": round(max(sl), 3), "hmin": round(hmin, 3),
                             "acc3": bool(j and j.get("acc3")), "correct": bool(j and j.get("correct")),
                             "fa3": bool(j and j.get("fa3"))})
            print(json.dumps(rows_out[-1]), flush=True)
    (a.out / "degen_rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows_out))


if __name__ == "__main__":
    main()
