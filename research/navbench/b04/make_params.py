#!/usr/bin/env python3
"""Derive planner-only params from production deploy/nav2/params.yaml. Variant = production planner block
unchanged, or a candidate planner plugin. Changes vs production are listed in the output file header (_navbench)."""
import argparse
import copy
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]

VARIANTS = {
    "prod_lattice": None,                         # production block as-is
    "lattice_noreverse": {"allow_reverse_expansion": False},
    "hybrid_reeds": {"plugin": "nav2_smac_planner/SmacPlannerHybrid", "motion_model_for_search": "REEDS_SHEPP",
                     "minimum_turning_radius": 0.5, "angle_quantization_bins": 72, "tolerance": 0.25,
                     "allow_unknown": False, "max_planning_time": 5.0, "cost_penalty": 2.0, "reverse_penalty": 2.0,
                     "change_penalty": 0.0, "non_straight_penalty": 1.2, "analytic_expansion_ratio": 3.5,
                     "analytic_expansion_max_length": 3.0, "smooth_path": True},
    "smac2d": {"plugin": "nav2_smac_planner/SmacPlanner2D", "tolerance": 0.25, "allow_unknown": False,
               "max_planning_time": 5.0, "cost_travel_multiplier": 2.0, "use_final_approach_orientation": False},
    "navfn_astar": {"plugin": "nav2_navfn_planner/NavfnPlanner", "use_astar": True, "allow_unknown": False,
                    "tolerance": 0.25},
    "thetastar": {"plugin": "nav2_theta_star_planner/ThetaStarPlanner", "how_many_corners": 8,
                  "w_euc_cost": 1.0, "w_traversal_cost": 2.0, "allow_unknown": False},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", required=True, choices=sorted(VARIANTS))
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    src = yaml.safe_load((ROOT / "deploy/nav2/params.yaml").read_text())
    ps = copy.deepcopy(src["planner_server"])
    gc = copy.deepcopy(src["global_costmap"])
    changes = ["use_sim_time false (no /clock offline)",
               "global_costmap: obstacle_layer removed (no live perception offline; static map only)"]
    ps["ros__parameters"]["use_sim_time"] = False
    gp = gc["global_costmap"]["ros__parameters"]
    gp["use_sim_time"] = False
    gp["plugins"] = [p for p in gp["plugins"] if p != "obstacle_layer"]
    gp.pop("obstacle_layer", None)
    v = VARIANTS[a.variant]
    if v is not None:
        base = ps["ros__parameters"]["GridBased"]
        if "plugin" in v:
            ps["ros__parameters"]["GridBased"] = dict(v)
            changes.append(f"GridBased replaced by {v['plugin']} with {json.dumps(v)}")
        else:
            base.update(v)
            changes.append(f"GridBased overrides {json.dumps(v)}")
    out = {"planner_server": ps, "global_costmap": gc}
    a.out.write_text("# _navbench derived params, research only. Changes vs deploy/nav2/params.yaml:\n# - "
                     + "\n# - ".join(changes) + "\n" + yaml.safe_dump(out, sort_keys=False))
    print("\n".join(changes))


if __name__ == "__main__":
    main()
