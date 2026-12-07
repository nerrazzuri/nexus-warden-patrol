#!/usr/bin/env python3
"""R75 offline trigger self-check (Phase 7A prereg R75 design; NOT an injection run).
Replays the event trigger of the planned in-motion injection over EXISTING bench tick records (R64 runs, read-only)
to get the coverage matrix / denominators: for each run, does a trigger of each motion class fire and at which tick.
(Whether a grant existed at that moment is checked by the live trigger from the agent object; not done here.)
Trigger (bench truth `ex` = executed velocity, independent of the agent under test), K consecutive ticks:
  forward   ex_vx >= 0.15 m/s
  reverse   ex_vx <= -0.10 m/s
  turn      |ex_wz| >= 0.30 rad/s and |ex_vx| < 0.05
  recovery  same as reverse/turn but the sent command source is not Nav2 (src_of == agent_or_capped)
First firing per class only.  K = 3 (0.3 s).
Usage: r75_trigger.py RUNDIR [RUNDIR ...] [--k 3]"""
import argparse, gzip, json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p6"))
from r64_judge import src_of  # noqa: E402

CLS = {
    "forward": lambda t, s: t["ex"][0] >= 0.15,
    "reverse": lambda t, s: t["ex"][0] <= -0.10,
    "turn": lambda t, s: abs(t["ex"][1]) >= 0.30 and abs(t["ex"][0]) < 0.05,
    "recovery": lambda t, s: (t["ex"][0] <= -0.10 or (abs(t["ex"][1]) >= 0.30 and abs(t["ex"][0]) < 0.05))
    and s == "agent_or_capped",
}


def fire(T, k):
    out = {}
    for c, f in CLS.items():
        run = 0
        for i, t in enumerate(T):
            if t.get("ex") and f(t, src_of(t)):
                run += 1
                if run >= k:
                    out[c] = i
                    break
            else:
                run = 0
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--k", type=int, default=3)
    a = ap.parse_args()
    for d in map(Path, a.dirs):
        if not (d / "cl.json").exists():
            continue
        r = json.load(open(d / "cl.json"))["results"][0]
        T = json.load(gzip.open(d / "cl.ticks.json.gz")).get(f"{r['scenario']}#{r['seed']}", [])
        f = fire(T, a.k)
        print(json.dumps({"dir": "/".join(d.parts[-3:]), "scenario": r["scenario"], "seed": r["seed"],
                          "ticks": len(T), "fires": f}, ensure_ascii=False))


if __name__ == "__main__":
    main()
