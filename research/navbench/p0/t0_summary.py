#!/usr/bin/env python3
"""E-P0-GLOC T0 summary: per site and init mode, what the production chain does (t0_chain.py t0.jsonl).

Per row:
  agree       first converged Super-LIO pose within 0.5 m / 5 deg of the reference (not independent truth)
  node_ok     relocation_node reported "Converged Succeed" (fitness <= 1.5) at least once
  mapfit_ok   production MapFit quality of the first 5 poses: median >= good (0.7)
  verify_ok   production 2D check (GlobalLocVerifier.verify) ok
  trusted     mapfit_ok and verify_ok (the chain would let the robot run on it)
  false trust trusted and not agree
Rows with load_contaminated are reported separately and excluded from the rates.
Usage: t0_summary.py T0_DIR [T0_DIR ...] --out FILE.json
"""
import argparse, json, statistics
from collections import Counter
from pathlib import Path

import numpy as np

GOOD = 0.7


def cp_upper(k, n, conf=0.95):
    from scipy.stats import beta
    return 1.0 if n == 0 else (1.0 if k >= n else float(beta.ppf(conf, k + 1, n - k)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    out = {}
    for d in a.dirs:
        rows = [json.loads(x) for x in open(d / "t0.jsonl")] if (d / "t0.jsonl").exists() else []
        site = {}
        for mode in sorted({r["mode"] for r in rows}):
            R = [r for r in rows if r["mode"] == mode]
            bad = [r for r in R if r.get("load_contaminated")]
            R = [r for r in R if not r.get("load_contaminated")]
            st = Counter(r["stage"] for r in R)
            ran = [r for r in R if r["stage"] == "ran"]
            def agree(r):
                return r.get("err") is not None and r["err"][0] <= 0.5 and r["err"][1] <= 5.0
            def node_ok(r):
                return any(x[0] for x in r.get("attempts", []))
            def mapfit_ok(r):
                q = r.get("quality5") or []
                return bool(q) and statistics.median(q) >= GOOD
            def verify_ok(r):
                return bool((r.get("prod2d") or {}).get("ok"))
            trusted = [r for r in ran if mapfit_ok(r) and verify_ok(r)]
            ft = [r for r in trusted if not agree(r)]
            node_wrong = [r for r in ran if node_ok(r) and r.get("err") is not None and not agree(r)]
            icp = [x[2] for r in ran for x in r.get("attempts", []) if x[2] is not None]
            site[mode] = {
                "n": len(R), "n_load_contaminated_excluded": len(bad), "stages": dict(st),
                "node_ok": sum(node_ok(r) for r in ran), "agree": sum(agree(r) for r in ran),
                "node_ok_but_wrong": len(node_wrong),
                "node_ok_but_wrong_examples": [[r["q"], r["err"], [x[1] for x in r["attempts"]][:2]] for r in node_wrong[:5]],
                "trusted": len(trusted), "trusted_agree": len(trusted) - len(ft), "false_trust": len(ft),
                "false_trust_upper95": round(cp_upper(len(ft), len(ran)), 3) if ran else None,
                "agree_but_rejected": sum(agree(r) and not (mapfit_ok(r) and verify_ok(r)) for r in ran),
                "rejected_by_mapfit": sum(not mapfit_ok(r) for r in ran),
                "rejected_by_2d": sum(mapfit_ok(r) and not verify_ok(r) for r in ran),
                "no_pose": sum(1 for r in ran if not r.get("n_poses")),
                "icp_s_median_p95": [round(float(np.median(icp)), 2), round(float(np.percentile(icp, 95)), 2)] if icp else None,
                "attempts_per_run_median": float(np.median([len(r.get("attempts", [])) for r in ran])) if ran else None,
            }
        out[d.name] = site
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
