#!/usr/bin/env python3
"""E-B01-BAND-01 summary: ticks.csv (band_replay.py) -> summary.json + summary.md (research only)."""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

GO = {"go", "go_unk", "slow"}
STOP = {"stop_hit", "stop_blind", "stop_blindband", "stop_data", "stop_blocked"}
PAIRS = (("legacy", "strict"), ("legacy", "sealed"), ("strict", "sealed"))


def events(ts: list[float], gap: float) -> list[tuple[float, float, int]]:
    """contiguous runs of tick times (merge gaps <= gap) -> (start, end, n)."""
    out = []
    for t in ts:
        if out and t - out[-1][1] <= gap:
            s, _, n = out[-1]
            out[-1] = (s, t, n + 1)
        else:
            out.append((t, t, 1))
    return out


def summarize(run: Path) -> dict:
    meta = json.loads((run / "meta.json").read_text())
    rows = list(csv.DictReader((run / "ticks.csv").open()))
    dt = meta["tick_s"] * meta["eval_every"]
    rows = [r for r in rows if r["state"] == "ok"] if rows else rows
    n_all = len(rows)
    dur_s = n_all * dt
    dist_km = (float(rows[-1]["dist_m"]) - float(rows[0]["dist_m"])) / 1000.0 if rows else 0.0
    moving = [r for r in rows if r["man_odo"] != "idle"]
    res = {"run": str(run), "ticks_state_ok": n_all, "eval_dt_s": dt, "dur_s": round(dur_s, 1),
           "dist_m": round(dist_km * 1000, 1), "moving_ticks": len(moving),
           "moving_s": round(len(moving) * dt, 1),
           "state_counts": Counter(), "commands": {}}
    allrows = list(csv.DictReader((run / "ticks.csv").open()))
    res["state_counts"] = dict(Counter(r["state"] for r in allrows))
    res["ticks_total"] = len(allrows)
    for c in meta["commands"]:
        cres = {}
        for scope, sub in (("all", rows), ("moving", moving)):
            act = [r for r in sub if r[f"{c}.legacy"] != "idle"]
            sres = {"n": len(act), "s": round(len(act) * dt, 1),
                    "outcomes": {p: dict(Counter(r[f"{c}.{p}"] for r in act)) for p in
                                 ("legacy", "strict", "sealed")}}
            if c in ("cmd", "odo"):
                key = "man_cmd" if c == "cmd" else "man_odo"
                sres["by_manoeuvre_n"] = dict(Counter(r[key] for r in act))
            for a, b in PAIRS:
                diff = [r for r in act if r[f"{c}.{a}"] != r[f"{c}.{b}"]]
                gs = [r for r in act if r[f"{c}.{a}"] in GO and r[f"{c}.{b}"] in STOP]
                rev = [r for r in act if r[f"{c}.{a}"] in STOP and r[f"{c}.{b}"] in GO]
                ev = events([float(r["t_rel"]) for r in gs], gap=0.5 + 1e-6)
                d = {"n_diff": len(diff), "frac_diff": round(len(diff) / len(act), 4) if act else None,
                     "s_diff": round(len(diff) * dt, 1),
                     f"n_{a}_go_{b}_stop": len(gs), f"s_{a}_go_{b}_stop": round(len(gs) * dt, 1),
                     f"frac_{a}_go_{b}_stop": round(len(gs) / len(act), 4) if act else None,
                     f"n_{a}_stop_{b}_go": len(rev),
                     "events": len(ev),
                     "event_dur_s_max": round(max((e[1] - e[0] + dt for e in ev), default=0), 1),
                     "transitions": dict(Counter(f"{r[f'{c}.{a}']}->{r[f'{c}.{b}']}" for r in diff)),
                     "where_b": dict(Counter(r[f"{c}.{b}.where"] or "-" for r in gs)),
                     # which rule makes the difference: a says plain "go" (no unknown cell at all under
                     # a's memory rules) -> memory rule (stale "free" frames); a says go_unk / slow
                     # (same unknown cells, different verdict kind) -> blind-kind rule
                     "rule": dict(Counter(("memory" if r[f"{c}.{a}"] == "go" else "kind")
                                          for r in gs)),
                     "where_b_by_rule": dict(Counter(
                         ("memory" if r[f"{c}.{a}"] == "go" else "kind") + ":"
                         + (r[f"{c}.{b}.where"] or "-") for r in gs))}
                if c in ("cmd", "odo"):
                    key = "man_cmd" if c == "cmd" else "man_odo"
                    d["go_stop_by_manoeuvre"] = dict(Counter(r[key] for r in gs))
                if dur_s:
                    d["go_stop_s_per_min"] = round(len(gs) * dt / (dur_s / 60.0), 2)
                    d["events_per_min"] = round(len(ev) / (dur_s / 60.0), 2)
                if dist_km > 0:
                    d["go_stop_s_per_km"] = round(len(gs) * dt / dist_km, 1)
                    d["events_per_km"] = round(len(ev) / dist_km, 1)
                d["event_list"] = [(round(e[0], 1), round(e[1] + dt, 1), e[2]) for e in ev][:200]
                sres[f"{a}_vs_{b}"] = d
            cres[scope] = sres
        res["commands"][c] = cres
    return res


def md(res: dict, name: str) -> str:
    L = [f"## {name}", "",
         f"- ticks (state ok / total): {res['ticks_state_ok']} / {res['ticks_total']}  states {res['state_counts']}",
         f"- duration {res['dur_s']} s, odom path {res['dist_m']} m, moving {res['moving_s']} s", ""]
    for scope in ("all", "moving"):
        L += [f"### scope = {scope}", "",
              "| cmd | n | legacy→strict diff | legacy go & strict stop (s, frac) | ev | s/min | s/km |"
              " legacy go & sealed stop (s, frac) | ev | strict vs sealed diff | strict where (S/F/R) |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
        for c, cr in res["commands"].items():
            s = cr[scope]
            ls, lz, ss = s["legacy_vs_strict"], s["legacy_vs_sealed"], s["strict_vs_sealed"]
            L.append(f"| {c} | {s['n']} | {ls['n_diff']} ({ls['frac_diff']}) | "
                     f"{ls['s_legacy_go_strict_stop']} ({ls['frac_legacy_go_strict_stop']}) | "
                     f"{ls['events']} | {ls.get('go_stop_s_per_min')} | {ls.get('go_stop_s_per_km')} | "
                     f"{lz['s_legacy_go_sealed_stop']} ({lz['frac_legacy_go_sealed_stop']}) | {lz['events']} | "
                     f"{ss['n_diff']} | {ls['where_b']} |")
        L.append("")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    allres, text = {}, ["# E-B01-BAND-01 summary (auto)", ""]
    for r in a.runs:
        res = summarize(r)
        allres[r.name] = res
        text.append(md(res, r.name))
    (a.out / "summary.json").write_text(json.dumps(allres, ensure_ascii=False, indent=1))
    (a.out / "summary.md").write_text("\n".join(text))
    print("\n".join(text))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
