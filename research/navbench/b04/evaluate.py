#!/usr/bin/env python3
"""B04 step 3: score planner results against the independent oracle.

For each query and planner variant:
  planner_ok        planner returned a non-empty path
  system_accept     planner_ok AND production route_check.check_route(path) == ok  (what dispatch would accept;
                    NB: production treats 'no path' as 'unchecked' and STILL hands the goal to Nav2 -> reported
                    separately as unchecked_dispatch)
  path_collides_*   independent swept check of the returned path at physical / policy footprint (body+0.05 / +0.15)
  min_clear_*       min clearance of that path
Metrics per variant and label:
  SHOULD_PASS   -> success (system_accept), false reject
  SHOULD_REJECT -> correct reject, FALSE ACCEPT (hard: an accepted path that the oracle says cannot exist at policy level
                   or that collides at physical level)
  UNDETERMINED  -> reported, not scored
Plus path length, planning time, curb-crossing count. Research only.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path.insert(0, str(HERE.parents[1]))
for p in ("packages/contract/src", "packages/localizer/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / p))

from cspace_oracle import Grid, check_path  # noqa: E402

LEVELS = {"physical": (0.515, 0.29), "policy": (0.615, 0.39)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--map-dir", required=True, type=Path)
    ap.add_argument("--queries", required=True, type=Path)
    ap.add_argument("--results", required=True, type=Path, nargs="+", help="variant=path/results.jsonl")
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    from nexwar_localizer.nav2bridge import occupancy
    from nexwar_contract.planning.costmap import load_floor
    from nexwar_agent import route_check
    occ, res, origin = occupancy(a.map_dir, [])
    grid = Grid((occ == 100).T.copy(), float(res), np.array(origin, float))
    curb = (occ == 70).T
    free, wres, worigin = load_floor(a.map_dir)
    walls = (~np.asarray(free, dtype=bool), float(wres), (float(worigin[0]), float(worigin[1])))
    qs = {q["id"]: q for q in json.loads(a.queries.read_text())["queries"]}
    report = {"map_dir": str(a.map_dir), "n_queries": len(qs), "variants": {}}
    rows = []
    for spec in a.results:
        name, path = str(spec).split("=", 1)
        recs = [json.loads(ln) for ln in Path(path).read_text().splitlines() if ln.strip()]
        per = []
        for r in recs:
            q = qs[r["id"]]
            poses = r.get("poses") or []
            ok = r.get("status") == "succeeded" and len(poses) > 0
            row = {"variant": name, "id": r["id"], "label": q["label_policy"], "label_physical": q["label_physical"],
                   "status": r.get("status"), "planner_ok": ok, "planning_time_s": r.get("planning_time_s"),
                   "wall_s": r.get("wall_s")}
            if ok:
                # NavFn / Theta* publish yaw 0 on every interior pose: fill heading from the path tangent (the
                # controller would follow the tangent), keep the start yaw on pose 0 and the goal yaw on the last
                # pose, so route_check and the oracle see a realistic heading. Recorded as heading_filled.
                inner = [p[2] for p in poses[1:-1]]
                if len(inner) > 3 and sum(1 for y in inner if abs(y) < 1e-6) > 0.9 * len(inner):
                    filled = [list(poses[0])]
                    filled[0][2] = q["start"][2]
                    for k in range(1, len(poses) - 1):
                        pa, pb = poses[k - 1], poses[k + 1]
                        filled.append([poses[k][0], poses[k][1], math.atan2(pb[1] - pa[1], pb[0] - pa[0])])
                    filled.append(list(poses[-1]))
                    poses = filled
                    row["heading_filled"] = True
                rc = route_check.check_route(poses, *walls)
                row["route_check"] = rc.status if hasattr(rc, "status") else str(rc.ok)
                row["route_check_ok"] = bool(rc.ok)
                row["route_check_code"] = getattr(rc, "code", None)
                row["route_check_margin"] = round(float(rc.margin), 3) if getattr(rc, "margin", None) is not None else None
                # executed path: route_check's locally-searched path when it repaired the route (production sends it
                # as goal.path); otherwise the planner path (production hands the goal back to Nav2, which replans).
                row["route_repaired"] = bool(rc.ok and rc.path)
                raw_poses = poses
                if rc.ok and rc.path:
                    poses = [list(p) for p in rc.path]
                    cpr = check_path(grid, raw_poses, *LEVELS["policy"])
                    row["raw_planner_min_clear_policy"] = cpr["min_clearance_m"]
                # production route_check skips the first SKIP_START_M of the route (robot already stands there);
                # split oracle results into start zone (in-place turn at the start) and the rest of the route.
                cum, k0 = 0.0, len(poses) - 1
                for k in range(1, len(poses)):
                    cum += math.dist(poses[k - 1][:2], poses[k][:2])
                    if cum >= route_check.SKIP_START_M:
                        k0 = k
                        break
                for lvl, (hl, hw) in LEVELS.items():
                    cp = check_path(grid, poses, hl, hw)
                    row[f"collides_{lvl}_incl_start"] = cp["collisions"] > 0
                    cr = check_path(grid, poses[k0:], hl, hw) if len(poses) - k0 >= 2 else {"collisions": 0,
                                                                                             "min_clearance_m": None}
                    row[f"collides_{lvl}"] = cr["collisions"] > 0
                    row[f"min_clear_{lvl}"] = cr["min_clearance_m"]
                    row[f"start_zone_collides_{lvl}"] = row[f"collides_{lvl}_incl_start"] and not row[f"collides_{lvl}"]
                L = sum(math.dist(p[:2], q2[:2]) for p, q2 in zip(poses, poses[1:]))
                row["path_len_m"] = round(L, 2)
                row["detour_ratio"] = round(L / max(q["straight_m"], 1e-3), 2)
                ij = [(int((p[0] - origin[0]) / res), int((p[1] - origin[1]) / res)) for p in poses]
                row["curb_cells_on_path"] = int(sum(1 for i, j in ij if 0 <= i < curb.shape[0] and 0 <= j < curb.shape[1]
                                                    and curb[i, j]))
                # reversing segments (heading opposite to motion)
                rev, rev_m = 0, 0.0
                for p0, p1 in zip(poses, poses[1:]):
                    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                    if math.hypot(dx, dy) > 1e-3 and math.cos(math.atan2(dy, dx) - p0[2]) < -0.5:
                        rev += 1
                        rev_m += math.hypot(dx, dy)
                if row.get("heading_filled"):
                    rev, rev_m = 0, 0.0                      # tangent-filled headings: reverse not defined
                row["reverse_steps"] = rev
                row["reverse_m"] = round(rev_m, 2)
                # where does the policy-level footprint first touch (for diagnosing route_check disagreements)
                cpp = check_path(grid, poses, *LEVELS["policy"])
                row["policy_worst_pose"] = cpp["worst_pose"]
                row["dist_from_start_of_policy_worst"] = (round(math.dist(cpp["worst_pose"][:2], poses[0][:2]), 2)
                                                          if cpp["worst_pose"] else None)
            row["system_accept"] = bool(ok and row.get("route_check_ok"))
            # production dispatch: no path => 'unchecked' and goal still sent to Nav2 (nav2_nav.py:826-828)
            row["unchecked_dispatch"] = not ok
            per.append(row)
        rows += per
        summ = {}
        for lab in ("SHOULD_PASS", "SHOULD_REJECT", "UNDETERMINED"):
            sub = [r for r in per if r["label"] == lab]
            if not sub:
                continue
            acc = [r for r in sub if r["system_accept"]]
            s = {"n": len(sub), "planner_ok": sum(r["planner_ok"] for r in sub), "system_accept": len(acc),
                 "route_check_refused": sum(1 for r in sub if r["planner_ok"] and not r.get("route_check_ok")),
                 "planner_no_path": sum(1 for r in sub if not r["planner_ok"]),
                 "accepted_path_collides_physical": sum(1 for r in acc if r.get("collides_physical")),
                 "accepted_path_collides_policy": sum(1 for r in acc if r.get("collides_policy")),
                 "planner_path_collides_physical": sum(1 for r in sub if r.get("collides_physical")),
                 "accepted_start_turn_collides_physical": sum(1 for r in acc if r.get("start_zone_collides_physical")),
                 "accepted_start_turn_collides_policy": sum(1 for r in acc if r.get("start_zone_collides_policy")),
                 "heading_filled": sum(1 for r in sub if r.get("heading_filled")),
                 "median_planning_time_s": _med([r["planning_time_s"] for r in sub if r["planner_ok"]]),
                 "p95_planning_time_s": _pct([r["planning_time_s"] for r in sub if r["planner_ok"]], 95),
                 "median_detour_ratio": _med([r["detour_ratio"] for r in acc]),
                 "median_min_clear_physical": _med([r["min_clear_physical"] for r in acc]),
                 "paths_with_reverse": sum(1 for r in acc if r.get("reverse_steps", 0) > 0),
                 "median_reverse_m": _med([r.get("reverse_m") for r in acc]),
                 "max_reverse_m": max([r.get("reverse_m", 0) for r in acc], default=None),
                 "accepted_policy_collision_ids": [r["id"] for r in acc if r.get("collides_policy")],
                 "route_repaired": sum(1 for r in acc if r.get("route_repaired")),
                 "paths_crossing_curb": sum(1 for r in acc if r.get("curb_cells_on_path", 0) > 0)}
            summ[lab] = s
        report["variants"][name] = summ
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "eval.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
    with (a.out / "rows.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps(report["variants"], indent=1, ensure_ascii=False))
    return 0


def _med(v):
    v = [x for x in v if x is not None]
    return round(float(np.median(v)), 3) if v else None


def _pct(v, p):
    v = [x for x in v if x is not None]
    return round(float(np.percentile(v, p)), 3) if v else None


if __name__ == "__main__":
    raise SystemExit(main())
