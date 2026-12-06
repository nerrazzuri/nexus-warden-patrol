#!/usr/bin/env python3
"""R51: re-judge every phase-1 POC query (4 sets x S/L) against the PRODUCTION pose (site DB pose_track, same map or
carried over with T_03<-02), not against the research reference. Production = another localiser, NOT truth; the
verdict level is 'agrees / disagrees with two independent sources'. Frozen U3 (tau 0.7, amb 0.9) unchanged.
Per query: reference status vs production (agree <= 1 m / wrong > 2 m / unchecked), U3 verdict vs reference (phase 1)
and vs production; whether the production-consistent pose was in the U3 pooled solutions and at which rank.
Usage: r51_queryaudit.py --out DIR
"""
from __future__ import annotations

import argparse, json, math, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "p0"))
sys.path.insert(0, str(HERE.parent))
import evaluate as E  # noqa: E402
import r51_cases  # noqa: E402
import r51_refaudit as RA  # noqa: E402

P0 = RA.P0
SETS = {"SD1203-POC": "SD1203-POC", "SD1203-POC-static": "SD1203-POC", "SD1203-POC-amb": "SD1203-POC",
        "SD1203-POC-vs1202": "SD1203-POC-vs1202"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    pt, mv, lost = RA.poc_prod()
    mv = np.array(mv)
    T32, _ = r51_cases.T_rel_02_to_03()
    notlost = ~np.array([any(s <= t <= e for s, e in lost) for t in pt[:, 0]])
    out, summ = [], {}
    for qs, refsite in SETS.items():
        od = np.load(P0 / "ref" / refsite / "odom.npz")
        T, O = od["t"] / 1e9, od["O"]
        jk = np.array([k for k, _, _ in RA.jumps(T, O)], int)
        own = RA.POC_MAP[refsite]
        for form in ("S", "L"):
            f = P0 / "m" / qs / f"rows_{form}.jsonl"
            if not f.exists():
                continue
            for x in open(f):
                r = json.loads(x)
                meta = r
                t = r.get("t")
                ok = notlost & (np.abs(pt[:, 0] - t) <= RA.PT_S)
                prod = None
                if ok.any():
                    k = np.where(ok)[0][np.argmin(np.abs(pt[ok, 0] - t))]
                    ka, kb = sorted([int(np.argmin(abs(T - pt[k, 0]))), int(np.argmin(abs(T - t)))])
                    if not (len(jk) and np.any((jk >= ka) & (jk < kb))) and np.linalg.norm(O[kb, :2, 3] - O[ka, :2, 3]) < 0.3:
                        xy = np.array([pt[k, 1], pt[k, 2], 0.0, 1.0])
                        if mv[k] != own:  # bring production into this reference's map frame
                            M = np.linalg.inv(T32) if own == RA.POC_MAP["SD1203-POC-vs1202"] else T32
                            xy = M @ xy
                        prod = (float(xy[0]), float(xy[1]), str(mv[k]) != own)
                ref = E.ref_of(r)
                p = E.pool(r, E.POOLS["U3"])
                j = E.judge(dict(r, U3=p), "U3", E.FROZEN_TAU) if p else None
                row = {"set": qs, "form": form, "q": r["q"], "t_s": round(t - RA.BAG0 if hasattr(RA, "BAG0") else t - 1796280836.0, 1),
                       "ref": [round(v, 2) for v in ref]}
                if prod:
                    row["prod"] = [round(prod[0], 2), round(prod[1], 2)]
                    row["prod_xmap"] = prod[2]
                    dref = math.hypot(ref[0] - prod[0], ref[1] - prod[1])
                    row["ref_vs_prod_m"] = round(dref, 2)
                    row["ref_status"] = "agree" if dref <= 1.0 else ("wrong" if dref > 2.0 else "grey")
                else:
                    row["ref_status"] = "unchecked"
                if p and p.get("best"):
                    b = p["best"]
                    row["u3_best"] = b
                    row["u3_accept"] = bool(j and j["acc3"])
                    row["u3_vs_ref"] = "correct" if j and j["correct"] else ("fa_far" if j and j.get("fa3_far") else
                                                                              "fa_local" if j and j.get("fa3_local") else "other")
                    if prod:
                        d = math.hypot(b[0] - prod[0], b[1] - prod[1])
                        row["u3_vs_prod_m"] = round(d, 2)
                        sols = p.get("sols") or []
                        rk = [i for i, s in enumerate(sols) if math.hypot(s[1] - prod[0], s[2] - prod[1]) <= 1.0]
                        row["prod_in_pool_rank"] = rk[0] if rk else None
                out.append(row)
    for qs in SETS:
        for form in ("S", "L"):
            R = [x for x in out if x["set"] == qs and x["form"] == form]
            if not R:
                continue
            acc = [x for x in R if x.get("u3_accept")]
            chk = [x for x in acc if "u3_vs_prod_m" in x]
            summ[f"{qs}/{form}"] = {
                "n": len(R), "ref_status": {s: sum(x["ref_status"] == s for x in R) for s in ("agree", "grey", "wrong", "unchecked")},
                "u3_accept": len(acc), "accept_prod_checked": len(chk),
                "accept_vs_prod_le1m": sum(x["u3_vs_prod_m"] <= 1 for x in chk),
                "accept_vs_prod_gt2m": sum(x["u3_vs_prod_m"] > 2 for x in chk),
                "phase1_fa_vs_ref": [[x["q"], x["u3_vs_ref"], x.get("u3_vs_prod_m"), x["ref_status"]] for x in acc if x["u3_vs_ref"].startswith("fa")],
                "new_fa_vs_prod": [[x["q"], x["u3_vs_ref"], x["u3_vs_prod_m"], x["ref_status"], x.get("prod_in_pool_rank")]
                                   for x in chk if x["u3_vs_prod_m"] > 2]}
    (a.out / "queryaudit.json").write_text(json.dumps({"summary": summ, "rows": out}, ensure_ascii=False, indent=1))
    print(json.dumps(summ, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
