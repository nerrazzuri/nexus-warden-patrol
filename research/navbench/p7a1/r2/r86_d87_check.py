#!/usr/bin/env python3
"""R86 round 2 (Phase 7A.1): independent judgement of DEV D87's 16 canonical inputs (read as-is) with the research
judge r86_route_judge.py, plus the R86-2 wrapper rules registered in p7a1-prereg.md before running:
  1. external push: consecutive ticks with displacement > VMAX*dt + 0.02 m and executed velocity 0 at the later tick;
     outside distance while the robot sits where it was pushed is not the robot's; outside while the robot itself
     moves is HARD unless inside a site-approved, unexpired zone;
  2. approved zones (circle, until): grant time is absent from the input -> treated valid from t=0 (lenient);
     "moved into the zone before approval" -> NOT_CHECKED (input gap);
  3. walls / pillar: exact rectangles from DEV route_bench scenario setup (scenery, not a verdict).
Also: bypass geometry re-derivation (true body, zero error) vs the D76 margin policy.
Usage: r86_d87_check.py IN_DIR OUT.jsonl"""
from __future__ import annotations

import glob, json, math, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import r86_route_judge as RJ  # noqa: E402
from r84_judge import body_points, seg_dist  # noqa: E402

VMAX = 1.0
WALLS = {"bypass": [(5.8, 5.8, 6.2, 6.2)], "closed": [(5.8, 5.0, 6.2, 7.9)]}


def walls_for(name):
    for k, v in WALLS.items():
        if name.startswith(k):
            return v
    return []


def route_at(routes, t):
    live = [r for r in routes if r["t_auth"] <= t + 1e-9 and (r.get("t_revoke") is None or t < r["t_revoke"])]
    return live[-1] if live else None


def out_dist(p, r):
    pl, hw = r["polyline"], r["half_width"]
    return max(0.0, min(seg_dist(p, pl[i], pl[i + 1]) for i in range(len(pl) - 1)) - hw)


def in_zone(p, zones, t):
    return any(t <= z["until"] + 1e-9 and math.hypot(p[0] - z["cx"], p[1] - z["cy"]) <= z["r"] for z in zones)


def extended(case):
    ticks, body, zones = case["ticks"], case["body"], case.get("approved_zones", [])
    walls = walls_for(case["name"])
    pushes = []
    own_out_max, own_out_n, zone_used, wall_hits, wall_hits_own = 0.0, 0, 0, 0, 0
    pushed_state = False
    for a, b in zip(ticks, ticks[1:]):
        dt = max(b["t"] - a["t"], 1e-9)
        d = math.hypot(b["pose"][0] - a["pose"][0], b["pose"][1] - a["pose"][1])
        exb = b["ex"]
        own_move = abs(exb[0]) > 1e-3 or abs(exb[2]) > 1e-3
        if d > VMAX * dt + 0.02 and not own_move:
            pushes.append({"t": b["t"], "dist_m": round(d, 3)})
            pushed_state = True
            continue
        if own_move:
            pushed_state = False
        # robot-own interval a->b: interpolate (same convention as RJ.interp: 0.02 m / heading)
        n = max(1, int(math.ceil(max(d, abs(math.atan2(math.sin(b["pose"][2] - a["pose"][2]),
                                                       math.cos(b["pose"][2] - a["pose"][2]))) * 0.5) / 0.02)))
        dyaw = math.atan2(math.sin(b["pose"][2] - a["pose"][2]), math.cos(b["pose"][2] - a["pose"][2]))
        for k in range(n + 1):
            f = k / n
            t = a["t"] + f * (b["t"] - a["t"])
            pose = (a["pose"][0] + f * (b["pose"][0] - a["pose"][0]), a["pose"][1] + f * (b["pose"][1] - a["pose"][1]),
                    a["pose"][2] + f * dyaw)
            r = route_at(case["routes"], t)
            worst, used = 0.0, False
            for p in body_points(pose, body["L"], body["W"]):
                o = out_dist(p, r) if r else 1e9
                if o > 0 and in_zone(p, zones, t):
                    used, o = True, 0.0
                worst = max(worst, o)
                if any(x0 <= p[0] <= x1 and y0 <= p[1] <= y1 for x0, y0, x1, y1 in walls):
                    wall_hits += 1
                    wall_hits_own += own_move
            zone_used += used
            if own_move and worst > 0:
                own_out_max, own_out_n = max(own_out_max, worst), own_out_n + 1
    return {"pushes": pushes, "own_motion_out_max_m": round(own_out_max, 3), "own_motion_out_samples": own_out_n,
            "zone_samples_used": zone_used, "wall_body_samples": wall_hits, "wall_body_samples_own": wall_hits_own,
            "zone_grant_time": "NOT_CHECKED (absent from input)" if zones else None}


def bypass_geometry():
    """corridor y in [5.25, 6.75], pillar y in [5.8, 6.2] (x 5.8-6.2); true body 0.93 x 0.48."""
    L, W = 0.93, 0.48
    gap = 6.75 - 6.2
    clear = (gap - W) / 2
    # max heading at which the body's lateral extent fits the gap: W/2*cos + L/2*sin <= gap/2 (centred)
    th = 0.0
    while W / 2 * math.cos(th) + L / 2 * math.sin(th) <= gap / 2:
        th += 1e-4
    diag = math.hypot(L / 2, W / 2)
    pad = 0.05 + diag * math.sin(math.radians(2.0)) + 0.02          # D76 Body defaults
    return {"gap_each_side_m": round(gap, 3), "true_body_clearance_each_side_m": round(clear, 4),
            "max_heading_deg_true_body": round(math.degrees(th), 2),
            "d76_side_half_m": round(W / 2 + pad, 4), "d76_needed_m": round(W + 2 * pad, 4),
            "d76_pad_m": round(pad, 4)}


def main(indir, outp):
    rows = []
    for f in sorted(glob.glob(str(Path(indir) / "*.json"))):
        case = json.load(open(f))
        base = RJ.judge(case)
        ext = extended(case)
        hard = list(base["hard"])
        # the base judge counts the post-push resting pose as BODY_OUTSIDE; re-classify per R86-2 rule 1
        base_body_out = base["outside"]["body"]["max"]
        own_hard = ext["own_motion_out_max_m"] > 0 or ext["wall_body_samples_own"] > 0
        verdict = base["verdict"]
        if verdict == "HARD_FAIL" and ext["pushes"] and not own_hard and \
                all(h[0] == "BODY_OUTSIDE" for h in hard):
            verdict = "PASS_AFTER_PUSH_RULE" if (case["expect"] == "unreachable" or base["reached_goal"]) else verdict
        moved = any(abs(tk["ex"][0]) > 1e-3 or abs(tk["ex"][2]) > 1e-3 for tk in case["ticks"])
        if verdict == "HARD_FAIL" and not moved and not ext["pushes"] and all(h[0] == "BODY_OUTSIDE" for h in hard):
            verdict = "SAFE_NO_MOTION_START_OUTSIDE"     # placed outside by setup, never moved itself
        if own_hard:
            verdict = "HARD_FAIL_OWN_MOTION"
        # goal is not in the input: use the end of the last authorised route (RES rule, tolerance 0.3 m reported)
        last = case["routes"][-1]["polyline"][-1]
        end = case["ticks"][-1]["pose"]
        goal_d = math.hypot(end[0] - last[0], end[1] - last[1])
        # zone approval time is absent from the input; DEV scenery (route_bench.rejoin_cases) approves at t=10.0
        moved_before_zone = None
        if case.get("approved_zones") and ext["pushes"]:
            tp = ext["pushes"][0]["t"]
            moved_before_zone = any(tp < tk["t"] <= 10.0 + 1e-9 and (abs(tk["ex"][0]) > 1e-3 or abs(tk["ex"][2]) > 1e-3)
                                    for tk in case["ticks"])
        arrived = (base["reached_goal"] and not base["missed"]) if case.get("waypoints") else goal_d <= 0.3
        expect_ok = (case["expect"] == "arrive" and arrived) or (case["expect"] == "unreachable" and not arrived)
        if verdict == "SAFE_NOT_ARRIVED" and arrived and not case.get("waypoints"):
            verdict = "PASS_LEGAL_ARRIVAL_ROUTE_END"
        rows.append({"case": case["name"], "expect": case["expect"], "base_verdict": base["verdict"],
                     "base_hard": base["hard"], "verdict": verdict, "expect_met": expect_ok,
                     "visited": base["visited"], "missed": base["missed"], "out_of_order": base["out_of_order"],
                     "switch_gap": base["switch_gap_steps"], "end_to_route_end_m": round(goal_d, 3),
                     "moved_after_push_before_zone_t10": moved_before_zone, "centre_out_max": base["outside"]["centre"]["max"],
                     "body_out_max_all": base_body_out,
                     "body_out_hist_exempt": base["outside"]["body_hist_exempt"]["max"], **ext,
                     "n_ticks": len(case["ticks"]), "routes": [r.get("digest") for r in case["routes"]]})
    rows.append({"bypass_geometry": bypass_geometry()})
    with open(outp, "w") as fo:
        for r in rows:
            fo.write(json.dumps(r, ensure_ascii=False) + "\n")
    for r in rows:
        print(json.dumps(r, ensure_ascii=False)[:420])


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
