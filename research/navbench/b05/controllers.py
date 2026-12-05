#!/usr/bin/env python3
"""E-B05-CTRL-01: generate Nav2 params variants that swap the local controller (research only).

Production BT: FollowPath (MPPI) -> fallback RPP; the agent sends route-checked paths with controller_id
FollowTight (MPPI, tighter). A "pure" variant puts the SAME candidate under all three ids, so every goal
and every fallback uses it. Everything else (costmaps, planner, BT, footprint, limits) is production.
Limits are aligned to production MPPI: vx <= 1.0, reverse <= 0.3, wz <= 1.0.
"""
from __future__ import annotations

import argparse, copy, json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
IDS = ("FollowPath", "RPP", "FollowTight")

DWB = {
    "plugin": "dwb_core::DWBLocalPlanner",
    "debug_trajectory_details": False,
    "min_vel_x": -0.3, "min_vel_y": 0.0, "max_vel_x": 1.0, "max_vel_y": 0.0, "max_vel_theta": 1.0,
    "min_speed_xy": 0.0, "max_speed_xy": 1.0, "min_speed_theta": 0.0,
    "acc_lim_x": 1.5, "acc_lim_y": 0.0, "acc_lim_theta": 2.0,
    "decel_lim_x": -1.5, "decel_lim_y": 0.0, "decel_lim_theta": -2.0,
    "vx_samples": 20, "vy_samples": 1, "vtheta_samples": 20, "sim_time": 1.7,
    "linear_granularity": 0.05, "angular_granularity": 0.025, "transform_tolerance": 0.5,
    "xy_goal_tolerance": 0.2, "trans_stopped_velocity": 0.05, "short_circuit_trajectory_evaluation": True,
    "stateful": True,
    "critics": ["RotateToGoal", "Oscillation", "BaseObstacle", "GoalAlign", "PathAlign", "PathDist", "GoalDist"],
    "BaseObstacle.scale": 0.02, "PathAlign.scale": 32.0, "PathAlign.forward_point_distance": 0.1,
    "GoalAlign.scale": 24.0, "GoalAlign.forward_point_distance": 0.1, "PathDist.scale": 32.0,
    "GoalDist.scale": 24.0, "RotateToGoal.scale": 32.0, "RotateToGoal.slowing_factor": 5.0,
    "RotateToGoal.lookahead_time": -1.0,
}

GRACEFUL = {
    "plugin": "nav2_graceful_controller::GracefulController",
    "transform_tolerance": 0.5, "motion_target_dist": 0.6, "initial_rotation": True,
    "initial_rotation_min_angle": 0.75, "final_rotation": True, "allow_backward": False,
    "k_phi": 2.0, "k_delta": 1.0, "beta": 0.4, "lambda": 2.0, "v_linear_min": 0.15, "v_linear_max": 1.0,
    "v_angular_max": 1.0, "v_angular_min_in_place": 0.25, "slowdown_radius": 1.5,
}


def variants(cs):
    mppi, rpp, tight = cs["FollowPath"], cs["RPP"], cs["FollowTight"]
    shim = {"plugin": "nav2_rotation_shim_controller::RotationShimController",
            "primary_controller": "nav2_regulated_pure_pursuit_controller::RegulatedPurePursuitController",
            "angular_dist_threshold": 0.785, "forward_sampling_distance": 0.5,
            "rotate_to_heading_angular_vel": 0.6, "max_angular_accel": 2.0, "simulate_ahead_time": 1.0,
            **{k: v for k, v in rpp.items() if k != "plugin"}}
    shim["use_rotate_to_heading"] = False                   # the shim does the rotation
    return {
        "prod": None,
        "mppi": {"FollowPath": mppi, "RPP": mppi, "FollowTight": tight},
        "rpp": {i: rpp for i in IDS},
        "dwb": {i: DWB for i in IDS},
        "shim_rpp": {i: shim for i in IDS},
        "graceful": {i: GRACEFUL for i in IDS},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, default=ROOT / "deploy" / "nav2" / "params.yaml")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    base = yaml.safe_load(a.src.read_text())
    cs = base["controller_server"]["ros__parameters"]
    a.out.mkdir(parents=True, exist_ok=True)
    made = {}
    for name, swap in variants(cs).items():
        p = copy.deepcopy(base)
        if swap:
            pc = p["controller_server"]["ros__parameters"]
            for i, cfg in swap.items():
                pc[i] = copy.deepcopy(cfg)
        f = a.out / f"params-{name}.yaml"
        f.write_text(yaml.safe_dump(p, sort_keys=False, allow_unicode=True))
        made[name] = str(f)
    print(json.dumps(made, indent=1))


if __name__ == "__main__":
    main()
