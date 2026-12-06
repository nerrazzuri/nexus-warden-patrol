#!/usr/bin/env python3
"""R58 summary: per method x object kind, all distance bins pooled: detected / uncertain / unknown / clear (n obs;
observations = eval frames x objects, NOT independent). Usage: r58_summary.py DIR [DIR ...]"""
import json, sys
from pathlib import Path

METH = ("prod_frame", "prod_view", "emc_geom05", "emc_geom10", "emc_trav", "emc_trav_obs", "E05_geom10")
for d in sys.argv[1:]:
    e = json.load(open(Path(d) / "elev.json"))
    print("==", d, "eval frames", e["eval_frames_moving"], "path m", e["path_len_m"], "objects", len(e["objects"]))
    kinds = list(next(iter(e["states"].values())))
    print("| method | " + " | ".join(kinds) + " |")
    for m in METH:
        if m not in e["states"]:
            continue
        cells = []
        for k in kinds:
            b = e["states"][m].get(k, {})
            n = sum(v["n"] for v in b.values())
            det = sum(v["detected"] for v in b.values())
            unc = sum(v["uncertain"] for v in b.values())
            unk = sum(v["unknown"] for v in b.values())
            cells.append(f"{det}/{n}" + (f" (u{unc})" if unc else "") + (f" (?{unk})" if unk else ""))
        print(f"| {m} | " + " | ".join(cells) + " |")
