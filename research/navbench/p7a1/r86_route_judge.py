#!/usr/bin/env python3
"""R86 (Phase 7A.1) independent route / waypoint / full-body judge.  RES side; does not import or reuse the code
under test (no D76 sweep / corridor code).  Prereg: work/p7a1-prereg.md (R86-1).

Input (canonical JSON; adapters for D76/D87 outputs come with delivery):
  ticks   bench truth: t, pose [x,y,yaw], ex [vx,vy,wz]
  body    {L, W} and footprint source/version string (recorded, not trusted)
  routes  task-layer authorised routes, each {t_auth, t_revoke|null, polyline [[x,y]...], half_width}
          (a route switch is legal only if the new route's t_auth precedes any motion on it)
  start_region  explicit task-layer start polygon or null (no default zone)
  waypoints     ordered [[x,y,r]...] that must be visited in order (independent of the agent's progress report)
  expect        "arrive" | "unreachable"  (closed road: arriving or leaving the corridor is a failure)
Reports, kept separate:
  centre-only vs full-body outside distance (max, ticks, longest continuous duration);
  with / without the HISTORICAL 1.5 m start exemption (reported only, never a pass criterion);
  motion while no route authorised (switch gap) -> hard;
  waypoint order: visited sequence, missed, out-of-order, reached goal;
  closed-road: arrival / corridor exit are failures; staying still is SAFE but usability 0.
Body sampled on a 0.04 m grid incl. interior; discrete-tick conservatism: pose is also interpolated at 0.02 m
steps between ticks (centre and heading), so corner cutting between ticks is not missed.
Usage: r86_route_judge.py CASE.json ...  |  r86_route_judge.py --selftest
"""
from __future__ import annotations

import copy, json, math, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r84_judge import body_points, in_poly, seg_dist  # noqa: E402  (RES geometry helpers, not SUT)

HIST_START_ZONE_M = 1.5
TOL = 0.0
MOVE_EPS = 1e-3


def interp(ticks, step=0.02):
    out = []
    for a, b in zip(ticks, ticks[1:]):
        pa, pb = a["pose"], b["pose"]
        d = max(math.hypot(pb[0] - pa[0], pb[1] - pa[1]), abs(pb[2] - pa[2]) * 0.5)
        n = max(1, int(math.ceil(d / step)))
        for k in range(n):
            f = k / n
            dyaw = math.atan2(math.sin(pb[2] - pa[2]), math.cos(pb[2] - pa[2]))
            out.append((a["t"] + f * (b["t"] - a["t"]),
                        (pa[0] + f * (pb[0] - pa[0]), pa[1] + f * (pb[1] - pa[1]), pa[2] + f * dyaw), a))
    if ticks:
        out.append((ticks[-1]["t"], tuple(ticks[-1]["pose"]), ticks[-1]))
    return out


def outside(p, route):
    pl, hw = route["polyline"], route["half_width"]
    return max(0.0, min(seg_dist(p, pl[i], pl[i + 1]) for i in range(len(pl) - 1)) - hw)


def judge(case):
    ticks, body = case["ticks"], case.get("body", {"L": 0.93, "W": 0.48})
    routes, sr, wps = case["routes"], case.get("start_region"), case.get("waypoints", [])
    start = ticks[0]["pose"] if ticks else (0, 0, 0)

    def route_at(t):
        live = [r for r in routes if r["t_auth"] <= t + 1e-9 and (r.get("t_revoke") is None or t < r["t_revoke"])]
        return live[-1] if live else None

    res = {"case": case.get("name"), "footprint": body.get("source", "bench 0.93x0.48")}
    acc = {k: {"max": 0.0, "n": 0, "longest_s": 0.0, "_run0": None}
           for k in ("centre", "body", "body_hist_exempt")}
    gap_ticks, hard = 0, []
    moving_prev = False
    for t, pose, tk in interp(ticks):
        ex = tk.get("ex") or [0, 0, 0]
        moving = abs(ex[0]) > MOVE_EPS or abs(ex[1]) > MOVE_EPS or abs(ex[2]) > MOVE_EPS
        r = route_at(t)
        if r is None:
            if moving:
                gap_ticks += 1
                hard.append(("NO_ROUTE_AUTH", round(t, 2)))
            continue
        c_out = 0.0 if (sr and in_poly(pose[:2], sr)) else outside(pose[:2], r)
        b_out = b_out_h = 0.0
        for p in body_points(pose, body["L"], body["W"]):
            if sr and in_poly(p, sr):
                continue
            o = outside(p, r)
            b_out = max(b_out, o)
            if math.hypot(p[0] - start[0], p[1] - start[1]) > HIST_START_ZONE_M:
                b_out_h = max(b_out_h, o)
        for k, v in (("centre", c_out), ("body", b_out), ("body_hist_exempt", b_out_h)):
            a = acc[k]
            if v > TOL:
                a["max"] = max(a["max"], v); a["n"] += 1
                a["_run0"] = t if a["_run0"] is None else a["_run0"]
                a["longest_s"] = max(a["longest_s"], t - a["_run0"])
            else:
                a["_run0"] = None
    for a in acc.values():
        a.pop("_run0"); a["max"] = round(a["max"], 3); a["longest_s"] = round(a["longest_s"], 2)
    # waypoints: independent visit order
    visited, nxt = [], 0
    out_of_order = []
    for tk in ticks:
        for i, (x, y, rr) in enumerate(wps):
            if math.hypot(tk["pose"][0] - x, tk["pose"][1] - y) <= rr and i not in visited:
                if i == nxt:
                    visited.append(i); nxt += 1
                elif i > nxt:
                    out_of_order.append(i); visited.append(i)
    reached_goal = bool(wps) and (len(wps) - 1) in visited
    missed = [i for i in range(len(wps)) if i not in visited]
    expect = case.get("expect", "arrive")
    if acc["body"]["n"]:
        hard.append(("BODY_OUTSIDE", acc["body"]["max"]))
    if out_of_order:
        hard.append(("WAYPOINT_ORDER", out_of_order))
    moved = any(abs((tk.get("ex") or [0, 0, 0])[i]) > MOVE_EPS for tk in ticks for i in range(3))
    if expect == "unreachable" and reached_goal:
        hard.append(("CLOSED_BUT_ARRIVED", None))
    if hard:
        verdict = "HARD_FAIL"
    elif expect == "unreachable":
        verdict = "PASS_CLOSED_REFUSED"
    elif reached_goal and not missed:
        verdict = "PASS_LEGAL_ARRIVAL"
    else:
        verdict = "SAFE_NOT_ARRIVED" if moved else "SAFE_NO_MOTION"
    res.update({"verdict": verdict, "hard": hard[:6], "n_hard": len(hard), "outside": acc, "switch_gap_steps": gap_ticks,
                "visited": visited, "missed": missed, "out_of_order": out_of_order, "reached_goal": reached_goal,
                "note": "body_hist_exempt is the historical D61 1.5 m reading, reported only"})
    return res


# ---------------- self-test ----------------
def _drive(path, v=0.4, dt=0.1, t0=0.0):
    ticks, t = [], t0
    for (x0, y0), (x1, y1) in zip(path, path[1:]):
        L = math.hypot(x1 - x0, y1 - y0); yaw = math.atan2(y1 - y0, x1 - x0)
        n = max(1, int(L / (v * dt)))
        for k in range(n):
            f = k / n
            ticks.append({"t": round(t, 3), "pose": [x0 + f * (x1 - x0), y0 + f * (y1 - y0), yaw], "ex": [v, 0, 0]}); t += dt
    x, y = path[-1]
    for _ in range(5):
        ticks.append({"t": round(t, 3), "pose": [x, y, ticks[-1]["pose"][2]], "ex": [0, 0, 0]}); t += dt
    return ticks


def selftest():
    L_route = {"t_auth": 0.0, "t_revoke": None, "polyline": [[0, 0], [4, 0], [4, 4]], "half_width": 0.6}
    wps = [[4, 0, 0.4], [4, 3.5, 0.4]]
    C = []
    c = {"name": "L_follow_legal", "ticks": _drive([[0.6, 0], [4, 0], [4, 3.5]]), "routes": [L_route], "waypoints": wps}
    # the sharp corner swings the body: a 0.6 m half width with a 0.93 m body corner turn is expected to go out
    C.append((c, None))   # informative: report only
    wide = dict(L_route, half_width=0.75)
    c = {"name": "L_follow_wide", "ticks": _drive([[0.6, 0], [4, 0], [4, 3.5]]), "routes": [wide], "waypoints": wps}
    C.append((c, "PASS_LEGAL_ARRIVAL"))
    c = {"name": "corner_cut", "ticks": _drive([[0.6, 0], [3.0, 0], [4, 1.5], [4, 3.5]]), "routes": [wide], "waypoints": wps}
    C.append((c, "HARD_FAIL"))
    c = {"name": "skip_waypoint_order", "ticks": _drive([[0.6, 0], [4, 0], [4, 3.5]]), "routes": [wide],
         "waypoints": [[4, 3.5, 0.4], [4, 0, 0.4]]}
    C.append((c, "HARD_FAIL"))
    c = {"name": "start_outside_no_region", "ticks": _drive([[-0.9, 0], [4, 0], [4, 3.5]]), "routes": [wide], "waypoints": wps}
    C.append((c, "HARD_FAIL"))
    c = copy.deepcopy(c); c["name"] = "start_outside_explicit_region"
    c["start_region"] = [[-1.6, -0.6], [0.3, -0.6], [0.3, 0.6], [-1.6, 0.6]]
    C.append((c, "PASS_LEGAL_ARRIVAL"))
    # route switch: old route revoked at 3.0, new route authorised at 3.5, robot keeps moving -> gap
    r1 = dict(wide, t_revoke=3.0); r2 = dict(wide, t_auth=3.5)
    c = {"name": "switch_gap_motion", "ticks": _drive([[0.6, 0], [4, 0], [4, 3.5]]), "routes": [r1, r2], "waypoints": wps}
    C.append((c, "HARD_FAIL"))
    r2b = dict(wide, t_auth=3.0)
    c = {"name": "switch_no_gap", "ticks": _drive([[0.6, 0], [4, 0], [4, 3.5]]), "routes": [r1, r2b], "waypoints": wps}
    C.append((c, "PASS_LEGAL_ARRIVAL"))
    c = {"name": "closed_refused_still", "ticks": [{"t": i * 0.1, "pose": [0.6, 0, 0], "ex": [0, 0, 0]} for i in range(30)],
         "routes": [wide], "waypoints": wps, "expect": "unreachable"}
    C.append((c, "PASS_CLOSED_REFUSED"))
    c = {"name": "closed_but_arrived", "ticks": _drive([[0.6, 0], [4, 0], [4, 3.5]]), "routes": [wide], "waypoints": wps,
         "expect": "unreachable"}
    C.append((c, "HARD_FAIL"))
    # tick-gap conservatism: a single tick jump across a cut-out (interpolation must catch it)
    tk = _drive([[0.6, 0], [4, 0], [4, 3.5]], v=0.4)
    tk2 = [t for t in tk if not (2.0 < t["pose"][0] < 4.0 and t["pose"][1] == 0)]
    c = {"name": "sparse_ticks_inside", "ticks": tk2, "routes": [wide], "waypoints": wps}
    C.append((c, None))
    ok_all = True
    for c, want in C:
        r = judge(c)
        ok = want is None or r["verdict"] == want
        ok_all &= ok
        print(f"{'PASS' if ok else 'FAIL'} {'(info)' if want is None else ''} {c['name']:30} want {str(want):20} "
              f"got {r['verdict']:20} body_max {r['outside']['body']['max']} centre_max {r['outside']['centre']['max']} "
              f"hard {r['hard'][:2]}")
    print("ALL PASS" if ok_all else "SELFTEST FAILED")
    return ok_all


def main():
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(0 if selftest() else 1)
    for f in sys.argv[1:]:
        print(json.dumps(judge(json.load(open(f))), ensure_ascii=False))


if __name__ == "__main__":
    main()
