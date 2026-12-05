#!/usr/bin/env python3
"""E-P0-GLOC: per-site table at the FROZEN operating point + every 3D-gate false accept listed (for the write-up).
Usage: site_table.py P0_RUNS_DIR --out FILE.json SITE [SITE ...]
"""
import argparse, json
from pathlib import Path

import evaluate as E

SHOW = ("T1", "T3", "T5", "T6", "U3", "Uall")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("sites", nargs="+")
    a = ap.parse_args()
    out, fas = {}, []
    for site in a.sites:
        for form in ("S", "L"):
            f = a.runs / "m" / site / f"rows_{form}.jsonl"
            if not f.exists():
                continue
            R = []
            for x in open(f):
                r = json.loads(x); r["site"] = site
                for n, mem in E.POOLS.items():
                    p = E.pool(r, mem)
                    if p is not None:
                        r[n] = p
                R.append(r)
            o = {"n": len(R), "places": len({E.cell(r, site) for r in R}),
                 "prod2d_at_ref_ok": sum(bool(r["prod2d_at_ref"]["ok"]) for r in R),
                 "T1_native_accept": sum(bool(r.get("T1", {}).get("native", {}).get("accept")) for r in R)}
            for k in SHOW:
                J = [(r, E.judge(r, k, E.FROZEN_TAU)) for r in R if k in r]
                J = [(r, j) for r, j in J if j]
                o[k] = {"acc3_correct": sum(j["acc3"] and j["correct"] for _, j in J), "fa3": sum(j.get("fa3", False) for _, j in J),
                        "final_correct": sum(j["final"] and j["correct"] for _, j in J)}
                if k == "U3":
                    for r, j in J:
                        if j.get("fa3"):
                            d, ang = E.perr(r["U3"]["best"], E.ref_of(r))
                            fas.append({"site": site, "form": form, "q": r["q"], "err_m": round(d, 2), "err_deg": round(ang, 1),
                                        "inlier": r["U3"]["inlier"], "amb": r["U3"]["amb"],
                                        "ref_inlier": (r.get("ref3d") or {}).get("inlier"), "cat": E.probes(r)[2]})
            out[f"{site}/{form}"] = o
    res = {"tau": E.FROZEN_TAU, "amb_max": E.AMB, "sites": out, "U3_false_accepts": fas}
    a.out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
