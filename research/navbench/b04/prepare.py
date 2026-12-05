#!/usr/bin/env python3
"""B04 offline single-shot planning benchmark, step 1: map + labelled queries.

- Map: the SAME occupancy the production nav2bridge publishes on /map (``nav2bridge.occupancy``: floor free/blocked
  with unknown = blocked, curb = 70, no keep-outs here) written as a map_server 'raw' pgm so Nav2 sees identical values.
- Queries: random start/goal pairs labelled by the independent oracle (research/navbench/cspace_oracle.py) at two
  footprint levels: PHYSICAL (body+0.05/side = 1.03x0.58, what the Nav2 footprint uses) and POLICY (body+0.15/side =
  1.23x0.78, production route_check floor ROUTE_MARGIN_MIN=0.10 on top of the base footprint).
  The policy label is the reference for "should the system accept this goal".

Research only; nothing here is used by production.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path.insert(0, str(HERE.parents[1]))
for p in ("packages/contract/src", "packages/localizer/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / p))

from cspace_oracle import Grid, Oracle, coarsen  # noqa: E402

LEVELS = {"physical": (0.515, 0.29), "policy": (0.615, 0.39)}


def write_raw_map(occ_bottom_up: np.ndarray, res: float, origin, out: Path) -> None:
    from PIL import Image
    img = np.flipud(occ_bottom_up).astype(np.uint8)              # top row = max y
    img[img > 100] = 100
    Image.fromarray(img, mode="L").save(out / "map.pgm")
    (out / "map.yaml").write_text(
        f"image: map.pgm\nmode: raw\nresolution: {res}\norigin: [{origin[0]}, {origin[1]}, 0.0]\n"
        f"negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--map-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--starts", type=int, default=8)
    ap.add_argument("--per-start", type=str, default="pass:6,reject:3,undetermined:2")
    ap.add_argument("--res", type=float, default=0.1)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(a.seed)
    t0 = time.time()
    from nexwar_localizer.nav2bridge import occupancy
    occ, res, origin = occupancy(a.map_dir, [])
    write_raw_map(occ, res, origin, a.out)
    blocked = (occ == 100)                                       # rows bottom-up (y), cols x
    fine = Grid(blocked.T.copy(), float(res), np.array(origin, float))
    curb = (occ == 70).T.copy()
    g = coarsen(fine, a.res)
    oracles = {k: Oracle(g, hl, hw) for k, (hl, hw) in LEVELS.items()}
    t_or = time.time() - t0
    want = {k: int(v) for k, v in (s.split(":") for s in a.per_start.split(","))}
    pol, phy = oracles["policy"], oracles["physical"]
    lab_pol = pol.relaxed_labels()
    point_free = ~g.occ
    queries = []
    # starts: cells where the POLICY footprint fits at some lattice heading (realistic robot standing spots)
    fits = np.stack(pol.free16).any(0)
    cand = np.argwhere(fits)
    rng.shuffle(cand)
    used = 0
    for (i, j) in cand:
        if used >= a.starts:
            break
        m0 = [m for m in range(16) if pol.free16[m][i, j]]
        mstart = int(rng.choice(m0))
        sx, sy = g.to_world(i, j)
        syaw = pol.h16[mstart]
        R, it = pol.strict_reach(sx, sy, syaw)
        reach = R.any(0)
        if reach.sum() < 200:                   # tiny pocket: skip as a start
            continue
        used += 1
        comp = set(int(v) for v in np.unique(lab_pol[:, i, j]) if v > 0)
        relaxed_conn = np.isin(lab_pol, list(comp)).any(0) if comp else np.zeros_like(point_free)
        pools = {
            "pass": np.argwhere(reach),
            "reject": np.argwhere(point_free & ~relaxed_conn),
            "undetermined": np.argwhere(relaxed_conn & ~reach & point_free),
        }
        for lab, n in want.items():
            pool = pools[lab]
            if len(pool) == 0:
                continue
            for k in rng.choice(len(pool), size=min(n, len(pool)), replace=False):
                gi, gj = pool[k]
                gx, gy = g.to_world(gi, gj)
                ms = [m for m in range(16) if R[m, gi, gj]] if lab == "pass" else list(range(16))
                gyaw = pol.h16[int(rng.choice(ms))]
                # physical-level label for the same query (diagnostic)
                cs, cg = phy.relaxed_component(sx, sy), phy.relaxed_component(gx, gy)
                phy_lab = "SHOULD_REJECT" if not (cs & cg) else "connected_relaxed"
                queries.append({"id": f"q{len(queries):04d}", "start": [round(sx, 3), round(sy, 3), round(syaw, 4)],
                                "goal": [round(gx, 3), round(gy, 3), round(gyaw, 4)],
                                "label_policy": {"pass": "SHOULD_PASS", "reject": "SHOULD_REJECT",
                                                 "undetermined": "UNDETERMINED"}[lab],
                                "label_physical": phy_lab,
                                "goal_on_curb": bool(curb[int((gx - origin[0]) / res), int((gy - origin[1]) / res)]),
                                "straight_m": round(math.hypot(gx - sx, gy - sy), 2)})
    meta = {"map_dir": str(a.map_dir), "oracle_res": a.res, "levels": LEVELS, "seed": a.seed,
            "starts": used, "n_queries": len(queries), "oracle_build_s": round(t_or, 1),
            "total_s": round(time.time() - t0, 1), "map_shape_fine": list(occ.shape), "res_fine": res,
            "policy_relaxed_shrink_m": round(pol.shrink, 3)}
    (a.out / "queries.json").write_text(json.dumps({"meta": meta, "queries": queries}, indent=1))
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
