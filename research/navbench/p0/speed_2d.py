#!/usr/bin/env python3
"""E-P0-GLOC: is the production 2D check's rejection of the CORRECT pose an artefact of moving, un-deskewed queries?
For every query: speed from the reference odometry (KISS-ICP, +-0.5 s), production 2D fit / verdict at the
reference pose (run_methods prod2d_at_ref). Splits stationary (< 0.1 m/s) vs moving.
Usage: speed_2d.py P0_RUNS_DIR SITE [SITE ...]
"""
import json, sys
from pathlib import Path

import numpy as np


def main():
    O = Path(sys.argv[1])
    out = {}
    for site in sys.argv[2:]:
        od = np.load(O / "ref" / site.removesuffix("-static") / "odom.npz")
        T, P = od["t"] / 1e9, od["O"][:, :3, 3]
        res = []
        for form in ("S", "L"):
            f = O / "m" / site / f"rows_{form}.jsonl"
            if not f.exists():
                continue
            for x in open(f):
                r = json.loads(x)
                k0, k1 = np.searchsorted(T, r["t"] - 0.5), np.searchsorted(T, r["t"] + 0.5)
                k1 = min(k1, len(T) - 1)
                v = float(np.linalg.norm(P[k1] - P[k0]) / max(T[k1] - T[k0], 1e-3)) if k1 > k0 else float("nan")
                p = r["prod2d_at_ref"]
                res.append({"form": form, "q": r["q"], "v": round(v, 2), "fit": p["fit"], "ok": p["ok"],
                            "why": p["why"][:30]})
        def agg(R):
            return {"n": len(R), "ok": sum(r["ok"] for r in R),
                    "fit_median": round(float(np.median([r["fit"] or 0 for r in R])), 3) if R else None}
        out[site] = {}
        for form in ("S", "L"):
            R = [r for r in res if r["form"] == form]
            out[site][form] = {"stationary(<0.1m/s)": agg([r for r in R if r["v"] < 0.1]),
                               "slow(0.1-0.5)": agg([r for r in R if 0.1 <= r["v"] < 0.5]),
                               "moving(>=0.5)": agg([r for r in R if r["v"] >= 0.5]),
                               "spearman_v_fit": None}
            if len(R) >= 5:
                from scipy.stats import spearmanr
                rho, pv = spearmanr([r["v"] for r in R], [r["fit"] or 0 for r in R])
                out[site][form]["spearman_v_fit"] = [round(float(rho), 2), round(float(pv), 3)]
    print(json.dumps(out, indent=1, ensure_ascii=False))
    (O / "speed_2d.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
