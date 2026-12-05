#!/usr/bin/env python3
"""R-SF-01 per-scenario matrix: for each SF scenario x variant, judge classes over the seeds.

Usage: summarize_sf.py LABEL=cl.json [...] [--only s1,s2,...] [--md OUT]
Cell: "S/n" successes, then flags: C=crash with geometric contact, Q=sim crash flag without geometric contact
(0.05 m raster, see summarize_metrics), Km=contact while moving, Ks=hit while standing, G=false give-up,
T=timeout/takeover, d=sent-danger ticks (sum); t=median success time (s). Counterexample list: every run whose judge
class is crash or that has any contact, with scenario/seed/min clearance -- these are reported, not tuned away.
"""
from __future__ import annotations

import argparse, json, statistics
from collections import defaultdict

SF17 = ("sfb_FO_S1.5,sfb_LA_S1.5,sfb_FO_S2.5,sfb_LA_S2.5,sfb_FO_S3.5,sfb_LA_S3.5,sfb_FO_S8,sfb_LA_S8,sfb_RO_S2.5,"
        "sfb_PASS_S2.5,sfb_RO_S8,sfb_PASS_S8,sfd_oncoming,sfd_oncoming_y,sfd_cross,sfd_cross_y,sfd_cross_fast")


def cell(rs):
    M = [r["extra"]["m"] for r in rs]
    cls = [m["class"] for m in M]
    s = sum(c == "success" for c in cls)
    f = []
    q = sum(c == "crash" and not m.get("contact_ticks") for c, m in zip(cls, M))   # sim raster flag, no geometric contact
    if cls.count("crash") - q:
        f.append(f"C{cls.count('crash') - q}")
    if q:
        f.append(f"Q{q}")
    km = sum(m.get("contact_moving", 0) for m in M)
    ks = sum(m.get("contact_stationary", 0) for m in M)
    if km:
        f.append(f"Km{km}")
    if ks:
        f.append(f"Ks{ks}")
    if cls.count("false_giveup"):
        f.append(f"G{cls.count('false_giveup')}")
    if cls.count("timeout_takeover"):
        f.append(f"T{cls.count('timeout_takeover')}")
    d = sum(m.get("sent_danger_ticks") or 0 for m in M)
    if d:
        f.append(f"d{d}")
    T = [r["time_s"] for r, c in zip(rs, cls) if c == "success"]
    t = f" t{statistics.median(T):.0f}" if T else ""
    return f"{s}/{len(rs)}" + (" " + " ".join(f) if f else "") + t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cols", nargs="+")
    ap.add_argument("--only", default=SF17)
    ap.add_argument("--md", default="")
    a = ap.parse_args()
    only = a.only.split(",")
    data, counter = {}, []
    for c in a.cols:
        lab, p = c.split("=", 1)
        try:
            d = json.load(open(p))
        except Exception as e:  # noqa: BLE001
            print(f"skip {lab}: {e}")
            continue
        g = defaultdict(list)
        for r in d["results"]:
            if r["scenario"] in only:
                g[r["scenario"]].append(r)
                m = r["extra"].get("m") or {}
                if m.get("class") == "crash" or m.get("contact_ticks"):
                    counter.append((lab, r["scenario"], r["seed"], m.get("class"), m.get("contact_moving"),
                                    m.get("contact_stationary"), m.get("mover_min_clear_m"), r.get("reason")))
        data[lab] = g
    labs = list(data)
    L = ["| 场景 | " + " | ".join(labs) + " |", "|---|" + "---|" * len(labs)]
    for s in only:
        L.append(f"| {s} | " + " | ".join(cell(data[l][s]) if data[l].get(s) else "—" for l in labs) + " |")
    tot = []
    for l in labs:
        rs = [r for s in only for r in data[l].get(s, [])]
        tot.append(cell(rs) if rs else "—")
    L.append("| **合计** | " + " | ".join(tot) + " |")
    L += ["", "反例（裁判判碰撞或有接触的运行）：", "",
          "| 变体 | 场景 | 种子 | 裁判类别 | 行进中接触 | 停着被撞 | 与行人最小净距 m | 结束原因 |", "|---|---|---|---|---|---|---|---|"]
    for c in counter:
        L.append("| " + " | ".join(str(x) for x in c) + " |")
    txt = "\n".join(L)
    print(txt)
    if a.md:
        open(a.md, "w").write(txt + "\n")


if __name__ == "__main__":
    main()
