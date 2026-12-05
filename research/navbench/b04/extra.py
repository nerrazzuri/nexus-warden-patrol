#!/usr/bin/env python3
"""E-B04-EXTRA (review §B04): extra path metrics and no-path reason classes, from existing B04 outputs
(results.jsonl + eval2/rows.jsonl + prep/queries.json). Offline re-analysis, no planner re-run.

Path metrics on the planner's raw path (not route_check's repaired path; NavFn/Theta* publish yaw 0 ->
reverse / switches / in-place turns not defined for them and reported as None):
  path_len_m, reverse_m, reverse_ratio, direction_switches, inplace_turns (heading change > 30 deg over
  < 0.05 m), max_curvature_1pm (heading change / arc over 0.3 m windows), min_clear_policy (from eval2).
No-path reason (planner returned no path):
  proven_unreachable  oracle: no path even with the relaxed POLICY footprint (label SHOULD_REJECT)
  not_found           oracle: path exists (SHOULD_PASS) but planner failed
  undetermined        oracle undecided
  and, orthogonal, agent_timeout = wall_s > PLAN_WAIT_S (3.0 s): the agent would log route_check_timeout and
  dispatch 'unchecked' -- the goal still goes to Nav2.
Invalid input (start/goal off map or in an obstacle) cannot occur here: B04 starts are chosen where the policy
footprint fits and goals on point-free cells; reported as 0 by construction, not measured.
"""
from __future__ import annotations

import argparse, json, math
from pathlib import Path

PLAN_WAIT_S = 3.0
VARIANTS = ("prod_lattice", "lattice_noreverse", "hybrid_reeds", "smac2d", "navfn_astar", "thetastar")
NO_YAW = {"navfn_astar", "thetastar", "smac2d"}


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def metrics(poses):
    L = rev = 0.0
    sw = turns = 0
    last_dir = None
    kmax = 0.0
    seg = []
    for p0, p1 in zip(poses, poses[1:]):
        d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        dyaw = abs(wrap(p1[2] - p0[2]))
        if d < 0.05 and dyaw > math.radians(30):
            turns += 1
        if d > 1e-3:
            fwd = math.cos(math.atan2(p1[1] - p0[1], p1[0] - p0[0]) - p0[2]) >= 0
            if not fwd:
                rev += d
            if last_dir is not None and fwd != last_dir:
                sw += 1
            last_dir = fwd
        L += d
        seg.append((d, p1[2]))
    # curvature over ~0.3 m windows
    acc, y0 = 0.0, poses[0][2]
    for d, y in seg:
        acc += d
        if acc >= 0.3:
            kmax = max(kmax, abs(wrap(y - y0)) / acc)
            acc, y0 = 0.0, y
    return {"path_len_m": round(L, 2), "reverse_m": round(rev, 2), "reverse_ratio": round(rev / L, 3) if L else 0.0,
            "direction_switches": sw, "inplace_turns": turns, "max_curvature_1pm": round(kmax, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--b04", type=Path, default=Path("runs/navigation-benchmark/b04"))
    ap.add_argument("--maps", default="SD1203,MALL3,OFFICE3,HALL-OUT,HALL-IN,PLAZA2")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    out = {"plan_wait_s": PLAN_WAIT_S, "maps": {}}
    for M in a.maps.split(","):
        d = a.b04 / M
        ev = d / "eval2" if (d / "eval2" / "rows.jsonl").exists() else d / "eval"
        rows = {(r["variant"], r["id"]): r for r in map(json.loads, (ev / "rows.jsonl").read_text().splitlines())}
        per = {}
        for V in VARIANTS:
            f = d / V / "results.jsonl"
            if not f.exists():
                continue
            acc = {"n": 0, "ok": 0, "nopath": {"proven_unreachable": 0, "not_found": 0, "undetermined": 0},
                   "nopath_agent_timeout": 0, "ok_agent_timeout": 0, "status": {}, "dispatch_unchecked_on_reject": 0,
                   "reject_n": 0, "m": []}
            for rec in map(json.loads, f.read_text().splitlines()):
                r = rows.get((V, rec["id"]))
                if r is None:
                    continue
                acc["n"] += 1
                acc["status"][rec.get("status")] = acc["status"].get(rec.get("status"), 0) + 1
                to = (rec.get("wall_s") or 0) > PLAN_WAIT_S
                if r["label"] == "SHOULD_REJECT":
                    acc["reject_n"] += 1
                    # production dispatch on a geometrically impossible goal: no path or timeout -> unchecked ->
                    # Nav2 gets the goal anyway (route_check rejection is the only refusal)
                    if (not r["planner_ok"]) or to:
                        acc["dispatch_unchecked_on_reject"] += 1
                if r["planner_ok"]:
                    acc["ok"] += 1
                    acc["ok_agent_timeout"] += int(to)
                    poses = rec.get("poses") or []
                    if len(poses) >= 2:
                        m = metrics(poses)
                        if V in NO_YAW:
                            m.update(reverse_m=None, reverse_ratio=None, direction_switches=None, inplace_turns=None)
                        m["min_clear_policy"] = r.get("min_clear_policy")
                        acc["m"].append(m)
                else:
                    cls = {"SHOULD_REJECT": "proven_unreachable", "SHOULD_PASS": "not_found"}.get(r["label"], "undetermined")
                    acc["nopath"][cls] += 1
                    acc["nopath_agent_timeout"] += int(to)
            ms = acc.pop("m")

            def q(k, fn=None):
                v = sorted(x[k] for x in ms if x[k] is not None)
                if not v:
                    return None
                return {"p50": v[len(v) // 2], "p95": v[min(len(v) - 1, int(0.95 * len(v)))], "max": v[-1],
                        "mean": round(sum(v) / len(v), 3)}
            acc["path_metrics"] = {k: q(k) for k in ("path_len_m", "reverse_m", "reverse_ratio", "direction_switches",
                                                     "inplace_turns", "max_curvature_1pm", "min_clear_policy")}
            acc["invalid_input"] = "0 by construction (not measured)"
            per[V] = acc
        out["maps"][M] = {"eval_dir": ev.name, **per}
        p = per.get("prod_lattice", {})
        print(M, "prod_lattice nopath", p.get("nopath"), "agent_timeout(nopath/ok)", p.get("nopath_agent_timeout"),
              p.get("ok_agent_timeout"), "reject->unchecked dispatch", p.get("dispatch_unchecked_on_reject"), "/", p.get("reject_n"))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
