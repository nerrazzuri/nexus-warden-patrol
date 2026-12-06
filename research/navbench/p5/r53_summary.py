#!/usr/bin/env python3
"""R53 summary (same definitions as p0/t0_summary.py):
  agree_refq   converged pose within 0.5 m / 5 deg of the static query's own reference ref2d
  agree_atpose same against the reference interpolated at the converged-pose time (k/n, n = rows with a valid window)
               the two differ by up to ~7 deg on still rows: reference noise, so both are reported
  mapfit_ok  median quality of the first 5 poses >= 0.7 (production good)
  verify     production 2D check on the PRODUCTION wall (P_FR) and on the phase-1 proxy (front-only)
  trusted    mapfit_ok and verify(P_FR) ok;  false trust = trusted and not agree
Also the phase-1 offline arms for the same queries (frozen rows_L): T1 native (decide hard, as phase 1), T1 + 3D gate,
U3 + 3D gate, so the four arms R53 asks for sit in one table. load_contaminated rows reported apart.
For POC rows the R51 production-track status of the reference is attached.
Usage: r53_summary.py
"""
import json, math, statistics, sys

import numpy as np
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p0"))
import evaluate as E  # noqa: E402

RN = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark")
GOOD = 0.7


def wrap(a):
    return (a + 180) % 360 - 180


def still_fn(site):
    """KISS odometry of the reference build: did the robot stay still (< 0.2 m, < 5 deg) from the query time until
    2 s after the first converged pose?  Production relocates / runs the 2D check only while standing still."""
    f = RN / "p0/ref" / site.replace("-static", "") / "odom.npz"
    if not f.exists():
        return lambda r: None
    o = np.load(f)
    t, O = o["t"], o["O"]
    t = t / 1e9 if t[0] > 1e15 else t

    def at(x):
        return O[min(int(np.searchsorted(t, x)), len(O) - 1)]

    def still(r):
        if r.get("t_first_s") is None:
            return None
        A, B = at(r["t"]), at(r["t"] + r["t_first_s"] + 2.0)
        d = float(np.linalg.norm(B[:2, 3] - A[:2, 3]))
        a = abs(math.degrees(math.atan2(B[1, 0], B[0, 0]) - math.atan2(A[1, 0], A[0, 0]))) % 360
        return d < 0.2 and min(a, 360 - a) < 5.0
    return still


def main():
    qa = {}
    f = RN / "p5/r51/queryaudit.json"
    if f.exists():
        for x in json.load(open(f))["rows"]:
            if x["form"] == "L":
                qa[(x["set"], x["q"])] = x["ref_status"]
    out = {}
    for d in sorted(x for x in (RN / "p5/r53").glob("*/r53.jsonl") if "." not in x.parent.name):
        site = d.parent.name
        rows = [json.loads(x) for x in open(d)]
        P1 = {json.loads(x)["q"]: json.loads(x) for x in open(RN / "p0/m" / site / "rows_L.jsonl")}
        o = {}
        still = still_fn(site)
        # offline arms (phase-1 rows, no rerun)
        arms = Counter()
        for q, r in P1.items():
            r["site"] = site
            nat = (r.get("T1") or {}).get("native", {})
            arms["n"] += 1
            if nat.get("accept"):
                arms["T1_native_accept"] += 1
                b = nat.get("best")
                ref = E.ref_of(r)
                if b and E.perr(b, ref)[0] <= 0.5 and E.perr(b, ref)[1] <= 5:
                    arms["T1_native_agree"] += 1
            for k in ("T1", "U3"):
                p = E.pool(r, E.POOLS["U3"]) if k == "U3" else r.get("T1")
                j = E.judge(dict(r, **{k: p}), k, E.FROZEN_TAU) if p else None
                if j and j["acc3"]:
                    arms[f"{k}_3d_accept"] += 1
                    arms[f"{k}_3d_agree"] += bool(j["correct"])
        o["offline"] = dict(arms)
        for mode in sorted({r["mode"] for r in rows}):
            M = [r for r in rows if r["mode"] == mode]
            ran = [r for r in M if r.get("stage") == "ran" and r.get("pose")]
            clean = [r for r in ran if not r.get("load_contaminated")]

            def agree_pose(r):      # reference interpolated at the converged-pose time (None if no valid window)
                return None if not r.get("err") else (r["err"][0] <= 0.5 and r["err"][1] <= 5.0)

            def agree_q(r):         # the static query's own reference (robot assumed still until the pose)
                x, y, yw = r["pose"]
                xr, yr, ywr = r["ref2d"]
                return math.hypot(x - xr, y - yr) <= 0.5 and abs(wrap(yw - ywr)) <= 5.0

            mf = lambda r: bool(r.get("quality5")) and statistics.median(r["quality5"]) >= GOOD  # noqa: E731
            vP = lambda r: bool((r.get("prod2d_PFR") or {}).get("ok"))  # noqa: E731
            vX = lambda r: bool((r.get("prod2d_proxy") or {}).get("ok"))  # noqa: E731
            tr = [r for r in clean if mf(r) and vP(r)]
            o[mode] = {"queries": len(M), "seeded": sum(r.get("init") is not None for r in M),
                       "stage": dict(Counter(r.get("stage") for r in M)), "ran_clean": len(clean),
                       "load_contaminated": len(ran) - len(clean),
                       "agree_refq": sum(agree_q(r) for r in clean),
                       "agree_atpose": f"{sum(bool(agree_pose(r)) for r in clean)}/{sum(agree_pose(r) is not None for r in clean)}",
                       "agree_both_or_q_only": sum(agree_q(r) and agree_pose(r) is not False for r in clean), "mapfit_ok": sum(mf(r) for r in clean),
                       "verify_PFR_ok": sum(vP(r) for r in clean), "verify_proxy_ok": sum(vX(r) for r in clean),
                       "trusted": len(tr), "false_trust_refq": sum(not agree_q(r) for r in tr),
                       "false_trust_atpose": sum(agree_pose(r) is False for r in tr),
                       "verify_PFR_first_fail": dict(Counter((r.get("prod2d_PFR") or {}).get("why", "none")[:14]
                                                             for r in clean if not vP(r))),
                       "quality5_med_p50": round(statistics.median([statistics.median(r["quality5"]) for r in clean
                                                                    if r.get("quality5")]), 3) if clean else None,
                       "slice_blocked": sum(r.get("stage") == "blocked_slice" for r in M),
                       "slices_verified": sum(bool((r.get("slice") or {}).get("ok")) for r in M)}
            S = [r for r in clean if still(r)]
            trS = [r for r in S if mf(r) and vP(r)]
            o[mode]["STILL_until_pose"] = {"n": len(S), "moved": sum(still(r) is False for r in clean),
                                           "agree_refq": sum(agree_q(r) for r in S), "mapfit_ok": sum(mf(r) for r in S),
                                           "verify_PFR_ok": sum(vP(r) for r in S), "verify_proxy_ok": sum(vX(r) for r in S),
                                           "trusted": len(trS), "false_trust_refq": sum(not agree_q(r) for r in trS),
                                           "PFR_fit": sorted(round((r.get("prod2d_PFR") or {}).get("fit") or 0, 2) for r in S)}
            if site == "SD1203-POC-static":
                o[mode]["agree_by_refstatus"] = dict(Counter(f"{qa.get((site, r['q']))}:{agree_q(r)}" for r in clean))
        out[site] = o
    (RN / "p5/r53/summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
