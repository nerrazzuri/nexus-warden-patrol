#!/usr/bin/env python3
"""E-B06-ELEV-02 tables: per bag, per method, per kind: detected / uncertain / unknown / clear (counts over all range
bins 0.5-3.8 m; observations = evaluation frames x objects, NOT independent). Usage: summarize_elev2.py RUN_DIR..."""
import json, sys

METH = ["prod_frame", "prod_view", "emc_geom05", "emc_geom10", "emc_trav", "emc_trav_obs", "E05_geom10", "E05_trav"]
for d in sys.argv[1:]:
    e = json.load(open(f"{d}/elev.json"))
    print(f"\n### {d.split('/')[-1]}  path {e['path_len_m']} m, eval frames {e['eval_frames_moving']}, drift {e['pose_drift']}\n")
    kinds = list(e["states"]["prod_frame"])
    print("| 方法 | " + " | ".join(kinds) + " |")
    print("|---|" + "---|" * len(kinds))
    for m in METH:
        cells = []
        for k in kinds:
            bb = e["states"][m][k]
            n = sum(v["n"] for v in bb.values())
            if not n:
                cells.append("—")
                continue
            s = {x: sum(v[x] for v in bb.values()) for x in ("detected", "uncertain", "unknown", "clear")}
            cells.append(f"{s['detected']}/{n}" + (f" u{s['uncertain']}" if s["uncertain"] else "") + (f" k{s['unknown']}" if s["unknown"] else ""))
        print(f"| {m} | " + " | ".join(cells) + " |")
    print("\n1.0-2.0 m bin only (detected/n):", {m: {k: f"{e['states'][m][k]['1.0-2.0']['detected']}/{e['states'][m][k]['1.0-2.0']['n']}" for k in kinds} for m in ("prod_view", "emc_geom10", "emc_trav")})
    print("forward corridor (map A):", e["forward_corridor_map_A"])
    print("smear:", e["smear_new_cells_within_1p5m"], " time:", e["time_ms"])
