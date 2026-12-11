#!/usr/bin/env python3
"""3D-R02-1: layered audit of frozen U3 false accepts / missed recalls on EXISTING rows only (prereg p3d-prereg.md §2).
No new run. Pooled U3 = unchanged p0/evaluate.py::pool; research frozen gate tau 0.7 / amb 0.9 (history, not production).
Outcome per unit: OK (accept & consistent), CR (reject & no consistent pooled solution = correct reject of the gate,
still a missed localisation), FA (accept & inconsistent), FR (reject & best consistent).
For CR (missed recall) and FA/FR the first applicable layer L0..L7 is assigned (prereg order).
Evidence: CONFIRMED (constructed truth = wrong map, or R51 production comparison), REF_ONLY (judged only against the
non-independent window reference), UNKNOWN (reference flagged untrustworthy).
Usage: r02_layers.py OUT_DIR
"""
from __future__ import annotations

import json, math, sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

R = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(R / "research/navbench/p0"))
import common as C  # noqa: E402
import evaluate as E  # noqa: E402

P0, P5 = R / "runs/navigation-benchmark/p0", R / "runs/navigation-benchmark/p5"
MAPS = {"MALL3": "/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3",
        "PLAZA2": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2",
        "M1120": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out",
        "SD03": "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1",
        "SD02": "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261202-1-dn1-dn1-dn1-dn1"}
SITE_MAP = {"ROUTE2": "MALL3", "ROUTE2-static": "MALL3", "PATROL1": "MALL3", "PATROL1-static": "MALL3",
            "PLAZAV4-plaza2": "PLAZA2", "PLAZAV4-plaza2-static": "PLAZA2", "PATROL3-1120": "M1120",
            "PATROL3-1120-static": "M1120", "NARROW-1120": "M1120", "NARROW-1120-static": "M1120",
            "SD1203-POC": "SD03", "SD1203-POC-static": "SD03", "SD1203-POC-amb": "SD03", "SD1203-POC-vs1202": "SD02"}
REF_SITE = {s: s.replace("-static", "").replace("-amb", "") for s in SITE_MAP}
TUNE = {"ROUTE2", "ROUTE2-static"}
TAU, AMB = 0.7, 0.9


def cov_path(mp):
    from nexwar_localizer.frames import Frames
    d = Path(MAPS[mp])
    Lm = np.array(Frames.load(d / "frames.json").level_matrix())
    p = np.array(json.load(open(d / "coverage.json"))["path"], float)
    return (np.c_[p, np.zeros(len(p))] @ Lm.T)[:, :2]


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    wins = json.load(open(P5 / "r51/refaudit_windows.json"))
    qa = {(r["set"], r["form"], r["q"]): r for r in json.load(open(P5 / "r51/queryaudit.json"))["rows"]}
    paths = {m: cov_path(m) for m in MAPS}
    hmin = {}
    for f in (P5 / "r54").glob("*.jsonl"):
        for r in map(json.loads, open(f)):
            hmin[(r["site"], r["form"], r["q"])] = r.get("hmin")
    units = []
    srcs = [(s, SITE_MAP[s], P0 / "m" / s, False) for s in SITE_MAP]
    for d in sorted((P5 / "r51wm").iterdir()):
        if d.is_dir():
            s, m = d.name.split("__on__")
            srcs.append((s, m, d, True))
    for site, mp, mdir, wrong in srcs:
        qmeta = {json.loads(x)["q"]: json.loads(x) for x in open(P0 / "q" / site / "queries.jsonl")}
        for form in "SL":
            fp = mdir / f"rows_{form}.jsonl"
            if not fp.exists():
                continue
            for row in map(json.loads, open(fp)):
                q = row["q"]
                u = E.pool(row, E.POOLS["U3"])
                meta = qmeta[q]
                ref = E.ref_of(row)
                rec = {"site": site, "map": mp, "form": form, "q": q, "wrong_map": wrong, "tune": site in TUNE,
                       "n_pts": row.get("n_pts"), "wall_pts": row.get("wall_pts")}
                if u is None:
                    acc, best, inl, amb = False, None, None, None
                else:
                    best, inl, amb = u["best"], u["inlier"], u["amb"]
                    acc = inl >= TAU and (amb is None or amb <= AMB)
                rec.update(accept=acc, best=best, inlier=inl, amb=amb)
                if wrong:                      # truth by construction: no consistent pose exists on this map
                    rec.update(outcome="FA" if acc else "CR_WRONGMAP", layer="L1_coverage_wrongmap" if acc else None,
                               evidence="CONFIRMED", err=None)
                    units.append(rec)
                    continue
                d, a = E.perr(best, ref) if best else (math.inf, math.inf)
                sols = u["sols"] if u else []
                any_ok = any(E.perr(s[1:], ref)[0] <= 0.5 and E.perr(s[1:], ref)[1] <= 5.0 for s in sols)
                cands = u["cands"] if u else []
                near = any(E.perr(c, ref)[0] <= 1.0 and E.perr(c, ref)[1] <= 15.0 for c in cands)
                correct = d <= 0.5 and a <= 5.0
                outcome = ("OK" if correct else "FA") if acc else ("FR" if correct else "CR")
                rec.update(outcome=outcome, err=[round(d, 2), round(a, 1)] if best else None, near_cand=near, any_ok=any_ok)
                # ---- flags
                w = None
                wl = wins.get(REF_SITE[site])
                if wl is not None and meta.get("window") is not None and meta["window"] < len(wl):
                    w = wl[meta["window"]]
                a_r = qa.get((site, form, q))
                flags = []
                if w and w.get("spans_jump"):
                    flags.append("ref_window_spans_kiss_jump")
                if site.endswith("-amb"):
                    flags.append("ref_window_ambiguous_by_construction")
                if a_r and a_r.get("ref_status") == "wrong":
                    flags.append("ref_disagrees_with_production")
                if (form == "S" and (row.get("n_pts") or 0) < 2000) or (row.get("wall_pts") or 0) < 50:
                    flags.append("thin_input")
                cd = float(np.min(np.hypot(*(paths[mp] - np.array(ref[:2])).T)))
                rec.update(flags=flags, cov_dist_m=round(cd, 2), hmin=hmin.get((site, form, q)),
                           ref_window_stationary=None if w is None else w.get("stationary"))
                # ---- evidence
                ev = "REF_ONLY"
                if flags and any(f.startswith("ref_") for f in flags):
                    ev = "UNKNOWN"
                if a_r and a_r.get("u3_vs_prod_m") is not None and best is not None:
                    ev = "CONFIRMED"
                    rec["u3_vs_prod_m"] = a_r["u3_vs_prod_m"]
                    rec["prod_says"] = "u3_within_1m" if a_r["u3_vs_prod_m"] <= 1.0 else ("u3_off_gt2m" if a_r["u3_vs_prod_m"] > 2 else "grey")
                rec["evidence"] = ev
                # ---- layer (only for errors / missed recall)
                layer = None
                if outcome in ("FA", "FR", "CR"):
                    if flags:
                        layer = "L0_input_untrusted"
                    elif cd > 3.0:
                        layer = "L1_coverage"
                    elif outcome in ("FA", "CR") and not near:
                        layer = "L2_candidate_miss"
                    elif outcome in ("FA", "CR") and not any_ok:
                        layer = "L3_registration"
                    elif outcome in ("FA", "CR") and any_ok:
                        layer = "L4_ranking"
                    elif outcome == "FR" and inl is not None and inl >= TAU and amb is not None and amb > AMB:
                        layer = "L5_ambiguity"
                    else:
                        layer = None
                    if layer in ("L3_registration", "L4_ranking") and outcome == "FA" and amb is not None and 0.85 <= amb <= 0.9:
                        rec["also_L5_amb_near_gate"] = True
                    if outcome == "FA" and layer in ("L3_registration",):
                        yaw = math.radians(ref[2])
                        dx, dy = best[0] - ref[0], best[1] - ref[1]
                        along = abs(dx * math.cos(yaw) + dy * math.sin(yaw))
                        if d <= 2.0 and a <= 5.0 and along >= 0.7 * d:
                            layer = "L6_degeneracy_along_track"
                    if layer is None:
                        layer = "L7_other" + ("_inlier_below_tau" if (inl is not None and inl < TAU) else "")
                rec["layer"] = layer
                units.append(rec)
    with (out / "r02_units.jsonl").open("w") as f:
        for r in units:
            f.write(json.dumps(r) + "\n")
    summ = defaultdict(Counter)
    for r in units:
        grp = "wrongmap" if r["wrong_map"] else ("tune" if r["tune"] else ("amb" if r["site"].endswith("-amb") else "eval"))
        summ[f"{grp}/{r['form']}/outcome"][r["outcome"]] += 1
        if r.get("layer"):
            summ[f"{grp}/{r['form']}/{r['outcome']}/layer"][r["layer"]] += 1
            summ[f"{grp}/{r['form']}/{r['outcome']}/evidence"][r["evidence"]] += 1
    (out / "r02_summary.json").write_text(json.dumps({k: dict(v) for k, v in sorted(summ.items())}, indent=1, ensure_ascii=False))
    print(json.dumps({k: dict(v) for k, v in sorted(summ.items())}, ensure_ascii=False))


if __name__ == "__main__":
    main()
