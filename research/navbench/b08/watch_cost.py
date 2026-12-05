#!/usr/bin/env python3
"""R-SF1 cost side of the research ``watch`` band policy, on REAL perception grids (E-B01-BAND caches: three field bags,
production ObstacleView / ObstacleGuard, guard-only replay = research/navbench/b01/band_cached.py).

Adds ``watch`` (research/navbench/b08/sf_policies.py) next to legacy / strict / sealed / dep / turn and reports, per
channel, stop seconds per km and extra stops vs legacy -- the same cost metric as E-B01-BAND-01..03.
Also reports how often watch saw an INTRUSION while the robot stood still (per standing minute): on real grids there is
no truth about people in the blind band, so this is a trigger-rate proxy, not a false-alarm rate.
"""
from __future__ import annotations

import argparse, csv, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "b01"))
import band_cached as BC                      # noqa: E402  (sets sys.path for the production packages)
import nexwar_agent.obstacles as obs          # noqa: E402
import sf_policies as SFP                     # noqa: E402

SFP.install_watch(obs)
BC.POLICIES = ("legacy", "strict", "sealed", "watch")
STAND = {"n": 0}
_og = obs.ObstacleView.on_grid


def _on_grid(self, g):
    # count intrusions detected while the robot has stood still >= 1 s (watch only; sf_policies.py not modified)
    n0 = SFP.STATS["intrusions"]
    out = _og(self, g)
    if self.band_policy == "watch" and SFP.STATS["intrusions"] > n0 and self.monotonic() - self._still_since >= 1.0:
        STAND["n"] += 1
    return out


obs.ObstacleView.on_grid = _on_grid


def standing_minutes(d):
    ticks = list(csv.DictReader(open(os.path.join(d, "ticks.csv"))))
    st, prev = 0.0, None
    for r in ticks:
        T = float(r["t_rx"])
        if prev is not None:
            moving = abs(float(r["v_meas"])) >= BC.STILL_V or abs(float(r["w_meas"])) >= BC.STILL_W
            if not moving:
                st += T - prev
        prev = T
    return st / 60.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--channels", default="odo,cmd,TL05,TR05")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {}
    for d in a.dirs:
        name = os.path.basename(d.rstrip("/"))
        i0, s0 = SFP.STATS["intrusions"], STAND["n"]
        r = BC.run(d, a.channels.split(","))
        n_int = SFP.STATS["intrusions"] - i0
        sm = standing_minutes(d)
        r["watch_intrusions"] = n_int
        r["watch_intrusions_standing"] = STAND["n"] - s0
        r["watch_intrusions_standing_per_min"] = round((STAND["n"] - s0) / sm, 2) if sm > 0 else None
        r["standing_min"] = round(sm, 2)
        res[name] = r
        print(name, "odo:", {k: r["channels"]["odo"][k]["extra_vs_legacy_s_per_km"] for k in r["channels"]["odo"]
                             if isinstance(r["channels"]["odo"][k], dict) and "extra_vs_legacy_s_per_km" in r["channels"]["odo"][k]},
              "intrusions", n_int, "standing", STAND["n"] - s0, "standing_min", round(sm, 1), flush=True)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump({"note": "watch_intrusions = whole bag; _standing = detected while stood >= 1 s (the only state where "
                       "watch changes decisions). No truth: trigger rate, not false-alarm rate.",
               "watch_params": {"WATCH_R_M": SFP.WATCH_R_M, "WATCH_MIN_CELLS": SFP.WATCH_MIN_CELLS,
                                "YIELD_MIN_V": SFP.YIELD_MIN_V, "ASSOC_M": SFP.ASSOC_M},
               "results": res, "source_obstacles_py": os.path.abspath(obs.__file__)},
              open(a.out, "w"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
