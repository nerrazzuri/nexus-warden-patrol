#!/usr/bin/env python3
"""3D-R05 (v3): mutation check of shadow_judge.py -- disable one check at a time; each mutant must fail >= 1 self-test case."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import shadow_judge as J  # noqa: E402

SRC = Path(J.__file__).read_text()
MUT = {"no_map_check": ('any(r["map_digest"] != s["map_digest"] for r in sp)', 'False'),
       "no_session_check": ('any(r["session"] != s["session"] for r in sp)', 'False'),
       "no_seq_check": ('s["seq"] <= last[s["epoch"]]', 'False'),
       "no_dup_check": ('if s["req_id"] in seen:', 'if False:'),
       "no_completeness": ('s["frames"] != s["frames_expected"]', 'False'),
       "no_freshness_tmax": ('s["t_done"] - s["t_req"] > T_MAX', 'False'),
       "no_timeout_pose": ('(s["outcome"] in ("timeout", "error") and s.get("best") is not None)', 'False'),
       "no_wrongmap_truth": ('tr["map_digest"] != s["map_digest"]', 'False'),
       "no_prod_diff": ('if key(a) != key(b)]', 'if False]'),
       "no_write_check": ('if w not in ALLOWED_WRITES', 'if False'),
       "no_res_p99": ('if p_on > INTERF_P99_RATIO * p_off:', 'if False:'),
       "no_res_overrun": ('if new_over > 0:', 'if False:'),
       "no_res_missing_unknown": ('return {"verdict": "UNKNOWN", "why": "production timing log missing"}', 'return {"verdict": "NO_RESOURCE_INTERFERENCE"}')}
res = {}
for name, (a, b) in MUT.items():
    assert SRC.count(a) >= 1, name
    ns = {"__name__": "mut"}
    exec(compile(SRC.replace(a, b), name, "exec"), ns)
    killed = []
    for case, expect, eni, sh, pr, ba, tr, tm, btm, eres in ns["cases"]():
        v, run = ns["judge"](sh, pr, ba, tr, tm, btm)
        if [x["layer"] for x in v] != expect or run["non_interference"] != eni or run["resource"]["verdict"] != eres:
            killed.append(case)
    res[name] = killed
print(json.dumps({"mutants": len(res), "killed": sum(1 for k in res.values() if k), "detail": res}))
