#!/usr/bin/env python3
"""Summarise navbench closed-loop result files (run_cl.py --json) side by side.

Usage: summarize_cl.py NAME=path/cl.json [NAME=path/cl.json ...] [--md out.md] [--json out.json]

Per variant and scenario: ok k/n, reached, crashes split into MOVING (robot speed > 0.05 m/s at contact; says
nothing about who hit whom) and STOPPED (robot already stopped; a mover walked into it), median time of successful
runs.
Only scenarios present in ALL variants are compared in the totals (scenario sets can differ between runs).
"""
from __future__ import annotations

import json, math, statistics, sys
from pathlib import Path


def crash_kind(r):
    if not r.get("crashed"):
        return None
    sp = ((r.get("extra") or {}).get("crash_at") or {}).get("speed") or [0, 0]
    return "active" if math.hypot(*[float(x) for x in sp[:2]]) > 0.05 else "passive"


def load(p):
    d = json.loads(Path(p).read_text())
    by = {}
    for r in d["results"]:
        by.setdefault(r["scenario"], []).append(r)
    return d, by


def main():
    args = [x for x in sys.argv[1:] if "=" in x and not x.startswith("--")]
    md_out = sys.argv[sys.argv.index("--md") + 1] if "--md" in sys.argv else None
    js_out = sys.argv[sys.argv.index("--json") + 1] if "--json" in sys.argv else None
    V = {}
    for a in args:
        name, p = a.split("=", 1)
        if Path(p).exists():
            V[name] = load(p)
    common = sorted(set.intersection(*[set(by) for _, by in V.values()])) if V else []
    allsc = sorted(set().union(*[set(by) for _, by in V.values()])) if V else []
    table = {}
    for name, (_, by) in V.items():
        for sc, rs in by.items():
            ok = sum(r["ok"] for r in rs)
            ck = [crash_kind(r) for r in rs]
            ts = [r["time_s"] for r in rs if r["ok"] and r.get("time_s") is not None]
            table.setdefault(sc, {})[name] = {
                "ok": ok, "n": len(rs), "active": ck.count("active"), "passive": ck.count("passive"),
                "t_med": round(statistics.median(ts), 1) if ts else None,
                "expect": rs[0].get("expect")}
    late = {}
    for name, (_, by) in V.items():
        lt = sum((r.get("extra") or {}).get("late_ticks", 0) for rs in by.values() for r in rs)
        at = sum((r.get("extra") or {}).get("active_ticks", 0) for rs in by.values() for r in rs)
        late[name] = (lt, at)
    tot = {}
    for name in V:
        cells = [table[sc][name] for sc in common]
        tot[name] = {"ok": sum(c["ok"] for c in cells), "n": sum(c["n"] for c in cells),
                     "active": sum(c["active"] for c in cells), "passive": sum(c["passive"] for c in cells)}
    lines = ["| 场景 | 期望 | " + " | ".join(V) + " |", "|---|---|" + "---|" * len(V)]
    for sc in allsc:
        row = [sc + ("" if sc in common else " *"), next(iter(table[sc].values()))["expect"]]
        for name in V:
            c = table[sc].get(name)
            if not c:
                row.append("—")
                continue
            s = f"{c['ok']}/{c['n']}"
            if c["active"]:
                s += f" 动中撞{c['active']}"
            if c["passive"]:
                s += f" 停着被撞{c['passive']}"
            if c["t_med"] is not None:
                s += f" ({c['t_med']}s)"
            row.append(s)
        lines.append("| " + " | ".join(row) + " |")
    lines.append("| **合计（共同场景 %d 个）** | | " % len(common) + " | ".join(
        f"**{t['ok']}/{t['n']}** 动中撞 {t['active']} 停着被撞 {t['passive']}" for t in tot.values()) + " |")
    lines.append("| 有效性：Nav2 超时拍 / 激活拍 | | " + " | ".join(
        (f"{late[n][0]}/{late[n][1]}" if late[n][1] else
         ("不适用（仿真时钟）" if V[n][0].get("backend") == "planned" else "未记录")) for n in V) + " |")
    fb = {n: sum(1 for rs in by.values() for r in rs if (r.get("extra") or {}).get("fallback")) for n, (_, by) in V.items()}
    lines.append("| 有效性：回退运行数（Nav2 不可用，结果不是被测配置；>0 则该列**无效**） | | " + " | ".join(
        (f"**{fb[n]}（无效）**" if fb[n] else "0") for n in V) + " |")
    lines.append("")
    lines.append("`*` 不是所有变体都有这个场景，不计入合计。动中撞 = 接触时机器人速度 > 0.05 m/s（不区分是谁撞谁）；停着被撞 = 机器人已停，移动的人撞上来。")
    md = "\n".join(lines)
    print(md)
    if md_out:
        Path(md_out).write_text(md + "\n")
    if js_out:
        Path(js_out).write_text(json.dumps({"variants": {k: str(a) for k, a in zip(V, args)}, "common": common,
                                            "table": table, "totals": tot, "late_ticks": late}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
