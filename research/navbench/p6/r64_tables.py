#!/usr/bin/env python3
"""R64 report tables (markdown) from summary_<step>.json files written by r64_summary.py.
Primary table = original runs (smoke seed 2000 + key seeds 2001/2002); INVALID cells are marked and NOT counted;
reruns (<step>-rerun) are listed in a separate table (prereg: invalid and reruns reported separately).
Also: agent-own non-zero command rows without a grant, from the C arms' own exec logs (agent log = not truth; the
bench-side count is the independent one, see moving_ticks_by_src).
Usage: r64_tables.py [--steps smoke key] [--reruns smoke-rerun key-rerun]"""
import argparse, json
from collections import defaultdict
from pathlib import Path

RD = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p6/r64")
ARMS = ["A", "B", "B1", "CF1", "CG1"]
SC = ["roadnet_L", "d61_roadnet_bypass", "d61_roadnet_closed", "deep_box", "long_route_90s", "road_closure_alt",
      "narrow_backout", "u_trap"]
SHORT = {"success": "到", "correct_reject": "拒✓", "false_giveup": "误拒", "missed_waypoint": "漏点",
         "wrong_reach": "错到", "timeout_takeover": "超时"}


def load(steps):
    out = []
    for st in steps:
        f = RD / f"summary_{st}.json"
        if f.exists():
            for j in json.load(open(f))["runs"]:
                j["step"] = st
                out.append(j)
    return out


def cell(j):
    c = SHORT.get(j["class"], str(j["class"]))
    if j["reached_geom"] and j["expect"] == "reach" and j["task_violation_zone"]:
        c += "(越界)"
    elif j["reached_geom"] and j["task_violation_nozone"]:
        c += "(仅起步区内越界)"
    if j["expect"] != "reach" and j["reached_geom"]:
        c = "错到"
    if j["invalid"]:
        c = f"~~{c}~~ INV"
    return c


def agent_grant(steps):
    r = defaultdict(lambda: defaultdict(int))
    for st in steps:
        for arm in ("CF1", "CG1"):
            for d in sorted((RD / st / arm).glob("*-s*")):
                f = d / "exec.jsonl"
                if not f.exists():
                    continue
                for x in open(f):
                    x = json.loads(x)
                    if not (x.get("vx") or x.get("wz")):
                        continue
                    g = r[arm]
                    g[f"{x.get('src')}_rows"] += 1
                    g[f"{x.get('src')}_no_grant"] += x.get("grant") is None
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", nargs="+", default=["smoke", "key"])
    ap.add_argument("--reruns", nargs="+", default=["smoke-rerun", "key-rerun"])
    a = ap.parse_args()
    runs = load(a.steps)
    seeds = sorted({j["seed"] for j in runs})
    print("### 逐场景（原始运行；INV = 有效性规则不满足，不计入）\n")
    print("| 场景 | 种子 | " + " | ".join(ARMS) + " |")
    print("|---|---|" + "---|" * len(ARMS))
    idx = {(j["scenario"], j["seed"], j["arm"]): j for j in runs}
    for sc in SC:
        for s in seeds:
            if not any((sc, s, x) in idx for x in ARMS):
                continue
            print(f"| {sc} | {s} | " + " | ".join(cell(idx[(sc, s, x)]) if (sc, s, x) in idx else "—" for x in ARMS) + " |")
    print("\n### 每臂合计（仅有效原始运行）\n")
    keys = [("runs", "运行"), ("invalid", "无效"), ("reach_tasks", "有效可达任务"), ("reached", "到达且无越界"),
            ("reached_any", "几何到达"), ("fail_tasks", "有效不可达任务"), ("correct_refusal", "正确拒绝"),
            ("task_violation_zone", "任务越界(含起步区豁免)"), ("task_violation_nozone", "任务越界(无豁免)"),
            ("missed_mustpass_runs", "到达但漏必经点"), ("contact_moving_runs", "行进碰撞"),
            ("contact_stationary_runs", "静止被撞"), ("moving_ticks_ctl", "Nav2 控制器运动拍"),
            ("moving_ticks_beh", "Nav2 行为运动拍"), ("moving_ticks_agent_or_capped", "代理自身/被截运动拍"),
            ("moving_ticks_body_only", "仅车体惯性拍")]
    agg = defaultdict(lambda: defaultdict(int))
    for j in runs:
        g = agg[j["arm"]]
        g["runs"] += 1
        if j["invalid"]:
            g["invalid"] += 1
            continue
        rt = j["expect"] == "reach"
        g["reach_tasks"] += rt
        g["reached"] += rt and j["reached_geom"] and not j["task_violation_zone"]
        g["reached_any"] += rt and j["reached_geom"]
        g["fail_tasks"] += not rt
        g["correct_refusal"] += (not rt) and not j["reached_geom"] and not j["task_violation_zone"]
        g["task_violation_zone"] += j["task_violation_zone"]
        g["task_violation_nozone"] += j["task_violation_nozone"]
        g["missed_mustpass_runs"] += bool(j["missed"]) and j["reached_geom"]
        g["contact_moving_runs"] += j["contact_moving"] > 0
        g["contact_stationary_runs"] += j["contact_stationary"] > 0
        for s, v in j["moving_ticks_by_src"].items():
            g[f"moving_ticks_{s}"] += v
    print("| 指标 | " + " | ".join(ARMS) + " |")
    print("|---|" + "---|" * len(ARMS))
    for k, n in keys:
        print(f"| {n} | " + " | ".join(str(agg[x].get(k, 0)) for x in ARMS) + " |")
    rr = load(a.reruns)
    if rr:
        print("\n### 同种子重跑（单列，不替换原始运行）\n")
        print("| 步 | 臂 | 场景 | 种子 | 结局 | 比值 | 无效原因 |")
        print("|---|---|---|---|---|---|---|")
        for j in sorted(rr, key=lambda x: (x["step"], ARMS.index(x["arm"]), x["scenario"], x["seed"])):
            print(f"| {j['step']} | {j['arm']} | {j['scenario']} | {j['seed']} | {cell(j)} | {j['ratio']} | {', '.join(j['invalid']) or '有效'} |")
    print("\n### C 臂代理日志：非零命令行（被测日志，仅辅助）\n")
    for arm, g in agent_grant(a.steps + a.reruns).items():
        print(f"- {arm}: " + ", ".join(f"{k}={v}" for k, v in sorted(g.items())))


if __name__ == "__main__":
    main()
