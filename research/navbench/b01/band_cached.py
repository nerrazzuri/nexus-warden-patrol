#!/usr/bin/env python3
"""Guard-only replay from E-B01-BAND caches (grids.npz + ticks.csv): no perception, cheap.

Re-feeds the cached perception grids and per-tick odometry into PRODUCTION ``ObstacleView`` /
``ObstacleGuard`` and re-runs the bridge's guard step (``band_replay.gate``) for:

- legacy / strict / sealed (production policies) -- compared with the outcomes recorded by the full
  replay to validate this cheaper path (stamp_ns is not cached, so frame acquisition uses the fixed
  latency; small differences are expected and reported);
- research-only candidate rules for SF9, composed from the production views (NOT production code):
  ``dep``  = legacy, except a turn-like command (in-place, or arc radius < body corner radius) issued
             after the robot has stood still >= DEP_STILL_S is judged by the strict view;
  ``turn`` = legacy, except every turn-like command is judged by the strict view.

Output: per-channel stop seconds per km vs legacy, and events (stop runs) per km.
"""
from __future__ import annotations

import argparse, csv, json, math, os, sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.environ.get("NAVBENCH_SRC") or os.path.abspath(os.path.join(HERE, "..", "..", ".."))
for p in ("packages/robot-agent/src", "packages/contract/src"):
    sys.path.insert(0, os.path.join(REPO, p))
sys.path.insert(0, HERE)

from nexwar_agent.obstacles import ObstacleGuard, ObstacleView                # noqa: E402
from nexwar_contract.obsbridge import Grid, pack_bits                          # noqa: E402
from band_replay import gate, PROBES, STILL_V, STILL_W, TICK_S                 # noqa: E402

POLICIES = ("legacy", "strict", "sealed")
CORNER = math.hypot(0.465 + 0.05, 0.24 + 0.05)
DEP_STILL_S = 3.0


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def turn_like(vx, wz):
    if abs(wz) < STILL_W:
        return False
    return abs(vx) < STILL_V or abs(vx / wz) < CORNER


def run(d: str, channels):
    z = np.load(os.path.join(d, "grids.npz"))
    meta = json.load(open(os.path.join(d, "meta.json")))
    size, res = int(z["size"]), float(z["res"])
    b0 = float(meta["bag_start_rx"])
    rear_cal = bool(meta.get("rear_calibrated"))
    ticks = list(csv.DictReader(open(os.path.join(d, "ticks.csv"))))
    clk = Clock()
    views = {}
    for p in POLICIES:
        v = ObstacleView(monotonic=clk)
        v.band_policy = p
        v.on_connect()
        views[p] = v
    guard = ObstacleGuard()
    gt = z["t"] + b0
    gi = 0
    n = size * size
    last = {c: (0.0, 0.0) for c in channels}
    still_since = None
    prev_xy = None
    out = {c: {k: [] for k in POLICIES + ("dep", "turn")} for c in channels}
    agree = {c: {p: [0, 0] for p in POLICIES} for c in channels}
    dist = 0.0
    for row in ticks:
        T = float(row["t_rx"])
        while gi < len(gt) and gt[gi] <= T:
            clk.t = gt[gi]
            chk = str(z["check"][gi])
            G = Grid(seq=int(z["seq"][gi]), stamp_ns=0, res=res, size=size,
                     occ=pack_bits(np.unpackbits(z["occ"][gi])[:n].tobytes(), size),
                     known=pack_bits(np.unpackbits(z["known"][gi])[:n].tobytes(), size),
                     suspect=pack_bits(np.unpackbits(z["sus"][gi])[:n].tobytes(), size),
                     rear=bool(z["rear"][gi]), rear_cal=rear_cal and bool(z["rear"][gi]),
                     check=chk if chk in ("ok", "initializing") else "initializing")
            for v in views.values():
                v.on_grid(G)
            gi += 1
        clk.t = T
        x, y, yaw = float(row["x"]), float(row["y"]), float(row["yaw"])
        v_meas, w_meas = float(row["v_meas"]), float(row["w_meas"])
        for v in views.values():
            v.note_odom(x, y, yaw)
        if prev_xy is not None:
            dist += math.hypot(x - prev_xy[0], y - prev_xy[1])
        moving = abs(v_meas) >= STILL_V or (prev_xy is not None and math.hypot(x - prev_xy[0], y - prev_xy[1]) > 0.02)
        if moving or still_since is None:
            still_since = T if not moving else None
        prev_xy = (x, y)
        pose = (x, y, yaw)
        for c in channels:
            if c == "odo":
                cv = (v_meas, w_meas) if (abs(v_meas) >= STILL_V or abs(w_meas) >= STILL_W) else (0.0, 0.0)
                lst = cv
            elif c == "cmd":
                if row.get("cmd_vx", "") in ("", None):
                    continue
                cv = (float(row["cmd_vx"]), float(row["cmd_wz"]))
                lst = last[c]
                last[c] = cv
            else:
                cv = tuple(PROBES[c])
                lst = cv
            res_p = {}
            for p, view in views.items():
                o, _, _ = gate(guard, view, cv[0], cv[1], v_meas, w_meas, pose, lst)
                res_p[p] = o
                rec = row.get(f"{c}.{p}")
                if rec:
                    agree[c][p][0] += int(rec == o)
                    agree[c][p][1] += 1
            stood = still_since is not None and T - still_since >= DEP_STILL_S
            tl = turn_like(*cv)
            res_p["turn"] = res_p["strict"] if tl else res_p["legacy"]
            res_p["dep"] = res_p["strict"] if (tl and stood) else res_p["legacy"]
            for k, o in res_p.items():
                out[c][k].append(o.startswith("stop"))
    km = dist / 1000.0
    summ = {"dist_m": round(dist, 1), "ticks": len(ticks), "channels": {}}
    for c in channels:
        s = {}
        for k, arr in out[c].items():
            a = np.array(arr, bool)
            leg = np.array(out[c]["legacy"], bool)
            extra = a & ~leg
            runs = int(np.sum(extra[1:] & ~extra[:-1]) + (extra[0] if len(extra) else 0))
            s[k] = {"stop_s_per_km": round(a.sum() * TICK_S / km, 1),
                    "extra_vs_legacy_s_per_km": round(extra.sum() * TICK_S / km, 1),
                    "extra_events_per_km": round(runs / km, 1),
                    "stop_ticks": int(a.sum())}
        s["agreement_with_full_replay"] = {p: (round(a / b, 4) if b else None)
                                           for p, (a, b) in agree[c].items()}
        summ["channels"][c] = s
    return summ


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--channels", default="odo,cmd,TL05,TR05")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = {}
    for d in a.dirs:
        name = os.path.basename(d.rstrip("/"))
        res[name] = run(d, a.channels.split(","))
        print(name, json.dumps(res[name]["channels"].get("odo", {}), ensure_ascii=False))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    import nexwar_agent.obstacles as _o
    json.dump({"dep_still_s": DEP_STILL_S, "corner_m": CORNER, "results": res,
               "source_obstacles_py": os.path.abspath(_o.__file__),
               "has_depart_rule": hasattr(_o, "DEPART_STILL_S")}, open(a.out, "w"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
