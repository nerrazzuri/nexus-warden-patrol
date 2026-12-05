#!/usr/bin/env python3
"""Diagnostic for R-SF1 (watch): what triggers the intrusion detector on REAL grids while the robot stands still.
Feeds one E-B01-BAND cache (grids + odometry) into a production ObstacleView with the research 'watch' policy and,
after every frame, reads the tracker: number of 'new' / 'moving' clusters within WATCH_R_M, their size (cells) and
speed. No truth -> this explains the trigger rate; it is not a false-alarm rate and nothing here is tuned.
"""
from __future__ import annotations

import csv, json, math, os, sys
from collections import Counter

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "b01"))
import band_cached as BC                      # noqa: E402
import nexwar_agent.obstacles as obs          # noqa: E402
from nexwar_contract.obsbridge import Grid, pack_bits   # noqa: E402
import sf_policies as SFP                     # noqa: E402

SFP.install_watch(obs)


def main(d, out):
    z = np.load(os.path.join(d, "grids.npz"))
    meta = json.load(open(os.path.join(d, "meta.json")))
    size, res = int(z["size"]), float(z["res"])
    b0 = float(meta["bag_start_rx"])
    ticks = list(csv.DictReader(open(os.path.join(d, "ticks.csv"))))
    clk = BC.Clock()
    v = obs.ObstacleView(monotonic=clk)
    v.band_policy = "watch"
    v.on_connect()
    gt = z["t"] + b0
    n = size * size
    gi = 0
    frames = standing = trig = 0
    kinds = Counter()
    sizes, speeds = [], []
    for row in ticks:
        T = float(row["t_rx"])
        clk.t = T
        v.note_odom(float(row["x"]), float(row["y"]), float(row["yaw"]))
        while gi < len(gt) and gt[gi] <= T:
            clk.t = gt[gi]
            chk = str(z["check"][gi])
            G = Grid(seq=int(z["seq"][gi]), stamp_ns=0, res=res, size=size,
                     occ=pack_bits(np.unpackbits(z["occ"][gi])[:n].tobytes(), size),
                     known=pack_bits(np.unpackbits(z["known"][gi])[:n].tobytes(), size),
                     suspect=pack_bits(np.unpackbits(z["sus"][gi])[:n].tobytes(), size),
                     rear=bool(z["rear"][gi]), rear_cal=bool(z["rear"][gi]),
                     check=chk if chk in ("ok", "initializing") else "initializing")
            v.on_grid(G)
            gi += 1
            if not v.frames or not hasattr(v, "_watch_tr"):
                continue
            frames += 1
            if clk.t - v._still_since < 1.0:
                continue
            standing += 1
            tr = v._watch_tr
            x, y = v.frames[0].pose[0], v.frames[0].pose[1]
            near_m = [c for c in tr.movers if SFP._min_dist(c[4], x, y) <= SFP.WATCH_R_M]
            near_n = [c for c in tr.new_clusters if SFP._min_dist(c[2], x, y) <= SFP.WATCH_R_M]
            if near_m or near_n:
                trig += 1
            kinds.update({"moving": len(near_m), "new": len(near_n)})
            sizes += [len(c[4]) for c in near_m] + [len(c[2]) for c in near_n]
            speeds += [math.hypot(c[2], c[3]) for c in near_m]
    q = lambda a, p: round(float(np.percentile(a, p)), 2) if len(a) else None
    r = {"bag": os.path.basename(d.rstrip("/")), "frames": frames, "standing_frames": standing,
         "standing_frames_with_trigger": trig,
         "trigger_share_of_standing_frames": round(trig / standing, 3) if standing else None,
         "clusters_by_kind": dict(kinds),
         "cluster_cells_p50_p90": [q(sizes, 50), q(sizes, 90)],
         "cells_le_3_share": round(float(np.mean(np.array(sizes) <= 3)), 3) if sizes else None,
         "moving_speed_mps_p50_p90": [q(speeds, 50), q(speeds, 90)]}
    print(json.dumps(r))
    json.dump(r, open(out, "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
