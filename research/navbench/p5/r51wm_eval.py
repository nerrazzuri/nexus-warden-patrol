#!/usr/bin/env python3
"""R51 wrong-map counterexamples: queries of site X run (phase-1 run_methods.py, unchanged) against the map of a
different site Y. Truth by construction: the robot is not in map Y, so EVERY 3D-gate accept (frozen tau 0.7,
amb <= 0.9) is a confirmed false accept, and every production-2D 'ok' / native decide accept is one too.
Per pair and form: n, accepts per method (T1/T3/T5/T6, pooled U3/Uall), T1 native (decide hard, as phase 1) accept,
inlier / amb distribution of the U3 best (how close to the gate the wrong map gets).
Usage: r51wm_eval.py
"""
import json, sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p0"))
import evaluate as E  # noqa: E402

D = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p5/r51wm")
METH = ("T1", "T3", "T5", "T6")


def acc(p):
    return p is not None and p.get("best") is not None and p["inlier"] >= E.FROZEN_TAU and (p.get("amb") is None or p["amb"] <= E.AMB)


def main():
    out = {}
    for d in sorted(D.iterdir()):
        for form in ("S", "L"):
            f = d / f"rows_{form}.jsonl"
            if not f.exists():
                continue
            R = [json.loads(x) for x in open(f)]
            o = {"n": len(R)}
            for k in METH:
                o[k] = sum(acc(r.get(k)) for r in R)
            for nm, mem in E.POOLS.items():
                P = [E.pool(r, mem) for r in R]
                o[nm] = sum(acc(p) for p in P)
                inl = [p["inlier"] for p in P if p and p.get("best") is not None]
                if nm == "U3" and inl:
                    o["U3_inlier_p50_p90_max"] = [round(float(np.percentile(inl, q)), 3) for q in (50, 90, 100)]
                    o["U3_accepts"] = [[r["q"], p["inlier"], p["amb"]] for r, p in zip(R, P) if acc(p)]
            o["T1_native_accept"] = sum(bool((r.get("T1") or {}).get("native", {}).get("accept")) for r in R)
            out[f"{d.name}/{form}"] = o
    (D / "summary.json").write_text(json.dumps(out, indent=1))
    for k, v in out.items():
        print(k, json.dumps(v))


if __name__ == "__main__":
    main()
