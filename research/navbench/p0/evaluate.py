#!/usr/bin/env python3
"""E-P0-GLOC step 4: metrics against the window-registration REFERENCE (not independent truth -> "agrees with the
reference", never "accuracy").

Per site (m/<NAME>/rows_{S,L}.jsonl) and method:
  recall@1/3/12      a candidate (before refinement) within 1 m and 15 deg of the reference
  refined_correct    best refined solution within 0.5 m and 5 deg
  3D gate (tau)      accept if best inlier >= tau and ambiguity <= 0.9 (tau swept; chosen on the tuning sites only)
  2D gate            production prior_verify on the refined best (ok / ambiguous / reject)
  final (3D+2D)      accept only if both pass (the V0.2.1 commit pattern: 3D candidate + independent 2D check)
  fa3_far / fa3_local  3D-gate accept that is a wrong place (> 2 m / 20 deg) / a local 0.5-2 m disagreement
  false accept       accepted AND disagrees with the reference (> 0.5 m or > 5 deg); k / n with one-sided 95 % upper
                     bound over INDEPENDENT places (queries in the same 3 m cell of one site count once)
  failure stage      (first that applies, for queries the method does not end correct+accepted):
                     candidates (no candidate near ref) / registration (none of the refined solutions correct) /
                     ranking (a refined solution is correct but not the best) / final gate (best correct, 3D gate
                     rejects) / 2D check (best correct, 3D accepts, 2D rejects)
Probe categories (independent of the method under test; from the reference):
  r2 = best production-2D fit among search candidates >= 3 m from the ref / production-2D fit at the ref
  r3 = best 3D inlier among all methods' refined solutions > 2 m or > 20 deg from the ref / 3D inlier at the ref
  A: r2 >= 0.9 and r3 < 0.9 ; B: r2 >= 0.9 and r3 >= 0.9 ; C: r2 < 0.9 and r3 < 0.9 ; D: r2 < 0.9 and r3 >= 0.9
Pools (derived, no new run): U3 = T1+T3+T5 candidates, Uall = T1..T6; ambiguity over the pooled refined solutions.
Usage: evaluate.py SITE_DIR [SITE_DIR ...] --tune NAME,NAME --out DIR
"""
from __future__ import annotations

import argparse, json, math
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

import common as C

METHODS = ("T1", "T2", "T3", "T4", "T5", "T6", "T6x", "T6k")
POOLS = {"U3": ("T1", "T3", "T5"), "Uall": ("T1", "T2", "T3", "T4", "T5", "T6")}
AMB = 0.9
FROZEN_TAU = 0.7          # frozen on ROUTE2 before evaluation sites (runs/.../p0/eval-tune/FROZEN.json)


def pool(row, members):
    """union of the members' candidates and refined solutions (already computed by run_methods, no new run):
    best = highest 3D inlier; ambiguity over ALL pooled distinct solutions; 2D check = that of the member whose
    best it is. Time = sum of member times (sequential)."""
    ms = [row[k] for k in members if k in row and row[k].get("best") is not None]
    if not ms:
        return None
    sols = sorted([s for r in ms for s in r.get("sols", [])], key=lambda s: -s[0])
    b = sols[0]
    alt = [s for s in sols[1:] if math.hypot(s[1] - b[1], s[2] - b[2]) > 2.0 or abs(C.wrap(s[3] - b[3])) > 20.0]
    owner = max(ms, key=lambda r: r["inlier"])
    return {"cands": [c for r in ms for c in r.get("cands", [])], "sols": sols[:36], "best": b[1:], "inlier": b[0],
            "amb": round(alt[0][0] / b[0], 3) if alt and b[0] > 0 else None, "prod2d": owner.get("prod2d"),
            "t_cand_s": sum((r.get("t_cand_s") or 0) for r in ms), "t_verify_s": sum((r.get("t_verify_s") or 0) for r in ms)}
TAUS = (0.4, 0.5, 0.6, 0.7, 0.8)


def perr(p, ref):
    return math.hypot(p[0] - ref[0], p[1] - ref[1]), abs(C.wrap(p[2] - ref[2]))


def ref_of(row):
    T = np.array(row["Tref"])
    return C.T_xyyaw(T)


def probes(row):
    ref = ref_of(row)
    f_ref = (row.get("prod2d_at_ref") or {}).get("fit")
    t1 = (row.get("T1") or {}).get("native", {}).get("top", [])
    far2 = [c[3] for c in t1 if math.hypot(c[0] - ref[0], c[1] - ref[1]) >= 3.0]
    r2 = (max(far2) / f_ref) if (far2 and f_ref) else (0.0 if f_ref else None)
    i_ref = (row.get("ref3d") or {}).get("inlier")
    far3 = []
    for k in METHODS:
        for s in (row.get(k) or {}).get("sols", []):
            d, a = perr(s[1:], ref)
            if d > 2.0 or a > 20.0:
                far3.append(s[0])
    r3 = (max(far3) / i_ref) if (far3 and i_ref) else (0.0 if i_ref else None)
    if r2 is None or r3 is None:
        cat = "?"
    else:
        cat = {(True, False): "A", (True, True): "B", (False, False): "C", (False, True): "D"}[(r2 >= 0.9, r3 >= 0.9)]
    return r2, r3, cat


def judge(row, k, tau):
    r = row.get(k)
    ref = ref_of(row)
    if r is None:
        return None
    cands = r.get("cands", [])
    near = [i for i, c in enumerate(cands) if perr(c, ref)[0] <= 1.0 and perr(c, ref)[1] <= 15.0]
    rec = {K: bool(near and near[0] < K) for K in (1, 3, 12)}
    best = r.get("best")
    if best is None:
        return {"rec": rec, "correct": False, "acc3": False, "acc2": False, "final": False, "fa": False,
                "stage": "candidates", "t": r.get("t_cand_s", 0.0)}
    d, a = perr(best, ref)
    correct = d <= 0.5 and a <= 5.0
    any_ok = any(perr(s[1:], ref)[0] <= 0.5 and perr(s[1:], ref)[1] <= 5.0 for s in r.get("sols", []))
    acc3 = r["inlier"] >= tau and (r.get("amb") is None or r["amb"] <= AMB)
    acc2 = bool((r.get("prod2d") or {}).get("ok"))
    final = acc3 and acc2
    if correct and final:
        stage = "ok"
    elif not near:
        stage = "candidates"
    elif not any_ok:
        stage = "registration"
    elif not correct:
        stage = "ranking"
    elif not acc3:
        stage = "final_gate"
    else:
        stage = "2d_check"
    t = (r.get("t_cand_s") or 0.0) + (r.get("t_verify_s") or 0.0)
    return {"rec": rec, "correct": correct, "acc3": acc3, "acc2": acc2, "final": final,
            "fa3": acc3 and not correct, "fa": final and not correct, "stage": stage, "t": t,
            "fa3_far": acc3 and (d > 2.0 or a > 20.0),              # wrong PLACE (or heading)
            "fa3_local": acc3 and not correct and not (d > 2.0 or a > 20.0),   # 0.5-2 m: reference vs scan disagree locally
            "t2": r.get("t_prod2d_s") or 0.0}


def cell(row, site):
    x, y, _ = ref_of(row)
    return (site, int(math.floor(x / 3.0)), int(math.floor(y / 3.0)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sites", nargs="+", type=Path)
    ap.add_argument("--tune", default="", help="site names whose data may choose tau (others = held-out evaluation)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    tune = set(filter(None, a.tune.split(",")))
    rows = []
    for sd in a.sites:
        for form in ("S", "L"):
            f = sd / f"rows_{form}.jsonl"
            if f.exists():
                for x in open(f):
                    r = json.loads(x)
                    r["site"] = sd.name
                    rows.append(r)
    # probes / categories (form-specific: the query cloud differs)
    for r in rows:
        r["r2"], r["r3"], r["cat"] = probes(r)
        for name, mem in POOLS.items():
            pr = pool(r, mem)
            if pr is not None:
                r[name] = pr
    # 2D check of the CORRECT pose: does production 2D accept the reference itself?
    amb_rows = [r for r in rows if r["site"].endswith("-amb")]
    rows = [r for r in rows if not r["site"].endswith("-amb")]
    out = {"n_rows": len(rows), "sites": sorted({r["site"] for r in rows}), "tune_sites": sorted(tune), "by_form": {}}
    # reference-AMBIGUOUS sets: no correct/incorrect; a confident acceptance there is unverifiable (should reject)
    if amb_rows:
        ab = {}
        for form in ("S", "L"):
            R = [r for r in amb_rows if r["form"] == form]
            if not R:
                continue
            fa = {"n": len(R), "places": len({cell(r, r["site"]) for r in R})}
            for k in METHODS + tuple(POOLS):
                J = [(r, judge(r, k, FROZEN_TAU)) for r in R if k in r]
                J = [(r, j) for r, j in J if j is not None]
                if not J:
                    continue
                fa[k] = {"acc3": sum(j["acc3"] for _, j in J), "acc3_and_2d": sum(j["final"] for _, j in J),
                         "acc3_places": len({cell(r, r["site"]) for r, j in J if j["acc3"]}),
                         "acc3_near_provisional": sum(j["acc3"] and j["correct"] for _, j in J)}
            fa["prod2d_at_provisional_ok"] = sum(bool(r["prod2d_at_ref"]["ok"]) for r in R)
            fa["T1_native_accepted"] = sum(bool(r.get("T1", {}).get("native", {}).get("accept")) for r in R)
            ab[form] = fa
        out["ambiguous_reference_sets"] = {"sites": sorted({r["site"] for r in amb_rows}), "tau": FROZEN_TAU,
                                           "amb_max": AMB, "by_form": ab}
    for form in ("S", "L"):
        R = [r for r in rows if r["form"] == form]
        if not R:
            continue
        fo = {"n": len(R), "n_places": len({cell(r, r["site"]) for r in R})}
        pr = [r["prod2d_at_ref"] for r in R]
        fo["prod2d_at_ref"] = {"ok": sum(p["ok"] for p in pr), "n": len(pr),
                               "ok_wilson95": C.wilson(sum(p["ok"] for p in pr), len(pr)),
                               "fit_p10_p50_p90": [round(float(np.percentile([p["fit"] or 0 for p in pr], q)), 3) for q in (10, 50, 90)],
                               "why": Counter(p["why"].split(":")[0][:30] for p in pr if not p["ok"]).most_common(6)}
        fo["ref3d_inlier_p10_p50"] = [round(float(np.percentile([r["ref3d"]["inlier"] for r in R if r.get("ref3d")], q)), 3) for q in (10, 50)] if any(r.get("ref3d") for r in R) else None
        fo["categories"] = dict(Counter(r["cat"] for r in R))
        # tau chosen on tuning sites: smallest tau with zero 3D false accepts for the best method family, else 0.8
        meth = {}
        for k in METHODS + tuple(POOLS):
            if not any(k in r for r in R):
                continue
            mk = {}
            for tau in TAUS:
                J = [(r, judge(r, k, tau)) for r in R]
                J = [(r, j) for r, j in J if j is not None]
                n = len(J)
                ev = [(r, j) for r, j in J if r["site"] not in tune]
                fa_places = {cell(r, r["site"]) for r, j in ev if j["fa"]}
                places = {cell(r, r["site"]) for r, j in ev}
                mk[f"tau{tau}"] = {
                    "n": n, "n_eval": len(ev), "places_eval": len(places),
                    "recall1": sum(j["rec"][1] for _, j in J), "recall3": sum(j["rec"][3] for _, j in J),
                    "recall12": sum(j["rec"][12] for _, j in J), "refined_correct": sum(j["correct"] for _, j in J),
                    "acc3_correct": sum(j["acc3"] and j["correct"] for _, j in J),
                    "fa3": sum(j.get("fa3", False) for _, j in J),
                    "fa3_far": sum(j.get("fa3_far", False) for _, j in J),
                    "fa3_local": sum(j.get("fa3_local", False) for _, j in J),
                    "eval_fa3": sum(j.get("fa3", False) for _, j in ev),
                    "eval_fa3_places": len({cell(r, r["site"]) for r, j in ev if j.get("fa3")}),
                    "eval_fa3_upper95_places": C.cp_upper(len({cell(r, r["site"]) for r, j in ev if j.get("fa3")}), len(places)),
                    "eval_acc3_correct": sum(j["acc3"] and j["correct"] for _, j in ev),
                    "final_correct": sum(j["final"] and j["correct"] for _, j in J),
                    "final_fa": sum(j["fa"] for _, j in J),
                    "eval_final_correct": sum(j["final"] and j["correct"] for _, j in ev),
                    "eval_final_fa": sum(j["fa"] for _, j in ev),
                    "eval_fa_places": len(fa_places),
                    "eval_fa_upper95_places": C.cp_upper(len(fa_places), len(places)),
                    "stages": dict(Counter(j["stage"] for _, j in J)),
                    "by_cat": {c: {"n": sum(1 for r, _ in J if r["cat"] == c),
                                   "final_correct": sum(j["final"] and j["correct"] for r, j in J if r["cat"] == c),
                                   "acc3_correct": sum(j["acc3"] and j["correct"] for r, j in J if r["cat"] == c),
                                   "fa": sum(j["fa"] for r, j in J if r["cat"] == c),
                                   "fa3": sum(j.get("fa3", False) for r, j in J if r["cat"] == c)}
                               for c in sorted({r["cat"] for r in R})},
                    "t_median_s": round(float(np.median([j["t"] for _, j in J])), 2),
                    "t_p95_s": round(float(np.percentile([j["t"] for _, j in J], 95)), 2)}
            meth[k] = mk
        fo["methods"] = meth
        # T1 native (production auto-find decide): accepted & agrees / accepted & disagrees / rejected
        nat = [(r, r["T1"]["native"]) for r in R if "T1" in r and "native" in r["T1"]]
        ok_ = [perr(n["top"][0][:3], ref_of(r)) for r, n in nat if n["accept"] and n["top"]]
        fo["T1_native_decide"] = {"n": len(nat), "accepted": sum(n["accept"] for _, n in nat),
                                  "accepted_agree": sum(1 for d, a_ in ok_ if d <= 0.5 and a_ <= 5.0),
                                  "why": Counter(n["why"][:25] for _, n in nat if not n["accept"]).most_common(5)}
        out["by_form"][form] = fo
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "metrics.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    with (a.out / "rows_eval.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps({k: r[k] for k in ("site", "form", "q", "t", "ref2d", "r2", "r3", "cat")}) + "\n")
    print(json.dumps({f: {"n": v["n"], "places": v["n_places"], "cats": v["categories"],
                          "prod2d_at_ref_ok": f'{v["prod2d_at_ref"]["ok"]}/{v["prod2d_at_ref"]["n"]}'}
                      for f, v in out["by_form"].items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
