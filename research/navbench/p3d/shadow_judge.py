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
ALLOWED_WRITES = {"/shadow_gloc/log"}


def at(log, t):
    ts = [r["t"] for r in log]
    i = bisect_right(ts, t) - 1
    return log[i] if i >= 0 else None


def judge(shadow, prod, base, truth=None):
    out, seen, last = [], set(), {}
    for s in shadow:
        v = {"req_id": s["req_id"], "layer": None, "why": []}
        p0, p1 = at(prod, s["t_req"]), at(prod, s["t_done"])
        if s["req_id"] in seen:
            v["why"].append("duplicate_req_id")
        seen.add(s["req_id"])
        if p0 is None or s["map_digest"] != p0["map_digest"] or p1 is None or s["map_digest"] != p1["map_digest"]:
            v["why"].append("map_digest_mismatch_or_changed")
        if p0 is None or s["session"] != p0["session"] or p1 is None or s["session"] != p1["session"]:
            v["why"].append("session_mismatch_or_changed")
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
    run = {"non_interference": not diff and not bad_writes, "prod_diff_idx": diff[:5], "bad_writes": bad_writes}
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

    def mk(name, expect, expect_ni=True, f=None):
        prod, rec, truth = _base()
        shadow = [rec]
        base = copy.deepcopy(prod)
        if f:
            prod, shadow, base, truth = f(prod, shadow, base, truth)
        C.append((name, expect, expect_ni, shadow, prod, base, truth))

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
    return C


def selftest(out: Path):
    rows, ok = [], 0
    for name, expect, expect_ni, shadow, prod, base, truth in cases():
        v, run = judge(shadow, prod, base, truth)
        got = [x["layer"] for x in v]
        good = got == expect and run["non_interference"] == expect_ni
        ok += good
        rows.append({"case": name, "expect": expect, "got": got, "expect_non_interference": expect_ni,
                     "got_non_interference": run["non_interference"], "pass": good, "detail": v, "run": run})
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
