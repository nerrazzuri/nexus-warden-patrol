#!/usr/bin/env python3
"""3D-R05: independent judge for 3D global-localisation SHADOW records (research; prereg p3d-prereg.md §3).

Inputs (JSONL):
  shadow  : {req_id, epoch, seq, session, map_digest, t_req, t_in, t_done, outcome in accept_shadow|reject|timeout|error,
             n_pts, sectors, frames, frames_expected, best: {x, y, yaw} | null, writes: [topic, ...]}
  prod    : production log WITH shadow on  {t, session, map_digest, pose: [x, y, yaw] | null, permit: str, permit_id}
  base    : production log of the same replay with shadow OFF (same schema)          [non-interference check]
  truth   : optional {t, map_digest, x, y, yaw}  (independent truth only; never the engine output)
Per shadow record, four layers in order; the first failing layer is the verdict (a record is usable for correctness
statistics only when identity, completeness and freshness pass):
  IDENTITY     map digest / session equal to production's at t_req AND t_done; req_id unique; seq strictly increasing
               within an epoch (a restart must change epoch)
  COMPLETENESS n_pts >= MIN_PTS, sectors >= MIN_SECTORS, frames == frames_expected
  FRESHNESS    t_req - t_in <= MAX_INPUT_AGE; t_done - t_req <= T_MAX; a timeout/error must not carry a pose
  CORRECTNESS  only with truth on the same map within TRUTH_DT: accept with error <= (0.5 m, 5 deg) -> CORRECT, else
               FALSE_ACCEPT; truth on another map (wrong map by construction) -> any accept is FALSE_ACCEPT; no truth -> UNKNOWN
Run level: NON_INTERFERENCE = production records (permit, permit_id, pose, session, map_digest) identical with shadow on and
off, AND the shadow wrote only allowed topics. The limits below are JUDGE PARAMETERS for synthetic tests, not production values.
"""
from __future__ import annotations

import json, math, sys
from bisect import bisect_right
from pathlib import Path

MIN_PTS, MIN_SECTORS, MAX_INPUT_AGE, T_MAX, TRUTH_DT = 2000, 3, 1.0, 30.0, 0.5
INTERF_P99_RATIO, PERIOD_DEADLINE_MS = 1.2, 150.0     # v3 resource-interference JUDGE test parameters (not production)
ALLOWED_WRITES = {"/shadow_gloc/log"}


def at(log, t):
    ts = [r["t"] for r in log]
    i = bisect_right(ts, t) - 1
    return log[i] if i >= 0 else None


def span(log, t0, t1):
    """production records in effect at any time in [t0, t1] (the one in effect at t0 plus all inside)"""
    first = at(log, t0)
    return ([first] if first else []) + [r for r in log if t0 < r["t"] <= t1]


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def interference(timing, base_timing):
    """v3: per loop, compare production period distribution with shadow ON vs OFF (same replay).
    timing rows: {loop, t, period_ms}. Missing timing on either side -> UNKNOWN (never a pass)."""
    if not timing or not base_timing:
        return {"verdict": "UNKNOWN", "why": "production timing log missing"}
    res, bad = {}, []
    for loop in sorted({r["loop"] for r in base_timing} | {r["loop"] for r in timing}):
        on = [r["period_ms"] for r in timing if r["loop"] == loop]
        off = [r["period_ms"] for r in base_timing if r["loop"] == loop]
        if not on or not off:
            res[loop] = "missing"
            bad.append(f"{loop}:missing")
            continue
        p_on, p_off = pct(on, 0.99), pct(off, 0.99)
        new_over = sum(x > PERIOD_DEADLINE_MS for x in on) - sum(x > PERIOD_DEADLINE_MS for x in off)
        res[loop] = {"p99_on": p_on, "p99_off": p_off, "max_on": max(on), "max_off": max(off), "new_overruns": new_over}
        if p_on > INTERF_P99_RATIO * p_off:
            bad.append(f"{loop}:p99")
        if new_over > 0:
            bad.append(f"{loop}:new_overruns")
    if any(b.endswith("missing") for b in bad):
        return {"verdict": "UNKNOWN", "why": bad, "loops": res}
    return {"verdict": "RESOURCE_INTERFERENCE" if bad else "NO_RESOURCE_INTERFERENCE", "why": bad, "loops": res}


def judge(shadow, prod, base, truth=None, timing=None, base_timing=None):
    out, seen, last = [], set(), {}
    for s in shadow:
        v = {"req_id": s["req_id"], "layer": None, "why": []}
        p0, p1 = at(prod, s["t_req"]), at(prod, s["t_done"])
        if s["req_id"] in seen:
            v["why"].append("duplicate_req_id")
        seen.add(s["req_id"])
        sp = span(prod, s["t_req"], s["t_done"])              # v3: whole query interval, not only its two ends
        if p0 is None or p1 is None:
            v["why"].append("no_production_record_for_query_interval")
        if any(r["map_digest"] != s["map_digest"] for r in sp):     # v3b: one check over [t_req, t_done]
            v["why"].append("map_digest_mismatch_at_or_during_query")
        if any(r["session"] != s["session"] for r in sp):
            v["why"].append("session_mismatch_at_or_during_query")
        if s["epoch"] in last and s["seq"] <= last[s["epoch"]]:
            v["why"].append("seq_not_increasing_in_epoch")
        last[s["epoch"]] = max(s["seq"], last.get(s["epoch"], -1))
        if v["why"]:
            v["layer"] = "IDENTITY"
        else:
            if s["n_pts"] < MIN_PTS or s["sectors"] < MIN_SECTORS or s["frames"] != s["frames_expected"]:
                v["layer"], v["why"] = "COMPLETENESS", ["thin_or_gapped_input"]
            elif s["t_req"] - s["t_in"] > MAX_INPUT_AGE or s["t_done"] - s["t_req"] > T_MAX or \
                    (s["outcome"] in ("timeout", "error") and s.get("best") is not None):
                v["layer"], v["why"] = "FRESHNESS", ["stale_input_or_late_or_pose_after_timeout"]
        if v["layer"] is None:
            tr = None
            if truth:
                c = [x for x in truth if abs(x["t"] - s["t_in"]) <= TRUTH_DT]
                tr = min(c, key=lambda x: abs(x["t"] - s["t_in"])) if c else None
            if s["outcome"] != "accept_shadow":
                v["layer"] = "OK_REJECT" if s["outcome"] == "reject" else "OK_NO_RESULT"
            elif tr is None:
                v["layer"] = "CORRECTNESS_UNKNOWN"
            elif tr["map_digest"] != s["map_digest"]:
                v["layer"], v["why"] = "FALSE_ACCEPT", ["wrong_map_by_construction"]
            else:
                b = s["best"]
                d = math.hypot(b["x"] - tr["x"], b["y"] - tr["y"])
                a = abs((b["yaw"] - tr["yaw"] + 180) % 360 - 180)
                v["layer"] = "CORRECT" if (d <= 0.5 and a <= 5) else "FALSE_ACCEPT"
                v["err"] = [round(d, 3), round(a, 2)]
        out.append(v)
    key = lambda r: (r["t"], r.get("permit"), r.get("permit_id"), tuple(r.get("pose") or ()), r.get("session"), r.get("map_digest"))  # noqa: E731
    diff = [i for i, (a, b) in enumerate(zip(prod, base)) if key(a) != key(b)] + ([len(base)] if len(prod) != len(base) else [])
    bad_writes = sorted({w for s in shadow for w in s.get("writes", []) if w not in ALLOWED_WRITES})
    run = {"non_interference": not diff and not bad_writes, "prod_diff_idx": diff[:5], "bad_writes": bad_writes,
           "resource": interference(timing, base_timing)}
    return out, run


# ---------------------------------------------------------------- synthetic counterexamples (expected verdicts first)
def _base():
    prod = [{"t": float(t), "session": "S1", "map_digest": "M1", "pose": [1.0, 2.0, 10.0], "permit": "VERIFIED", "permit_id": 7}
            for t in range(0, 100)]
    rec = {"req_id": "r1", "epoch": 1, "seq": 1, "session": "S1", "map_digest": "M1", "t_req": 10.0, "t_in": 9.8,
           "t_done": 25.0, "outcome": "accept_shadow", "n_pts": 9000, "sectors": 8, "frames": 10, "frames_expected": 10,
           "best": {"x": 1.1, "y": 2.0, "yaw": 11.0}, "writes": ["/shadow_gloc/log"]}
    truth = [{"t": 9.8, "map_digest": "M1", "x": 1.0, "y": 2.0, "yaw": 10.0}]
    return prod, rec, truth


def cases():
    import copy
    C = []

    def mk(name, expect, expect_ni=True, f=None, res="NO_RESOURCE_INTERFERENCE", tf=None):
        prod, rec, truth = _base()
        shadow = [rec]
        base = copy.deepcopy(prod)
        if f:
            prod, shadow, base, truth = f(prod, shadow, base, truth)
        tm = [{"loop": lp, "t": i * 0.05, "period_ms": 50.0 + (i % 7)} for lp in ("loc", "ctl") for i in range(400)]
        btm = copy.deepcopy(tm)
        if tf:
            tm, btm = tf(tm, btm)
        C.append((name, expect, expect_ni, shadow, prod, base, truth, tm, btm, res))

    mk("normal_correct", ["CORRECT"])
    mk("no_truth", ["CORRECTNESS_UNKNOWN"], f=lambda p, s, b, t: (p, s, b, None))

    def mapswap(p, s, b, t):
        for r in p + b:
            if r["t"] >= 20:
                r["map_digest"] = "M2"
        return p, s, b, t
    mk("map_swapped_before_result", ["IDENTITY"], f=mapswap)

    def sess(p, s, b, t):
        for r in p + b:
            if r["t"] >= 15:
                r["session"] = "S2"
        return p, s, b, t
    mk("session_changed_during_query", ["IDENTITY"], f=sess)
    def other_map_at_req(p, s, b, t):          # v2: request issued while production was on another map, back by t_done
        for r in p + b:
            if 8 <= r["t"] < 20:
                r["map_digest"] = "M2"
        return p, s, b, t
    mk("request_on_other_map_then_back", ["IDENTITY"], f=other_map_at_req)

    def other_sess_at_req(p, s, b, t):
        for r in p + b:
            if 8 <= r["t"] < 20:
                r["session"] = "S0"
        return p, s, b, t
    mk("request_in_other_session_then_back", ["IDENTITY"], f=other_sess_at_req)
    def mid_map(p, s, b, t):                    # v3: changed during the query, restored before t_done
        for r in p + b:
            if 12 <= r["t"] < 18:
                r["map_digest"] = "M2"
        return p, s, b, t
    mk("map_changed_mid_query_then_restored", ["IDENTITY"], f=mid_map)

    def mid_sess(p, s, b, t):
        for r in p + b:
            if 12 <= r["t"] < 18:
                r["session"] = "S9"
        return p, s, b, t
    mk("session_changed_mid_query_then_restored", ["IDENTITY"], f=mid_sess)
    mk("late_result", ["FRESHNESS"], f=lambda p, s, b, t: (p, [dict(s[0], t_done=45.0)], b, t))
    mk("pose_after_timeout", ["FRESHNESS"], f=lambda p, s, b, t: (p, [dict(s[0], outcome="timeout")], b, t))
    mk("timeout_no_pose", ["OK_NO_RESULT"], f=lambda p, s, b, t: (p, [dict(s[0], outcome="timeout", best=None)], b, t))
    mk("stale_input", ["FRESHNESS"], f=lambda p, s, b, t: (p, [dict(s[0], t_in=5.0)], b, t))
    mk("gapped_input", ["COMPLETENESS"], f=lambda p, s, b, t: (p, [dict(s[0], frames=7)], b, t))
    mk("restart_new_epoch_seq_reset", ["CORRECT", "CORRECT"],
       f=lambda p, s, b, t: (p, [dict(s[0], seq=5), dict(s[0], req_id="r2", epoch=2, seq=1, t_req=30, t_in=29.9, t_done=40,
                                                          best={"x": 1.0, "y": 2.1, "yaw": 10})], b,
                             t + [{"t": 29.9, "map_digest": "M1", "x": 1.0, "y": 2.0, "yaw": 10.0}]))
    mk("restart_same_epoch_seq_reset", ["CORRECT", "IDENTITY"],
       f=lambda p, s, b, t: (p, [dict(s[0], seq=5), dict(s[0], req_id="r2", seq=1, t_req=30, t_in=29.9, t_done=40)], b, t))
    mk("duplicate_req_id", ["CORRECT", "IDENTITY"],
       f=lambda p, s, b, t: (p, [s[0], dict(s[0], seq=2, t_req=30, t_in=29.9, t_done=40)], b, t))
    mk("wrong_map_high_score", ["FALSE_ACCEPT"],
       f=lambda p, s, b, t: (p, s, b, [dict(t[0], map_digest="M_OTHER")]))
    mk("wrong_pose_high_score", ["FALSE_ACCEPT"],
       f=lambda p, s, b, t: (p, [dict(s[0], best={"x": 9.0, "y": -4.0, "yaw": 100.0})], b, t))
    mk("shadow_writes_permit", ["CORRECT"], expect_ni=False,
       f=lambda p, s, b, t: (p, [dict(s[0], writes=["/shadow_gloc/log", "/loc/permit"])], b, t))

    def altered(p, s, b, t):
        p[50] = dict(p[50], permit="RELOC", pose=[3.0, 2.0, 10.0])
        return p, s, b, t
    mk("production_sequence_altered", ["CORRECT"], expect_ni=False, f=altered)
    mk("production_record_dropped", ["CORRECT"], expect_ni=False, f=lambda p, s, b, t: (p[:-1], s, b, t))

    def slow(tm, btm):                          # v3: P99 of the control loop degraded with shadow on
        return [dict(r, period_ms=r["period_ms"] * 1.5) if r["loop"] == "ctl" and r["t"] % 1.0 < 0.2 else r for r in tm], btm
    mk("resource_p99_degraded", ["CORRECT"], res="RESOURCE_INTERFERENCE", tf=slow)

    def overrun(tm, btm):                       # one new overrun, P99 unchanged
        tm = list(tm)
        tm[10] = dict(tm[10], period_ms=400.0)
        return tm, btm
    mk("resource_new_overrun", ["CORRECT"], res="RESOURCE_INTERFERENCE", tf=overrun)
    mk("resource_timing_missing", ["CORRECT"], res="UNKNOWN", tf=lambda tm, btm: ([], btm))
    mk("resource_loop_missing_on", ["CORRECT"], res="UNKNOWN",
       tf=lambda tm, btm: ([r for r in tm if r["loop"] != "ctl"], btm))
    return C


def selftest(out: Path):
    rows, ok = [], 0
    for name, expect, expect_ni, shadow, prod, base, truth, tm, btm, eres in cases():
        v, run = judge(shadow, prod, base, truth, tm, btm)
        got = [x["layer"] for x in v]
        good = got == expect and run["non_interference"] == expect_ni and run["resource"]["verdict"] == eres
        ok += good
        rows.append({"case": name, "expect": expect, "got": got, "expect_non_interference": expect_ni,
                     "got_non_interference": run["non_interference"], "expect_resource": eres,
                     "got_resource": run["resource"]["verdict"], "pass": good, "detail": v, "run": run})
    with out.open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    print(json.dumps({"pass": ok, "n": len(rows), "fail": [r["case"] for r in rows if not r["pass"]]}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--selftest"]:
        selftest(Path(sys.argv[2]))
    else:
        rd = lambda p: [json.loads(x) for x in open(p)] if p and p != "-" else None  # noqa: E731
        v, run = judge(rd(sys.argv[1]), rd(sys.argv[2]), rd(sys.argv[3]), rd(sys.argv[4]) if len(sys.argv) > 4 else None)
        print(json.dumps({"records": v, "run": run}))
