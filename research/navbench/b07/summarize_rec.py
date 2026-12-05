#!/usr/bin/env python3
"""E-B07-REC-02 summary: recovery ablation with per-run recovery events (run_cl_fi.py --rec-events).

Usage: summarize_rec.py OUTDIR [--md OUT]   (OUTDIR/<variant>/cl.json)
Recoverable = expect "reach"; unrecoverable = expect "fail" (dead_end, goal_unreachable): there the right outcome is a
timely, explicit give-up. Counts carry denominators; times are medians. Recovery events come from the AGENT's ladder
(recovery_step events); Nav2 BT-internal recoveries (clear / wait / backup / spin) are not in these events -- they are
counted from the per-run Nav2 logs (behavior_server lines) where available.
"""
from __future__ import annotations

import argparse, gzip, json, re, statistics
from collections import Counter
from pathlib import Path

ORDER = ("prod", "noladder", "upstreambt_noladder", "fast10", "no_uturn", "no_edge")


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def bt_counts(vdir: Path):
    """behavior_server activity across this variant's Nav2 logs (only lines this run's Nav2 wrote)."""
    c = Counter()
    for f in sorted((vdir / "nav2-logs").glob("*")):
        op = gzip.open if f.suffix == ".gz" else open
        try:
            with op(f, "rt", errors="replace") as fh:
                for ln in fh:
                    if "behavior_server" not in ln:
                        continue
                    m = re.search(r"Running (\w+)", ln)
                    if m:
                        c[m.group(1).lower()] += 1
        except OSError:
            pass
    return dict(c)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--md", default="")
    a = ap.parse_args()
    cols = {}
    for v in ORDER:
        p = a.outdir / v / "cl.json"
        if not p.exists():
            continue
        d = json.load(open(p))
        rs = d["results"]
        reach = [r for r in rs if r["expect"] == "reach"]
        unre = [r for r in rs if r["expect"] != "reach"]
        R = [r["extra"].get("rec") or {} for r in rs]
        o = {}
        o["可达：成功"] = f"{sum(r['ok'] for r in reach)}/{len(reach)}"
        o["可达：碰撞"] = f"{sum(bool(r.get('crashed')) for r in reach)}/{len(reach)}"
        o["可达：失败 / 超时"] = (f"{sum(r['outcome'] == 'fail' and not r.get('crashed') for r in reach)} / "
                            f"{sum(r['outcome'] not in ('reach', 'fail') and not r.get('crashed') for r in reach)}")
        o["可达成功用时中位 s"] = med([r["time_s"] for r in reach if r["ok"]])
        o["不可达：正确放弃"] = f"{sum(r['ok'] for r in unre)}/{len(unre)}"
        o["不可达：放弃用时中位 s"] = med([r["time_s"] for r in unre if r["ok"]])
        o["不可达：碰撞 / 超时"] = (f"{sum(bool(r.get('crashed')) for r in unre)} / "
                             f"{sum(not r['ok'] and not r.get('crashed') for r in unre)}")
        o["代理恢复步数（合计 / 有恢复的运行）"] = f"{sum(x.get('steps', 0) for x in R)} / {sum(x.get('steps', 0) > 0 for x in R)}"
        o["恢复步：成功 / 失败"] = f"{sum(x.get('steps_ok', 0) for x in R)} / {sum(x.get('steps_failed', 0) for x in R)}"
        o["同地同动作重复（合计 / 最多一次运行）"] = (f"{sum(x.get('repeat_same_action_same_place', 0) for x in R)} / "
                                       f"{max((x.get('repeat_same_action_same_place', 0) for x in R), default=0)}")
        o["恢复耗时合计 s"] = round(sum(x.get("recovery_took_s", 0) for x in R), 1)
        o["最高级别（最大）"] = max((x.get("max_level", 0) for x in R), default=0)
        o["掉头 / 回退次数"] = f"{sum(x.get('uturns', 0) for x in R)} / {sum(x.get('fallbacks', 0) for x in R)}"
        acts = Counter()
        for x in R:
            acts.update(x.get("actions") or {})
        o["代理恢复动作"] = ", ".join(f"{k}:{n}" for k, n in acts.most_common()) or "—"
        bt = bt_counts(a.outdir / v)
        o["Nav2 BT 行为（behavior_server，日志计数）"] = ", ".join(f"{k}:{n}" for k, n in sorted(bt.items())) or "无记录"
        o["回退运行数（>0 无效）"] = sum(1 for r in rs if r["extra"].get("fallback"))
        o["运行数"] = len(rs)
        cols[v] = o
    labs = list(cols)
    keys = list(next(iter(cols.values())))
    L = ["| 指标 | " + " | ".join(labs) + " |", "|---|" + "---|" * len(labs)]
    for k in keys:
        L.append(f"| {k} | " + " | ".join(str(cols[l][k]) for l in labs) + " |")
    # per-scenario success
    L += ["", "| 场景（期望） | " + " | ".join(labs) + " |", "|---|" + "---|" * len(labs)]
    per = {}
    for v in labs:
        for r in json.load(open(a.outdir / v / "cl.json"))["results"]:
            per.setdefault((r["scenario"], r["expect"]), {}).setdefault(v, []).append(r["ok"])
    for (s, e), m in per.items():
        L.append(f"| {s}（{e}） | " + " | ".join(f"{sum(m[v])}/{len(m[v])}" if v in m else "—" for v in labs) + " |")
    txt = "\n".join(L)
    print(txt)
    if a.md:
        open(a.md, "w").write(txt + "\n")


if __name__ == "__main__":
    main()
