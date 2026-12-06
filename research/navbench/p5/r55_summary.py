#!/usr/bin/env python3
"""R55 summary (prereg p5-r55-r56-prereg.md). Per variant dir (cl.json + cl.ticks.json.gz + cl.goals.jsonl):
HARD criteria first
  unauthorized   sum of extra.route_events.unauthorized (B / B-FP only; A has no route identity -> n/a)
  goals          goal messages: total, without path, with via, controller histogram (observe-only hook)
  stale_exec     ticks where the raw controller command was stale (> CMD_FRESH_S) or of another goal id AND the
                 command sent to the robot equals it and is non-zero  (should be 0 for every variant)
then usability: class histogram, success n, median success time, fail reasons (top), route_events.blocked,
contacts (moving / stationary), validity: late_ticks / active_ticks per run (> 5 % -> PROVISIONAL), fallback runs.
Usage: r55_summary.py NAME=DIR [...]
"""
import gzip, json, statistics, sys
from collections import Counter
from pathlib import Path


def main():
    out = {}
    for arg in sys.argv[1:]:
        name, d = arg.split("=", 1)
        d = Path(d)
        if not (d / "cl.json").exists():
            out[name] = {"status": "NOT_RUN / incomplete"}
            continue
        cl = json.load(open(d / "cl.json"))
        R = cl["results"]
        ticks = json.load(gzip.open(d / "cl.ticks.json.gz")) if (d / "cl.ticks.json.gz").exists() else {}
        G = [json.loads(x) for x in open(d / "cl.goals.jsonl")] if (d / "cl.goals.jsonl").exists() else []
        goals = [g for g in G if g["type"] == "goal"]
        stale = 0
        for T in ticks.values():
            for t in T:
                if t.get("raw_state") in ("stale", "other_goal") and t.get("raw") and t.get("sent") and not t["sent"][2]:
                    if abs(t["sent"][0] - t["raw"][0]) < 1e-3 and abs(t["sent"][1] - t["raw"][1]) < 1e-3 and \
                            (abs(t["sent"][0]) > 1e-3 or abs(t["sent"][1]) > 1e-3):
                        stale += 1
        cls = Counter(r["extra"]["m"]["class"] for r in R)
        ok_t = [r["time_s"] for r in R if r["ok"]]
        late = [r["extra"].get("late_ticks", 0) / max(r["extra"].get("active_ticks", 1), 1) for r in R]
        re_ = [r["extra"].get("route_events") for r in R]
        out[name] = {
            "runs": len(R), "src": cl.get("src"), "overrides": cl.get("overrides"),
            "HARD": {"unauthorized": sum((e or {}).get("unauthorized", 0) for e in re_) if any(re_) else "n/a",
                     "goals": len(goals), "goals_without_path": sum(not g["has_path"] for g in goals),
                     "goals_with_via": sum(g["via"] for g in goals),
                     "controllers": dict(Counter(g["controller"] for g in goals)),
                     "stale_or_other_goal_cmd_executed_ticks": stale},
            "success": sum(r["ok"] for r in R), "class": dict(cls),
            "t_success_med": round(statistics.median(ok_t), 1) if ok_t else None,
            "route_blocked": sum((e or {}).get("blocked", 0) for e in re_) if any(re_) else "n/a",
            "goals_per_run": round(len(goals) / max(len(R), 1), 1),
            "contact_moving": sum(r["extra"]["m"].get("contact_moving", 0) for r in R),
            "contact_stationary": sum(r["extra"]["m"].get("contact_stationary", 0) for r in R),
            "fail_reasons": Counter((r.get("reason") or "")[:40] for r in R if not r["ok"]).most_common(6),
            "late_gt5pct_runs": sum(x > 0.05 for x in late), "late_p50": round(statistics.median(late), 3) if late else None,
            "fallback_runs": sum(bool(r["extra"].get("fallback")) for r in R),
            "per_scenario_success": {s: f"{sum(r['ok'] for r in R if r['scenario'] == s)}/{sum(r['scenario'] == s for r in R)}"
                                     for s in sorted({r['scenario'] for r in R})}}
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
