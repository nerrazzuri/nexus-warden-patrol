#!/usr/bin/env python3
"""R88 round 2: independent tick-interval parser for D78 runs (read-only).

Independent of DEV's d89_tick_audit.py:
  - per-tick source taken from cl.ticks.json.gz (bench-side record: st, raw=[vx,wz,src] or None, sent)
    instead of exec.jsonl tail alignment;
  - alignment: ticks with sent != None, in order, vs profile_raw.json cmds (monotonic send times),
    checked value-by-value (vx, wz);
  - interval_k = cmds[k+1].t - cmds[k].t  (contains: rest of step k after _send + bench wait after
    tick k + start of step k+1 up to _send). Attributed to tick k (the wait loop runs after tick k).
  - also compares with bench's own metrics m.nav2_wait_wall_ms / late_ticks / active_ticks.
Usage: python3 -I r88_tick_parse.py RUN_DIR [...]  -> JSON per run + pooled summary on stdout.
"""
from __future__ import annotations

import gzip
import json
import statistics
import sys
from pathlib import Path

CAP = 295.0  # ms; same threshold as DEV for comparability; also report >=300 and >=310


def q(a, p):
    if not a:
        return None
    s = sorted(a)
    return round(s[min(len(s) - 1, int(p * len(s)))], 1)


def stats(a):
    return {"n": len(a), "p50": q(a, .5), "p95": q(a, .95), "max": round(max(a), 1) if a else None,
            "min": round(min(a), 1) if a else None,
            "ge295": sum(x >= 295 for x in a), "ge300": sum(x >= 300 for x in a),
            "sum_s": round(sum(a) / 1e3, 2)}


def klass(t):
    raw = t.get("raw")
    sent = t.get("sent")
    if t["st"] != "ACTIVE":
        return "not_active"
    if raw is None:
        r = "raw_none"
    else:
        r = "raw_" + str(raw[2] if len(raw) > 2 else "?")
    z = "zero" if (sent is None or (abs(sent[0]) < 1e-9 and abs(sent[1]) < 1e-9)) else "move"
    return f"{r}/{z}"


def run(d: Path) -> dict:
    ticks_all = json.load(gzip.open(d / "cl.ticks.json.gz"))
    assert len(ticks_all) == 1, ticks_all.keys()
    ticks = next(iter(ticks_all.values()))
    prof = json.load(open(d / "profile_raw.json"))
    cmds = prof["cmds"]
    cl = json.load(open(d / "cl.json"))
    r0 = cl["results"][0]
    m = r0["extra"]["m"]
    sent_ticks = [t for t in ticks if t.get("sent") is not None]
    n = min(len(sent_ticks), len(cmds))
    match = sum(abs(c[1] - t["sent"][0]) < 1e-3 and abs(c[2] - t["sent"][1]) < 1e-3
                for c, t in zip(cmds[:n], sent_ticks[:n]))
    by_k, by_next, all_iv = {}, {}, []
    for k in range(n - 1):
        iv = (cmds[k + 1][0] - cmds[k][0]) * 1e3
        all_iv.append(iv)
        by_k.setdefault(klass(sent_ticks[k]), []).append(iv)
        by_next.setdefault(klass(sent_ticks[k + 1]), []).append(iv)
    # contiguous segments of raw_none (agent takeover) in tick order
    segs, cur = [], None
    for i, t in enumerate(ticks):
        rn = t["st"] == "ACTIVE" and t.get("raw") is None
        if rn and cur is None:
            cur = [i, i]
        elif rn:
            cur[1] = i
        elif cur is not None:
            segs.append(tuple(cur)); cur = None
    if cur is not None:
        segs.append(tuple(cur))
    # agent tick compute (bench wall_ms) split
    wall_by = {}
    for t in ticks:
        wall_by.setdefault(klass(t), []).append(t["wall_ms"])
    raw_none_active = sum(1 for t in ticks if t["st"] == "ACTIVE" and t.get("raw") is None)
    ge295_rawnone = sum(1 for x in by_k.get("raw_none/move", []) + by_k.get("raw_none/zero", [])
                        if x >= CAP)
    return {
        "run": d.name, "ticks_total": len(ticks), "ticks_sent": len(sent_ticks), "cmds": len(cmds),
        "aligned_n": n, "align_exact_match": round(match / n, 4),
        "bench_metrics": {"active_ticks": r0["extra"]["active_ticks"],
                          "late_ticks": r0["extra"]["late_ticks"],
                          "nav2_wait_wall_ms": m["nav2_wait_wall_ms"],
                          "agent_tick_wall_ms": m["agent_tick_wall_ms"],
                          "raw_none_ticks": m["raw_none_ticks"], "raw_ignored_ticks": m["raw_ignored_ticks"],
                          "time_s": r0["time_s"], "outcome": r0["outcome"]},
        "raw_none_active_ticks": raw_none_active,
        "raw_none_segments": segs,
        "interval_all": stats(all_iv),
        "interval_by_tick_k": {k: stats(v) for k, v in sorted(by_k.items())},
        "interval_by_tick_k1": {k: stats(v) for k, v in sorted(by_next.items())},
        "ge295_in_raw_none": ge295_rawnone, "ge295_total": sum(x >= CAP for x in all_iv),
        "agent_compute_wall_ms_by_class": {k: stats(v) for k, v in sorted(wall_by.items())},
        "sim_per_wall_profile": None,
    }


if __name__ == "__main__":
    out = [run(Path(a)) for a in sys.argv[1:]]
    for o in out:
        print(json.dumps(o, ensure_ascii=False))
