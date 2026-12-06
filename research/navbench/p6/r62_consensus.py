#!/usr/bin/env python3
"""R62 add-on: cross-source consensus = how many U3 members (T1 / T3 / T5) have their OWN best inside the pooled best
cluster (1.0 m / 10 deg), and the support count of that cluster. Descriptive only (historical rows, no cut chosen)."""
import json, math, sys
from collections import Counter
from pathlib import Path
RN = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark")
A = [json.loads(x) for x in open(RN / "p6/r62/axes.jsonl")]
def wrap(a): return (a + 180) % 360 - 180
def rowdir(s):
    return RN / "p5/r51wm" / s if "__on__" in s else RN / "p0/m" / s
out = Counter(); ex = []
for a in A:
    if "label" not in a: continue
    r = next(json.loads(x) for x in open(rowdir(a["set"]) / f"rows_{a['form']}.jsonl") if json.loads(x)["q"] == a["q"])
    b = a["top_clusters"][0]
    agree = sum(1 for k in ("T1", "T3", "T5") if (r.get(k) or {}).get("best") and
                math.hypot(r[k]["best"][0] - b[1], r[k]["best"][1] - b[2]) <= 1.0 and abs(wrap(r[k]["best"][2] - b[3])) <= 10)
    have = sum(1 for k in ("T1", "T3", "T5") if (r.get(k) or {}).get("best"))
    g = a["label"] if (a["acc3"] or a["kind"] == "wrongmap") else "rej_" + a["label"]
    out[(a["form"], g, f"{agree}/{have}")] += 1
    a["consensus"] = f"{agree}/{have}"
    if a["set"] in ("SD1203-POC-vs1202", "SD1203-POC-amb") and a["q"] in (0, 7, 13) and a["form"] == "L" or g == "wrongmap_fa":
        ex.append((a["set"], a["form"], a["q"], g, a["consensus"], b[4]))
for k in sorted(out): print(k, out[k])
print("named:", ex)
(RN / "p6/r62/axes_consensus.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in A))
