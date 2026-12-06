#!/usr/bin/env python3
"""R52 summary: per stationary site, production-faithful wall layer (P_FR front+rear / P_F front only) vs the phase-1
research proxy (rows_S / rows_L prod2d_at_ref): verify pass, first failing rule (what the robot reports), each rule
failing on its own, auto-find (decide soft = runtime, hard = phase-1). At the REFERENCE pose (not truth); for POC
queries the reference status vs production (r51 queryaudit) is attached.
Usage: r52_summary.py
"""
import json
from collections import Counter
from pathlib import Path

R = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark")
SITES = ["ROUTE2-static", "PATROL1-static", "PLAZAV4-plaza2-static", "PATROL3-1120-static", "NARROW-1120-static", "SD1203-POC-static"]
RULES = ["R_cover", "R_fit", "R_no_better", "R_no_rival", "R_topk", "R_near"]


def first_rule(why):
    w = why or ""
    for key, name in (("一个候选都没有", "no_cand"), ("覆盖不够", "R_cover"), ("要 0.55", "R_fit"), ("比候选更像", "R_no_better"),
                      ("也一样像", "R_no_rival"), ("没跟候选拉开", "R_topk"), ("近邻假设分不开", "R_near"),
                      ("动过", "moved"), ("核不了", "error")):
        if key in w:
            return name
    return "other:" + w[:24]


def main():
    qa = {}
    f = R / "p5/r51/queryaudit.json"
    if f.exists():
        for x in json.load(open(f))["rows"]:
            if x["set"] == "SD1203-POC-static" and x["form"] == "L":
                qa[x["q"]] = x["ref_status"]
    out = {}
    for s in SITES:
        p = R / "p5/r52" / s / "rows.jsonl"
        if not p.exists():
            continue
        rows = [json.loads(x) for x in open(p)]
        o = {"n": len(rows)}
        for arm in ("P_FR", "P_F"):
            A = [r[arm] for r in rows if r.get(arm) and "verify" in r[arm]]
            o[arm] = {"wall": len(A), "frames_p50": sorted(a["frames"] for a in A)[len(A) // 2] if A else None,
                      "pts_p50": sorted(a["rules"]["n_pts"] for a in A)[len(A) // 2] if A else None,
                      "sectors_p50": sorted(a["rules"]["sectors"] for a in A)[len(A) // 2] if A else None,
                      "verify_ok": sum(a["verify"]["ok"] for a in A),
                      "first_fail": dict(Counter(first_rule(a["verify"]["why"]) for a in A if not a["verify"]["ok"])),
                      "fails_each": {k: sum(not a["rules"][k] for a in A) for k in RULES},
                      "only_rule": dict(Counter(next(k for k in RULES if not a["rules"][k]) for a in A
                                                if sum(not a["rules"][k] for k in RULES) == 1)),
                      "fit_p50": round(sorted(a["rules"]["fit"] for a in A)[len(A) // 2], 3) if A else None,
                      "auto_soft_accept": sum(a["auto"]["soft"]["accept"] for a in A),
                      "auto_soft_agree": sum(a["auto"]["soft"]["agree"] for a in A),
                      "auto_hard_accept": sum(a["auto"]["hard"]["accept"] for a in A),
                      "auto_hard_agree": sum(a["auto"]["hard"]["agree"] for a in A),
                      "auto_soft_disagree": sum(a["auto"]["soft"]["accept"] and not a["auto"]["soft"]["agree"] for a in A)}
            if qa and s == "SD1203-POC-static":
                o[arm]["poc_verify_ok_by_refstatus"] = dict(Counter((qa.get(r["q"]), r[arm]["verify"]["ok"]) for r in rows
                                                                    if r.get(arm) and "verify" in r[arm]).items()).__repr__()
        for form in ("S", "L"):
            m = R / "p0/m" / s / f"rows_{form}.jsonl"
            if m.exists():
                M = [json.loads(x) for x in open(m)]
                o[f"phase1_{form}"] = {"n": len(M), "verify_ok": sum(bool(x["prod2d_at_ref"]["ok"]) for x in M),
                                       "first_fail": dict(Counter(first_rule(x["prod2d_at_ref"].get("why")) for x in M
                                                                  if not x["prod2d_at_ref"]["ok"]))}
        out[s] = o
    (R / "p5/r52/summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for s, o in out.items():
        print("==", s, "n", o["n"])
        for k in ("P_FR", "P_F", "phase1_S", "phase1_L"):
            if k in o:
                print("  ", k, json.dumps(o[k], ensure_ascii=False))


if __name__ == "__main__":
    main()
