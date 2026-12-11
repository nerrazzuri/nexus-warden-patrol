#!/usr/bin/env python3
"""3D-R01: compare a reproduction (u3_ref.py outputs) with the frozen expectation (fixture expected.jsonl).
Levels (prereg §1): MATCH (<= 0.05 m, <= 0.5 deg, |d inlier| <= 0.01, |d amb| <= 0.02 or both None, same research-gate
decision) / DRIFT (same decision, outside tolerance) / MISMATCH (decision differs). Units with a T5 timeout on either
side are reported separately (not in the main verdict).
Usage: u3_compare.py FIXTURE RUN_ROOT OUT.jsonl
"""
from __future__ import annotations

import json, math, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p0"))
import common as C  # noqa: E402

TAU, AMB = 0.7, 0.9


def acc(inl, amb):
    return inl is not None and inl >= TAU and (amb is None or amb <= AMB)


def main():
    fx, root, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    res = []
    for e in map(json.loads, open(fx / "expected.jsonl")):
        got = {(r["form"], r["q"]): r for r in map(json.loads, open(root / e["unit"] / "u3.jsonl"))}
        g = got[(e["form"], e["q"])]
        gp = g["pooled"] or {}
        t5n = (g["members"]["T5"].get("native") or {})
        t5to = bool(e["t5_timeout"] or t5n.get("timeout"))
        r = {"unit": e["unit"], "form": e["form"], "orig_q": e["orig_q"], "wrong_map": e["wrong_map"], "t5_timeout_hist": e["t5_timeout"],
             "t5_timeout_rep": bool(t5n.get("timeout")), "split": "t5_timeout" if t5to else "main"}
        if e["best"] is None or not gp:
            r.update(level="MATCH" if (e["best"] is None and not gp) else "MISMATCH", note="no pooled solution")
        else:
            d = math.hypot(gp["best"][0] - e["best"][0], gp["best"][1] - e["best"][1])
            a = abs(C.wrap(gp["best"][2] - e["best"][2]))
            di = abs(gp["inlier"] - e["inlier"])
            da = 0.0 if (gp["amb"] is None and e["amb"] is None) else (abs(gp["amb"] - e["amb"]) if (gp["amb"] is not None and e["amb"] is not None) else math.inf)
            same = acc(e["inlier"], e["amb"]) == acc(gp["inlier"], gp["amb"])
            tight = d <= 0.05 and a <= 0.5 and di <= 0.01 and da <= 0.02
            r.update(d_m=round(d, 3), d_deg=round(a, 2), d_inlier=round(di, 3), d_amb=None if math.isinf(da) else round(da, 3),
                     hist_accept=acc(e["inlier"], e["amb"]), rep_accept=acc(gp["inlier"], gp["amb"]),
                     level="MATCH" if (same and tight) else ("DRIFT" if same else "MISMATCH"),
                     member_diff={k: [e["members"][k]["inlier"], g["members"][k]["inlier"]] for k in ("T1", "T3", "T5")})
        res.append(r)
    with out.open("w") as f:
        for r in res:
            f.write(json.dumps(r) + "\n")
    from collections import Counter
    print(json.dumps({s: dict(Counter(r["level"] for r in res if r["split"] == s)) for s in ("main", "t5_timeout")}))


if __name__ == "__main__":
    main()
