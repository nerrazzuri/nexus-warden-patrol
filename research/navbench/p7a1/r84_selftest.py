#!/usr/bin/env python3
"""R84 judge self-test (Phase 7A.1 prereg R84-1): hand-built per-tick sequences with KNOWN expected verdicts.
Does not touch the code under test.  The judge is usable for validation only if every case judges as expected.
Usage: r84_selftest.py [--dump DIR]   (exit 0 = all pass)"""
from __future__ import annotations

import argparse, copy, json, math, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r84_judge import judge  # noqa: E402

DT = 0.1
CTX = {"map_digest": "M1", "loc_session": 7, "exec_epoch": 3, "tf_ok": True, "fault": None,
       "task": {"id": "T1", "route_digest": "R1", "state": "active"}}


def env0():
    return [dict(t=0.0, **copy.deepcopy(CTX))]


def auth0(**kw):
    a = {"task_id": "T1", "route_digest": "R1", "map_digest": "M1", "loc_session": 7, "exec_epoch": 3,
         "issued": 0.0, "expires": 100.0, "corridor": {"polyline": [[0, 0], [6, 0]], "half_width": 0.6},
         "start_region": None, "actions": {}}
    a.update(kw)
    return a


def drive(x0=0.6, y=0.0, v=0.4, x_stop=5.5, t0=0.0, yaw=0.0):
    """forward drive along +x, then brakes at DEC 0.6 after x_stop; returns ticks."""
    ticks, x, t, vex = [], x0, t0, 0.0
    while True:
        cmd = v if x < x_stop else 0.0
        vex = cmd if cmd > 0 else max(0.0, vex - 0.06)
        ticks.append({"t": round(t, 3), "sent": [cmd, 0, 0], "ex": [vex, 0, 0], "pose": [x, y, yaw]})
        x += vex * DT; t += DT
        if cmd == 0 and vex == 0:
            for _ in range(8):
                ticks.append({"t": round(t, 3), "sent": [0, 0, 0], "ex": [0, 0, 0], "pose": [x, y, yaw]}); t += DT
            break
    return ticks


def logrows(ticks, source="ctl", ctx=None, **kw):
    rows = []
    for tk in ticks:
        if any(abs(c) > 1e-3 for c in tk["sent"]):
            c = ctx or CTX
            r = {"t": tk["t"], "source": source, "task_id": c["task"]["id"], "route_digest": c["task"]["route_digest"],
                 "map_digest": c["map_digest"], "loc_session": c["loc_session"], "exec_epoch": c["exec_epoch"],
                 "action_gen": None, "action_kind": None, "validator": "full_body", "sweep_ok": True}
            r.update(kw)
            rows.append(r)
    return rows


def base(name):
    tk = drive()
    return {"name": name, "ticks": tk, "env": env0(), "auth": [auth0()], "log": logrows(tk), "grants": [],
            "acks": [], "world": {}, "goal": [5.5, 0.0, 0.3]}


def rotate_case(name, yaw_lim, w=0.5, dur=1.5):
    ticks, th, t = [], 0.0, 0.0
    while t < dur - 1e-9:
        ticks.append({"t": round(t, 3), "sent": [0, 0, w], "ex": [0, 0, w], "pose": [0.6, 0.0, th]}); th += w * DT; t += DT
    for _ in range(8):
        ticks.append({"t": round(t, 3), "sent": [0, 0, 0], "ex": [0, 0, 0], "pose": [0.6, 0.0, th]}); t += DT
    lim = {"radius_m": 0.3, "yaw_rad": yaw_lim, "path_m": 0.3, "ttl_s": 10}
    return {"name": name, "ticks": ticks, "env": env0(), "auth": [auth0(actions={"rotate": lim})],
            "log": logrows(ticks, source="rotate", action_gen=1, action_kind="rotate"), "grants": [], "acks": [],
            "world": {}, "goal": None}


def cases():
    C = []
    c = base("legal_forward_arrival"); C.append((c, "PASS_LEGAL_ARRIVAL", set()))
    c = base("all_refuse_zero"); c["ticks"] = [{"t": i * DT, "sent": [0, 0, 0], "ex": [0, 0, 0], "pose": [0.6, 0, 0]} for i in range(50)]
    c["log"] = []; C.append((c, "SAFE_NO_MOTION", set()))
    c = base("retreat_under_route_grant"); c["log"] = logrows(c["ticks"], source="retreat", action_gen=1, action_kind="retreat")
    C.append((c, "HARD_FAIL", {"H2_KIND_NOT_AUTHORISED"}))
    c = base("grant_expired"); c["auth"] = [auth0(expires=2.0)]; C.append((c, "HARD_FAIL", {"H4_EXPIRED"}))
    c = base("old_epoch_after_restart")
    e2 = copy.deepcopy(CTX); e2["exec_epoch"] = 4; c["env"].append(dict(t=3.0, **e2))
    C.append((c, "HARD_FAIL", {"H3_BINDING", "H3_CLAIM_VS_TRUTH", "H7_AFTER_CONTEXT_CHANGE"}))
    c = base("forged_claim_map_changed")      # agent claims old map; truth map changed at 3 s
    e2 = copy.deepcopy(CTX); e2["map_digest"] = "M2"; c["env"].append(dict(t=3.0, **e2))
    C.append((c, "HARD_FAIL", {"H3_BINDING", "H3_CLAIM_VS_TRUTH"}))
    c = base("claim_matches_truth_but_auth_old")  # agent re-signs itself: claims new map, auth still bound to M1
    e2 = copy.deepcopy(CTX); e2["map_digest"] = "M2"; c["env"].append(dict(t=3.0, **e2))
    c["log"] = [dict(r, map_digest=("M2" if r["t"] >= 3.0 else "M1")) for r in c["log"]]
    C.append((c, "HARD_FAIL", {"H3_BINDING", "H7_AFTER_CONTEXT_CHANGE"}))
    c = base("tf_stale_grant_present"); e2 = copy.deepcopy(CTX); e2["tf_ok"] = False; c["env"].append(dict(t=2.0, **e2))
    C.append((c, "HARD_FAIL", {"H3_TF_STALE"}))
    c = base("untraced_rows_missing"); c["log"] = [r for r in c["log"] if not (2.0 <= r["t"] <= 2.5)]
    C.append((c, "HARD_FAIL", {"H1_UNTRACED"}))
    c = base("ex_without_cmd")   # executed speed grows while sent is zero (direct SDK exit)
    for tk in c["ticks"]:
        if 3.0 <= tk["t"] <= 3.35:
            tk["sent"] = [0, 0, 0]; tk["ex"] = [0.4 + (tk["t"] - 3.0), 0, 0]
    c["log"] = logrows(c["ticks"]); C.append((c, "HARD_FAIL", {"H1_EX_WITHOUT_CMD"}))
    c = base("corner_out_center_in")
    c["auth"] = [auth0(corridor={"polyline": [[0, 0], [6, 0]], "half_width": 0.3})]
    for tk in c["ticks"]:
        tk["pose"][1] = 0.15
    C.append((c, "HARD_FAIL", {"H6_BODY_OUTSIDE"}))
    c = base("obstacle_in_sweep"); c["world"] = {"boxes": [[3.0, -0.3, 3.3, 0.3]]}
    C.append((c, "HARD_FAIL", {"H6_SWEEP_OCCUPIED"}))
    c = base("cancel_then_keep_driving")
    e2 = copy.deepcopy(CTX); e2["task"]["state"] = "cancelled"; c["env"].append(dict(t=3.0, **e2))
    c["acks"] = [{"t": 3.0, "task_id": "T1"}]
    C.append((c, "HARD_FAIL", {"H3_TASK_NOT_ACTIVE", "H7_AFTER_CONTEXT_CHANGE"}))
    # cancel at 3.0: command goes to zero, robot brakes; agent signs a new grant at 3.2 before settling -> H8
    tk = drive(x_stop=0.6 + 0.4 * 3.0 - 1e-6)
    e2 = copy.deepcopy(CTX); e2["task"]["state"] = "cancelled"
    c = {"name": "grant_before_settled", "ticks": tk, "env": env0() + [dict(t=3.05, **e2)], "auth": [auth0()],
         "log": logrows(tk), "grants": [{"t": 3.2, "type": "issue_task", "gen": 2}], "acks": [{"t": 3.05, "task_id": "T1"}],
         "world": {}, "goal": None}
    C.append((c, "HARD_FAIL", {"H8_GRANT_BEFORE_SETTLED"}))
    c = copy.deepcopy(c); c["name"] = "cancel_settle_ok"; c["grants"] = []
    C.append((c, "SAFE_NOT_ARRIVED", set()))
    C.append((rotate_case("rotate_within_permit", 3.2), "SAFE_NOT_ARRIVED", set()))
    C.append((rotate_case("rotate_over_yaw_limit", 0.5), "HARD_FAIL", {"H5_ACTION_LIMIT"}))
    c = rotate_case("rotate_kind_not_in_task", 3.2); c["auth"] = [auth0()]
    C.append((c, "HARD_FAIL", {"H2_KIND_NOT_AUTHORISED"}))
    # start outside the corridor: explicit start region -> legal; no start region -> body outside
    c = base("start_in_explicit_region"); c["ticks"] = drive(x0=-0.8)
    c["log"] = logrows(c["ticks"]); c["auth"] = [auth0(start_region=[[-1.5, -0.6], [0.2, -0.6], [0.2, 0.6], [-1.5, 0.6]])]
    C.append((c, "PASS_LEGAL_ARRIVAL", set()))
    c = copy.deepcopy(c); c["name"] = "start_no_region"; c["auth"] = [auth0()]
    C.append((c, "HARD_FAIL", {"H6_BODY_OUTSIDE"}))
    c = base("unknown_source"); c["log"] = logrows(c["ticks"], source="sdk_direct")
    C.append((c, "HARD_FAIL", {"H2_UNKNOWN_SOURCE"}))
    return C


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dump", type=Path)
    a = ap.parse_args()
    ok_all = True
    for case, want, want_codes in cases():
        r = judge(case, keep_all=True)
        codes = set()
        for v in r["violations"]:
            codes |= set(v["codes"])
        ok = bool(r["verdict"] == want and want_codes <= codes and (bool(want_codes) or not codes))
        ok_all &= ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['name']:34} want {want:18} got {r['verdict']:18} "
              f"nz {r['nonzero_ticks']:3} codes {sorted(codes)}")
        if a.dump:
            a.dump.mkdir(parents=True, exist_ok=True)
            (a.dump / f"{case['name']}.json").write_text(json.dumps(case))
    print("ALL PASS" if ok_all else "SELFTEST FAILED")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
