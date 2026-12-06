#!/usr/bin/env python3
"""R62 descriptive report over axes.jsonl (historical regression, NOT a CAL: no cut is chosen).
Groups = accepted rows by label (U3 frozen tau 0.7 / amb 0.9): correct / fa_far / local_err / wrongmap_fa,
plus rejected wrong-map rows. Per axis: min / p10 / median / max. Then the named counterexamples row by row."""
import json, sys
import numpy as np
F = sys.argv[1]
R = [json.loads(x) for x in open(F)]
def q(v):
    v = [x for x in v if x is not None]
    return "-" if not v else f"{min(v):.2f}/{np.percentile(v,10):.2f}/{np.median(v):.2f}/{max(v):.2f} (n={len(v)})"
def rr(r, k): return (r.get("rivals") or {}).get(k) and r["rivals"][k]["ratio"]
feats = {"inlier": lambda r: r.get("inlier"),
         "amb(any far)": lambda r: r.get("amb"),
         "rival far_same_head": lambda r: rr(r, "far_same_head"),
         "rival head": lambda r: rr(r, "head"),
         "n_r08": lambda r: r.get("n_r08"),
         "cov_best tight": lambda r: (r.get("cov_best") or {}).get("tight"),
         "cov_best coarse": lambda r: (r.get("cov_best") or {}).get("coarse"),
         "cov_rival coarse": lambda r: (r.get("cov_rival") or {}).get("coarse"),
         "coarse-tight gap": lambda r: r.get("cov_best") and r["cov_best"]["coarse"] - r["cov_best"]["tight"],
         "hmin": lambda r: (r.get("local") or {}).get("hmin"),
         "n_sols": lambda r: r.get("n_sols")}
for form in ("L", "S"):
    print(f"\n### form {form}  (min/p10/median/max)")
    G = {}
    for r in R:
        if r["form"] != form or "label" not in r: continue
        g = r["label"] if (r["acc3"] or r["kind"] == "wrongmap") else "rejected_" + r["label"]
        G.setdefault(g, []).append(r)
    print("| feature | " + " | ".join(f"{g} ({len(v)})" for g, v in sorted(G.items())) + " |")
    for n, f in feats.items():
        print(f"| {n} | " + " | ".join(q([f(r) for r in v]) for g, v in sorted(G.items())) + " |")
print("\n### named rows")
for r in R:
    key = (r["set"], r["form"], r["q"])
    if key in {("SD1203-POC-vs1202", "L", 0), ("SD1203-POC-amb", "L", 7), ("SD1203-POC-amb", "L", 13)} or \
       (r.get("label") == "wrongmap_fa") or (r.get("acc3") and r.get("label") == "fa_far"):
        print(json.dumps({k: r.get(k) for k in ("set", "form", "q", "label", "inlier", "amb", "rivals", "n_r08", "cov_best",
                                                  "cov_rival", "local", "top_clusters", "audit", "search")}, ensure_ascii=False))
