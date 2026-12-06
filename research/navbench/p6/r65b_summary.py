#!/usr/bin/env python3
"""R65 step 1b summary (prereg p6-prereg.md addendum A). Per arm, paced run dir r65b-<tag>/<arm>/<scenario>/cl.json:
runs, reached, Km (moving contact runs), Ks (stationary-contact runs), class histogram, sim/wall ratio (from stderr
'(Xs 实)' lines) with INVALID rule ratio > 1.05 or < 0.5, Nav2 fallback, and the contact signature
(NO_REACTION / CAPPED / STOPPED_LATE, see r65_signature.py). R56 unpaced numbers printed next to it, never merged.
Usage: r65b_summary.py RUNDIR"""
import glob, gzip, json, re, statistics as st, sys
from collections import Counter
from pathlib import Path

D = Path(sys.argv[1])
P5 = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p5/r56")


def sig(t):
    ci = next((i for i, x in enumerate(t) if x.get("contact") or (x.get("mover_clear") is not None and x["mover_clear"] <= 0.0)), None)
    if ci is None:
        return None
    w = t[max(0, ci - 20):ci]
    if any(x.get("icpt") or (x.get("sent") and abs(x["sent"][0]) < 0.02 and x.get("raw") and abs(x["raw"][0]) > 0.05) for x in w):
        return "STOPPED_LATE"
    if any(x.get("sent") and x.get("raw") and x["sent"][0] < x["raw"][0] - 0.02 for x in w):
        return "CAPPED"
    return "NO_REACTION"


def arm(dirs, paced=True):
    R, ratios, sigs, inval = [], [], Counter(), 0
    for d in dirs:
        d = Path(d)
        if not (d / "cl.json").exists():
            continue
        cl = json.load(open(d / "cl.json"))
        rr = []
        for l in open(d / "stderr.txt"):
            m = re.match(r"(\S+)\s+#(\d+)\s+\S+\s+ok=\d crash=\d t=\s*([\d.]+)s stops=\d+ \(([\d.]+)s 实\)", l)
            if m:
                rr.append(float(m.group(3)) / max(float(m.group(4)), 1e-3))
        T = json.load(gzip.open(d / "cl.ticks.json.gz")) if (d / "cl.ticks.json.gz").exists() else {}
        for i, r in enumerate(cl["results"]):
            ratio = rr[i] if i < len(rr) else None
            bad = (paced and ratio is not None and (ratio > 1.05 or ratio < 0.5)) or bool(r["extra"].get("fallback"))
            inval += bad
            m = r["extra"]["m"]
            R.append({"ok": r["ok"], "km": (m.get("contact_moving") or 0) > 0, "ks": (m.get("contact_stationary") or 0) > 0,
                      "cls": m.get("class"), "ratio": ratio, "invalid": bad, "sc": r["scenario"], "seed": r["seed"]})
            if ratio is not None:
                ratios.append(ratio)
            s = sig(T.get(f"{r['scenario']}#{r['seed']}", []))
            if s:
                sigs[s] += 1
    v = [r for r in R if not r["invalid"]]
    return {"runs": len(R), "invalid": inval, "valid": len(v), "reached": sum(r["ok"] for r in v),
            "Km_runs": sum(r["km"] for r in v), "Ks_runs": sum(r["ks"] for r in v),
            "contact_runs": sum(r["km"] or r["ks"] for r in v), "class": dict(Counter(r["cls"] for r in v)),
            "ratio_med": round(st.median(ratios), 2) if ratios else None,
            "ratio_range": [round(min(ratios), 2), round(max(ratios), 2)] if ratios else None,
            "signature": dict(sigs),
            "per_scenario_contact": {s: f"{sum(r['km'] or r['ks'] for r in v if r['sc'] == s)}/{sum(r['sc'] == s for r in v)}"
                                     for s in sorted({r['sc'] for r in v})}}


out = {}
for a in ("dev_sf9", "base_legacy", "base_strict"):
    out[a] = {"paced": arm(sorted(x for x in glob.glob(str(D / a / "*")) if ".interrupted" not in Path(x).name)), "r56_unpaced": arm([P5 / a], paced=False)}
print(json.dumps(out, ensure_ascii=False, indent=1))
(D / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
