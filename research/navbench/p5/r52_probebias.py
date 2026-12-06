#!/usr/bin/env python3
"""R52: selection bias of the phase-1 probe categories (evaluate.probes):
  r2 = best far (>= 3 m) T1-native 2D fit / 2D fit at the reference, 2D = phase-1 research proxy wall (front only)
  r3 = best far (> 2 m / 20 deg) 3D inlier among the EVALUATED METHODS' OWN solutions / reference 3D inlier
  A = r2 >= 0.9 and r3 < 0.9 ("2D ambiguous, 3D separable"), B both >= 0.9, C neither, D r3 only, ? missing.
Reports (1) category counts and U3 correctness per category (frozen tau), (2) circularity: r3 uses the solutions of
the methods being scored, (3) on the stationary sets, r2 recomputed with the R52 PRODUCTION wall (P_FR) as
APPROXIMATION r2' = max(fit of the strongest far candidate kept by NMS: better/rival) / fit at reference -> how many
queries change between 'A' and 'C'. Usage: r52_probebias.py
"""
import json, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p0"))
import evaluate as E  # noqa: E402

RN = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark")
SETS = ["ROUTE2", "PATROL1", "PLAZAV4-plaza2", "PATROL3-1120", "NARROW-1120", "SD1203-POC", "SD1203-POC-vs1202",
        "ROUTE2-static", "PATROL1-static", "PLAZAV4-plaza2-static", "PATROL3-1120-static", "NARROW-1120-static",
        "SD1203-POC-static", "SD1203-POC-amb"]


def main():
    out = {"per_cat": {}, "static_prod_wall": {}}
    for form in ("S", "L"):
        cnt, cor = Counter(), Counter()
        for s in SETS:
            for x in open(RN / "p0/m" / s / f"rows_{form}.jsonl"):
                r = json.loads(x)
                r["site"] = s
                c = E.probes(r)[2]
                p = E.pool(r, E.POOLS["U3"])
                j = E.judge(dict(r, U3=p), "U3", E.FROZEN_TAU) if p else None
                cnt[c] += 1
                cor[c] += bool(j and j["acc3"] and j["correct"])
        out["per_cat"][form] = {c: {"n": cnt[c], "u3_acc_correct": cor[c]} for c in sorted(cnt)}
    flips = Counter()
    for s in [x for x in SETS if x.endswith("-static")]:
        R52 = {json.loads(x)["q"]: json.loads(x) for x in open(RN / "p5/r52" / s / "rows.jsonl")}
        for x in open(RN / "p0/m" / s / "rows_L.jsonl"):
            r = json.loads(x)
            r["site"] = s
            r2, r3, c = E.probes(r)
            w = (R52.get(r["q"]) or {}).get("P_FR") or {}
            ru = w.get("rules")
            if not ru or r3 is None:
                flips["no_prod_wall_or_r3"] += 1
                continue
            far = [v[2] for v in (ru.get("best_far"), ru.get("rival")) if v]
            r2p = (max(far) / ru["fit"]) if (far and ru["fit"] > 0) else 0.0
            cp = {(True, False): "A", (True, True): "B", (False, False): "C", (False, True): "D"}[(r2p >= 0.9, r3 >= 0.9)]
            flips[f"{c}->{cp}"] += 1
    out["static_prod_wall"] = dict(flips)
    (RN / "p5/r52/probebias.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
