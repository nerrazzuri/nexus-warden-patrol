#!/usr/bin/env python3
"""R-METRIC summary: per-variant tables from run_cl.py --metrics outputs (cl.json with results[].extra.m).

Usage: summarize_metrics.py LABEL=cl.json [LABEL=cl.json ...] [--ref LABEL] [--only s1,s2] [--md OUT]
Every number is a count / sum over runs with its denominator; anything the judge could not know stays "UNKNOWN".
Sim judge (metrics.py): physical body, truth world, horizon 0.35 s + |v|/1.5 -- not real braking.
"""
from __future__ import annotations

import argparse, json, statistics
from collections import Counter

TIERS = ("necessary", "envelope", "quantization", "unobservable", "false_hit")


def load(p, only):
    d = json.load(open(p))
    rs = [r for r in d["results"] if not only or r["scenario"] in only]
    return d, rs


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def col(d, rs):
    M = [r["extra"].get("m") for r in rs]
    if any(m is None for m in M):
        return None
    reach = [r for r in rs if r["expect"] == "reach"]
    unre = [r for r in rs if r["expect"] != "reach"]
    rec = [r for r in rs if r["extra"]["m"].get("recovery_set")]
    cr = Counter(r["extra"]["m"]["class"] for r in reach)
    cu = Counter(r["extra"]["m"]["class"] for r in unre)
    out = {}
    out["可达：成功"] = f"{cr['success']}/{len(reach)}"
    out["可达：错误放弃（宣告失败）"] = f"{cr['false_giveup']}/{len(reach)}"
    out["可达：超时未决（需接管）"] = f"{cr['timeout_takeover']}/{len(reach)}"
    out["可达：漏经过点"] = f"{cr['missed_waypoint']}/{len(reach)}"
    out["可达：碰撞"] = f"{cr['crash']}/{len(reach)}"
    out["不可达：正确拒绝"] = f"{cu['correct_reject']}/{len(unre)}"
    out["不可达：超时未决 / 碰撞"] = f"{cu['timeout_takeover']} / {cu['crash']}（共 {len(unre)}）"
    out["恢复子集：达到期望"] = f"{sum(r['ok'] for r in rec)}/{len(rec)}"
    T = [r["time_s"] for r in reach if r["ok"]]
    out["成功用时中位 (s)"] = med(T)
    m = [r["extra"]["m"] for r in rs]
    out["接触事件：行进中 / 停着被撞（其中行人）"] = (f"{sum(x.get('contact_moving', 0) for x in m)} / "
                                         f"{sum(x.get('contact_stationary', 0) for x in m)}"
                                         f"（{sum(x.get('contact_dynamic', 0) for x in m)}）")
    out["接触拍数（机身压在真值上）"] = sum(x.get("contact_ticks", 0) for x in m)
    # sim crash flag = body samples vs. a 0.05 m raster (ceil/floor) -> may fire up to ~0.07 m before exact contact
    qc = [r for r in rs if r.get("crashed") and not r["extra"]["m"].get("contact_ticks")]
    out["仿真判碰撞但几何未接触（栅格量化，列净距）"] = (
        f"{len(qc)}" + (f"（{', '.join(str(r['extra']['m'].get('mover_min_clear_m')) for r in qc)} m）" if qc else ""))
    planned = d.get("backend") == "planned"
    out["控制器原始危险命令（拍）"] = "UNKNOWN（无独立控制器输出）" if planned else sum(x.get("raw_danger_ticks") or 0 for x in m)
    out["发出的危险命令：拍 / 段"] = (f"{sum(x.get('sent_danger_ticks') or 0 for x in m)} / "
                              f"{sum(x.get('sent_danger_events') or 0 for x in m)}")
    out["发出危险命令的运行数"] = f"{sum((x.get('sent_danger_ticks') or 0) > 0 for x in m)}/{len(m)}"
    if planned:
        out["拦截（拍 / 段）"] = "UNKNOWN"
        for t in TIERS:
            out[f"拦截分档：{t}"] = "UNKNOWN"
        out["拦截分档：non_guard"] = "UNKNOWN"
    else:
        out["拦截（拍 / 段）"] = f"{sum(x.get('intercept_ticks', 0) for x in m)} / {sum(x.get('intercept_events', 0) for x in m)}"
        tiers = Counter()
        for x in m:
            tiers.update(x.get("intercept_tiers", {}))
        for t in TIERS:
            out[f"拦截分档：{t}"] = tiers.get(t, 0)
        out["拦截分档：non_guard"] = sum(v for k, v in tiers.items() if k.startswith("non_guard") or k.startswith("other_guard"))
        out["误拦（false_hit）段数"] = sum(x.get("false_hit_events", 0) for x in m)
    out["振荡：每运动分钟换向次数（中位）"] = med([x.get("osc_per_min") for x in m])
    out["倒车：总距离 m / 有倒车的运行"] = (f"{round(sum(x.get('reverse_m', 0) or 0 for x in m), 1)} / "
                                 f"{sum((x.get('reverse_m') or 0) > 0.05 for x in m)}")
    out["转向：总转角 rad / 原地转总时长 s"] = (f"{round(sum(x.get('turn_rad', 0) or 0 for x in m), 1)} / "
                                   f"{round(sum(x.get('inplace_turn_s', 0) or 0 for x in m), 1)}")
    mc = [x.get("mover_min_clear_m") for x in m if x.get("mover_min_clear_m") is not None]
    out["与行人最小净距 m（最小 / 中位，有行人的运行）"] = (f"{min(mc):.2f} / {statistics.median(mc):.2f}（{len(mc)}）"
                                              if mc else "—")
    out["代理每拍墙钟 ms（p95 的中位）"] = med([(x.get("agent_tick_wall_ms") or {}).get("p95") for x in m])
    w = [(x.get("nav2_wait_wall_ms") or {}).get("p50") for x in m]
    out["Nav2 响应墙钟 ms（p50 的中位，台式机）"] = "不适用" if planned else med(w)
    out["回退运行数（>0 则无效）"] = sum(1 for r in rs if r["extra"].get("fallback"))
    return out


def paired(ra, rb):
    A = {(r["scenario"], r["seed"]): r["ok"] for r in ra}
    B = {(r["scenario"], r["seed"]): r["ok"] for r in rb}
    k = sorted(set(A) & set(B))
    both = sum(A[i] and B[i] for i in k)
    only_a = [i for i in k if A[i] and not B[i]]
    only_b = [i for i in k if B[i] and not A[i]]
    return len(k), both, only_a, only_b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cols", nargs="+")
    ap.add_argument("--ref", default="")
    ap.add_argument("--only", default="")
    ap.add_argument("--md", default="")
    a = ap.parse_args()
    only = {s for s in a.only.split(",") if s}
    cols, raw = {}, {}
    for c in a.cols:
        lab, p = c.split("=", 1)
        d, rs = load(p, only)
        raw[lab] = rs
        cols[lab] = col(d, rs) or {"（没有 metrics）": "—"}
    labs = list(cols)
    rows = list(dict.fromkeys(k for c in cols.values() for k in c))
    L = ["| 指标 | " + " | ".join(labs) + " |", "|---|" + "---|" * len(labs)]
    for k in rows:
        L.append(f"| {k} | " + " | ".join(str(cols[l].get(k, "—")) for l in labs) + " |")
    if a.ref and a.ref in raw:
        L += ["", f"配对比较（同场景、同种子；参照 = {a.ref}）：", "",
              "| 变体 | 配对数 | 都成功 | 只有参照成功 | 只有该变体成功 |", "|---|---|---|---|---|"]
        for l in labs:
            if l == a.ref:
                continue
            n, both, oa, ob = paired(raw[a.ref], raw[l])
            fmt = lambda xs: f"{len(xs)}" + (f"（{', '.join(sorted({s for s, _ in xs}))}）" if xs else "")
            L.append(f"| {l} | {n} | {both} | {fmt(oa)} | {fmt(ob)} |")
    md = "\n".join(L) + "\n"
    if a.md:
        open(a.md, "w").write(md)
    print(md)


if __name__ == "__main__":
    main()
