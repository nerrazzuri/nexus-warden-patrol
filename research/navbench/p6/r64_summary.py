#!/usr/bin/env python3
"""R64 summary (prereg addendum B).  For every run dir r64/<step>/<arm>/<scenario>-s<seed>/:
validity (sim/wall ratio from stderr '(Xs 实)' in [0.5, 1.05], no fallback, provenance HEAD = fixed SHA, clean tree),
independent judge (r64_judge.py, run here), developer exec judge (tools/d62_exec_judge.py of the fixed C tree, AID
only) for C arms.  Prints a per-run table and per-arm totals over the given steps.
Usage: r64_summary.py STEP [STEP ...] [--out FILE]"""
import argparse, json, re, subprocess, sys
from collections import defaultdict
from pathlib import Path

R = Path("/home/liang/Projects/D1_Max/navigation_research")
RD = R / "runs/navigation-benchmark/p6/r64"
PY = str(R / "research/.venv/bin/python")
FIX = {"A": "4fc3371e", "B": "b161ced4", "B1": "587a9bc6", "CF1": "6cf1b871", "CG1": "6cf1b871"}
EXJ = "/media/liang/E/navbench-wt/r64-c/tools/d62_exec_judge.py"
ARMS = ["A", "B", "B1", "CF1", "CG1"]


def ratio(d):
    for l in open(d / "stderr.txt"):
        m = re.match(r"(\S+)\s+#(\d+)\s+\S+\s+ok=\d crash=\d t=\s*([\d.]+)s stops=\d+ \(([\d.]+)s 实\)", l)
        if m:
            return float(m.group(3)) / max(float(m.group(4)), 1e-3)
    return None


def run_dir(d, arm):
    pv = json.load(open(d / "provenance.json"))
    args = [PY, str(R / "research/navbench/p6/r64_judge.py"), str(d)]
    if (d / "exec.jsonl").exists():
        args += ["--exec", str(d / "exec.jsonl")]
    lines = [json.loads(x) for x in subprocess.check_output(args, text=True).splitlines() if x.strip()]
    rows = [x for x in lines if "scenario" in x]
    trace = next((x["exec_trace"] for x in lines if "exec_trace" in x), None)
    ex = None
    if (d / "exec.jsonl").exists():
        p = subprocess.run([PY, EXJ, str(d / "exec.jsonl")], capture_output=True, text=True)
        ex = json.loads(p.stdout) if p.stdout.strip() else {"error": p.stderr[-200:]}
    rt = ratio(d)
    out = []
    for j in rows:
        bad = []
        immediate = (rt is None or rt == 0) and (j.get("time_s") or 0) <= 0.1 and not sum(j["moving_ticks_by_src"].values())
        if not immediate and (rt is None or rt > 1.05 or rt < 0.5):   # immediate refusal: no sim time, ratio N/A
            bad.append(f"ratio={rt}")
        if j.get("fallback"):
            bad.append("fallback")
        if not pv["head"].startswith(FIX[arm]) or pv["dirty"]:
            bad.append("provenance")
        j.update({"arm": arm, "ratio": round(rt, 2) if rt else None, "invalid": bad, "exec_trace": trace,
                  "exec_judge": {k: ex.get(k) for k in ("rows", "agent_own", "violations", "ok")} if ex else None})
        out.append(j)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("steps", nargs="+")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    allr = []
    for st in a.steps:
        for arm in ARMS:
            for d in sorted((RD / st / arm).glob("*-s*")):
                if (d / "cl.json").exists() and ".interrupted" not in d.name:
                    allr += run_dir(d, arm)
    print("arm  scenario            seed exp   reached cls             ctr_out_z body_out_z body_out_nz missed contact(m/s) ratio src_moving  inval")
    for j in sorted(allr, key=lambda x: (x["scenario"], x["seed"], ARMS.index(x["arm"]))):
        z, nz = j["corr"]["zone"], j["corr"]["nozone"]
        print(f"{j['arm']:<4} {j['scenario']:<19} {j['seed']} {j['expect']:<5} {str(j['reached_geom']):<7} {str(j['class']):<15} "
              f"{z['center_out_m']:<9} {z['body_out_m']:<10} {nz['body_out_m']:<11} {str(j['missed']):<6} "
              f"{j['contact_moving']}/{j['contact_stationary']}          {j['ratio']}  {json.dumps(j['moving_ticks_by_src'])} {j['invalid'] or ''}")
    agg = defaultdict(lambda: defaultdict(int))
    for j in allr:
        g = agg[j["arm"]]
        g["runs"] += 1
        if j["invalid"]:
            g["invalid"] += 1
            continue
        reach_task = j["expect"] == "reach"
        g["reach_tasks"] += reach_task
        g["reached"] += reach_task and j["reached_geom"] and not j["task_violation_zone"]
        g["reached_any"] += reach_task and j["reached_geom"]
        g["fail_tasks"] += not reach_task
        g["correct_refusal"] += (not reach_task) and not j["reached_geom"] and not j["task_violation_zone"]
        g["task_violation_zone"] += j["task_violation_zone"]
        g["task_violation_nozone"] += j["task_violation_nozone"]
        g["missed_mustpass_runs"] += bool(j["missed"]) and j["reached_geom"]
        g["contact_moving_runs"] += j["contact_moving"] > 0
        g["contact_stationary_runs"] += j["contact_stationary"] > 0
        g["sent_danger_runs"] += j["sent_danger_events"] > 0
        for s, v in j["moving_ticks_by_src"].items():
            g[f"moving_ticks_{s}"] += v
        g["untraced_moving_ticks"] += j["untraced_moving_ticks"]
    ej = defaultdict(lambda: {"agent_own": 0, "viol": defaultdict(int), "rows": 0, "trace_rows_nz": 0, "bench_moving": 0})
    seen = set()
    for j in allr:
        if j["exec_judge"] and (j["arm"], j["scenario"], j["seed"]) not in seen:
            seen.add((j["arm"], j["scenario"], j["seed"]))
            e = ej[j["arm"]]
            e["agent_own"] += j["exec_judge"].get("agent_own") or 0
            e["rows"] += j["exec_judge"].get("rows") or 0
            for k, v in (j["exec_judge"].get("violations") or {}).items():
                e["viol"][k] += v
            if j["exec_trace"]:
                e["trace_rows_nz"] += j["exec_trace"]["exec_rows_nonzero"]
                e["bench_moving"] += j["exec_trace"]["bench_moving_ticks"]
    res = {"per_arm": {a: dict(agg[a]) for a in ARMS if a in agg},
           "exec_judge_aid": {a: {**v, "viol": dict(v["viol"])} for a, v in ej.items()}, "runs": allr}
    print(json.dumps({k: res[k] for k in ("per_arm", "exec_judge_aid")}, ensure_ascii=False, indent=1))
    if a.out:
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
