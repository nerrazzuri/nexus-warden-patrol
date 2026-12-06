#!/usr/bin/env python3
"""List R64 INVALID runs (validity rule of prereg addendum B, as computed by r64_summary.py) as 'STEP ARM SCENARIO SEED'."""
import json, sys
from pathlib import Path
RD = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p6/r64")
for st in sys.argv[1:]:
    for j in json.load(open(RD / f"summary_{st}.json"))["runs"]:
        if j["invalid"]:
            print(st, j["arm"], j["scenario"], j["seed"])
