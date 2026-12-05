#!/usr/bin/env python3
"""Print a compact table of B04 eval.json files."""
import json, sys
from pathlib import Path
keys = [("n","n"),("planner_ok","ok"),("system_accept","acc"),("route_check_refused","rc_ref"),("planner_no_path","nopath"),
        ("accepted_path_collides_physical","COLL_phys"),("accepted_path_collides_policy","coll_pol"),("accepted_start_turn_collides_physical","st_phys"),("heading_filled","hfill"),
        ("median_planning_time_s","t50"),("p95_planning_time_s","t95"),("median_detour_ratio","detour"),
        ("paths_with_reverse","w_rev"),("max_reverse_m","rev_max"),("paths_crossing_curb","curb")]
for f in sys.argv[1:]:
    d = json.loads(Path(f).read_text())
    print("==", f)
    print("variant            label         " + " ".join(f"{h:>8s}" for _, h in keys))
    for v, s in d["variants"].items():
        for lab, x in s.items():
            print(f"{v:18s} {lab:13s} " + " ".join(f"{str(x.get(k)):>8s}" for k, _ in keys))
