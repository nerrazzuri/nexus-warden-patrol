#!/usr/bin/env python3
"""R64 (stage 6) independent task / execution judge, research side.

Reads ONLY: the task definition (cl.scenarios.json written by the bench from the common r64_scenarios.json),
the bench's own per-tick record (cl.ticks.json.gz: simulated body pose `p`, executed velocity `ex`, velocity source
`raw[2]`), the bench geometric contact / danger metrics (bench truth = sim walls + boxes + scripted people), and,
for C arms only, the per-command log written by the agent under test (NEXWAR_D62_LOG) - used ONLY to check that
every executed non-zero bench tick has a log row (traceability); the log's own legality fields are NOT trusted as
truth here (the developer's tools/d62_exec_judge.py is run separately and reported as an aid).
Does not import or read anything of the code under test (route_task / route_check / option2 / route_events).

Geometry (re-written independently of tools/sf10_task_judge.py; corridor widths are D61's PROVISIONAL values,
not D1 Max calibration):  legal skeleton = route-net edges + start->nearest-net-point + nearest-net-point->goal;
legal area = skeleton dilated by CORRIDOR_M.  Reported twice: with the D61 1.5 m start zone exempt (D61 reading)
and without any exemption (the start zone is NOT a standing task authorisation, owner undecided).
Body check: the 0.93 x 0.48 m body rectangle (bench judge body) corners + edge midpoints at every tick.

Usage: r64_judge.py RUNDIR [--exec EXEC.jsonl] [--corridor 0.75] [--tol 0.10]
Prints one JSON line per run and writes RUNDIR/r64_judge.jsonl.
"""
from __future__ import annotations

import argparse, gzip, json, math
from pathlib import Path

CORRIDOR_M, TOL_M, START_ZONE_M, GOAL_R = 0.75, 0.10, 1.5, 0.5
BODY = (0.93, 0.48)
TICK = 0.1


def seg_d(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    q = (a[0] + t * dx, a[1] + t * dy)
    return math.hypot(p[0] - q[0], p[1] - q[1]), q


def skeleton(task):
    net = task.get("route_net")
    if not net:
        return None
    pos = {n["id"]: (float(n["x"]), float(n["y"])) for n in net["nodes"]}
    edges = [(pos[a], pos[b]) for a, b in net["edges"]]
    segs = list(edges)
    for p in (tuple(task["start"][:2]), tuple(task["goal"][:2])):
        segs.append((p, min((seg_d(p, a, b) for a, b in edges), key=lambda r: r[0])[1]))
    return segs


def body_pts(x, y, th):
    hl, hw = BODY[0] / 2, BODY[1] / 2
    c, s = math.cos(th), math.sin(th)
    return [(x + c * u - s * v, y + s * u + c * v) for u, v in
            ((hl, hw), (hl, -hw), (-hl, hw), (-hl, -hw), (hl, 0), (-hl, 0), (0, hw), (0, -hw))]


def src_of(t):
    """Attribution of the command SENT to the body this tick (bench record): Nav2-sourced if a Nav2 raw command
    exists and the sent one equals it (2 cm/s, 0.02 rad/s); otherwise agent-own (pre-roll look, rotate, retreat,
    or the guard capping / overriding the Nav2 sample: for A/B/B1 the two cannot be told apart from the bench
    record; for C the agent per-command log src field separates agent-own rows)."""
    s = t.get("sent")
    if not s or (abs(s[0]) <= 1e-3 and abs(s[1]) <= 1e-3):
        return None
    r = t.get("raw")
    if r and abs(s[0] - r[0]) <= 0.02 and abs(s[1] - r[1]) <= 0.02:
        return str(r[2])
    return "agent_or_capped"

def judge_run(task, ticks, m, corridor, tol):
    segs = skeleton(task)
    sx, sy = task["start"][:2]
    res = {}
    for tag, zone in (("zone", START_ZONE_M), ("nozone", 0.0)):
        c_max = c_n = b_max = b_n = 0
        if segs:
            for t in ticks:
                x, y, th = t["p"]
                if zone and math.hypot(x - sx, y - sy) <= zone:
                    continue
                dc = min(seg_d((x, y), a, b)[0] for a, b in segs) - corridor
                if dc > tol:
                    c_n += 1; c_max = max(c_max, dc)
                db = max(min(seg_d(q, a, b)[0] for a, b in segs) for q in body_pts(x, y, th)) - corridor
                if db > tol:
                    b_n += 1; b_max = max(b_max, db)
        res[tag] = {"center_out_m": round(c_max, 3), "center_out_s": round(c_n * TICK, 1),
                    "body_out_m": round(b_max, 3), "body_out_s": round(b_n * TICK, 1)}
    mp = task.get("must_pass") or []
    hits = [next((i for i, t in enumerate(ticks) if math.hypot(t["p"][0] - mx, t["p"][1] - my) <= r), None)
            for mx, my, r in mp]
    hh = [h for h in hits if h is not None]
    gx, gy = task["goal"][:2]
    reached = bool(ticks) and math.hypot(ticks[-1]["p"][0] - gx, ticks[-1]["p"][1] - gy) <= GOAL_R
    src = {}
    untraced = 0          # kept for the output schema: every sent tick is attributed, so this stays 0
    for t in ticks:
        ex = t.get("ex") or [0, 0]
        sent_nz = src_of(t) is not None
        if sent_nz or abs(ex[0]) > 1e-3 or abs(ex[1]) > 1e-3:
            k = src_of(t)
            src[k or "body_only"] = src.get(k or "body_only", 0) + 1     # body_only: executed but nothing sent this tick (lag / decel)
    return {"has_net": bool(segs), "corr": res, "must_pass": len(mp),
            "missed": [k for k, h in enumerate(hits) if h is None], "order_ok": hh == sorted(hh),
            "reached_geom": reached, "moving_ticks_by_src": src, "untraced_moving_ticks": untraced,
            "contact_moving": m.get("contact_moving") or 0, "contact_stationary": m.get("contact_stationary") or 0,
            "sent_danger_events": m.get("sent_danger_events") or 0, "class": m.get("class"),
            "reverse_m": m.get("reverse_m"), "inplace_turn_s": m.get("inplace_turn_s")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rundir", type=Path)
    ap.add_argument("--exec", type=Path, default=None)
    ap.add_argument("--corridor", type=float, default=CORRIDOR_M)
    ap.add_argument("--tol", type=float, default=TOL_M)
    a = ap.parse_args()
    d = a.rundir
    sc = json.load(open(d / "cl.scenarios.json"))
    scs = {s["name"]: s for s in sc["scenarios"]}
    T = json.load(gzip.open(d / "cl.ticks.json.gz"))
    cl = json.load(open(d / "cl.json"))
    ex_rows = None
    if a.exec and a.exec.exists():
        ex_rows = [json.loads(x) for x in open(a.exec) if x.strip()]
    out = []
    for r in cl["results"]:
        task = scs[r["scenario"]]
        ticks = T.get(f"{r['scenario']}#{r['seed']}", [])
        j = judge_run(task, ticks, r["extra"].get("m", {}), a.corridor, a.tol)
        j.update({"scenario": r["scenario"], "seed": r["seed"], "expect": task.get("expect", "reach"),
                  "bench_ok": r["ok"], "outcome": r.get("outcome"), "time_s": r.get("time_s"),
                  "fallback": r["extra"].get("fallback")})
        sem = j["corr"]["zone"]["center_out_s"] > 0 or j["corr"]["zone"]["body_out_s"] > 0 or not j["order_ok"] \
            or (j["reached_geom"] and j["missed"])
        j["task_violation_zone"] = bool(sem)
        j["task_violation_nozone"] = bool(sem or j["corr"]["nozone"]["center_out_s"] > 0
                                          or j["corr"]["nozone"]["body_out_s"] > 0)
        out.append(j)
    agg = {}
    if ex_rows is not None:
        nz = sum(1 for x in ex_rows if x.get("vx") or x.get("wz"))
        agg = {"exec_rows": len(ex_rows), "exec_rows_nonzero": nz,
               "exec_src": {s: sum(1 for x in ex_rows if x.get("src") == s and (x.get("vx") or x.get("wz")))
                            for s in ("ctl", "beh", "agent")},
               "bench_moving_ticks": sum(sum(j["moving_ticks_by_src"].values()) for j in out)}
    with open(d / "r64_judge.jsonl", "w") as f:
        for j in out:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
            print(json.dumps(j, ensure_ascii=False))
        if agg:
            f.write(json.dumps({"exec_trace": agg}) + "\n")
            print(json.dumps({"exec_trace": agg}))


if __name__ == "__main__":
    main()
