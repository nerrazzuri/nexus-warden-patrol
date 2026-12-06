#!/usr/bin/env python3
"""R52 (phase 5): production-faithful 2D wall layer + rule-by-rule production 2D check on the STATIONARY query sets.

Why: phase 1 (E-P0-GLOC) fed the production 2D check with a research wall layer: FRONT lidar only, levelled cloud with
a fixed ground height, single scan (S) or a 1-3 s local map (L). On the robot the wall layer comes from
nexwar_localizer.obstacles.Perception: every frame -> SelfCheck ground height -> wall_cells(front) | wall_cells(rear,
only if the rear extrinsic is calibrated) -> OR over WALL_EVERY_S (1 s) -> one `wall` message. The robot's rear lidar
is calibrated (rearcal-dog/lidars.json, calibrated 2026-10-08). The agent only uses a wall scan accumulated while the
robot stood still (obstacles.wall_scan), so only stationary queries are production-relevant.

Arms (same query, same map, same reference pose):
  P_FR  production Perception, front + calibrated rear           <- what the robot does
  P_F   production Perception, front only                         <- isolates the rear lidar
  (phase-1 research S / L are read back from m/<site>/rows_*.jsonl for comparison; no rerun)
Per arm: the production GlobalLocVerifier.verify at the reference pose (first failing rule = what the robot reports)
AND every rule evaluated independently (so a query can fail several), plus the auto-find path
(Matcher.search + decide(soft=True) as runtime._global_find, and soft=False as phase-1 used).
Production modules are imported read-only from this worktree (same blobs as nav-localization-impl@dc82efe8 for
globalloc / prior_verify / obstacles / obsbridge; build39 has NO prior_verify).
Usage: r52_wall.py --map DIR --bag BAG --queries Q_DIR --site NAME --out DIR [--lidars FILE]
"""
from __future__ import annotations

import argparse, asyncio, hashlib, json, math, sys, time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "p0"))
import common as C  # noqa: E402  (production package paths)
import prod2d as P2  # noqa: E402
from nexwar_agent import globalloc as G  # noqa: E402
from nexwar_agent import prior_verify as PV  # noqa: E402
from nexwar_contract.obsbridge import Wall  # noqa: E402
from nexwar_localizer import obstacles as OB  # noqa: E402
from nexwar_localizer.frames import Frames  # noqa: E402
from nexwar_localizer.lidars import load as load_lidars  # noqa: E402

LIDARS = Path("/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/rearcal-dog/lidars.json")


class Cap:
    def __init__(self, clk):
        self.walls, self.clk = [], clk

    def send(self, msg):
        if isinstance(msg, dict) and msg.get("t") == "wall":
            self.walls.append((self.clk(), msg))


def sha16(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16]


def _feed(bag, per, now, t0, t1, rear):
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    import seg_bench as sb
    topics = {"/front_lidar"} | ({"/rear_lidar"} if rear is not None else set())
    with AnyReader([Path(bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cs = [c for c in rd.connections if c.topic in topics]
        for c, t, raw in rd.messages(connections=cs, start=int(t0 * 1e9), stop=int(t1 * 1e9)):
            now[0] = t / 1e9
            pl = sb.cloud_xyz(rd.deserialize(raw, c.msgtype))
            pl = pl[np.isfinite(pl).all(1)]
            if c.topic == "/rear_lidar":
                per.on_rear(pl)
            else:
                per.on_front(pl, t)


def walls_for(bag, t_q, front, rear, pre_s=15.0, post_s=2.5, acc_from_s=1.1):
    """production Perception, two passes:
    1) warm-up over [t-pre, t+post] only to get the production SelfCheck to 'ok' (on the robot it passed at start-up;
       some queries are < 1 s after the bag starts);
    2) a fresh Perception carrying that SelfCheck, fed from t-acc_from_s -> its wall messages [(emit_t, Wall)]."""
    now = [0.0]
    warm = OB.Perception(front, rear=rear, obs=None, clock=lambda: now[0])
    _feed(bag, warm, now, t_q - pre_s, t_q + post_s, rear)
    cap = Cap(lambda: now[0])
    per = OB.Perception(front, rear=rear, obs=cap, clock=lambda: now[0])
    per.check = warm.check
    _feed(bag, per, now, t_q - acc_from_s, t_q + post_s, rear)
    return [(et, Wall(seq=m["seq"], res=m["res"], size=m["size"], bits=m["bits"], frames=m["frames"]))
            for et, m in cap.walls], per.check.check, per.check.height


def rules(m, pts, pose, cands):
    """every production 2D-check rule evaluated on its own (constants from prior_verify / globalloc, unchanged)"""
    near = PV._shifted(pose)
    fits = [m.fit(pts, p) for p in [pose, *near]]
    fit = fits[0]

    def far(c):
        return (math.hypot(c.x - pose[0], c.y - pose[1]) >= G.NMS_M
                or abs(math.remainder(c.yaw - pose[2], 2 * math.pi)) >= math.radians(G.NMS_DEG))
    better = [c for c in cands if far(c) and c.fit - fit >= G.WRONG_GAP]
    rivals = [c for c in cands if far(c) and fit - c.fit < G.RIVAL_GAP]
    sec = PV.sectors(pts)
    r = {"fit": round(fit, 3), "sectors": sec, "n_pts": len(pts), "k": len(cands),
         "R_cover": sec >= PV.MIN_SECTORS,
         "R_fit": fit >= G.TRUST_FIT,
         "R_no_better": not better,
         "R_no_rival": not rivals,
         "R_topk": not (len(cands) >= G.TOP_K and fit - cands[-1].fit < G.RIVAL_GAP),
         "R_near": (fit - max(fits[1:])) >= PV.DEGEN_GAP,
         "near_gap": round(fit - max(fits[1:]), 3),
         "best_far": [round(better[0].x, 1), round(better[0].y, 1), round(better[0].fit, 3)] if better else None,
         "rival": [round(rivals[0].x, 1), round(rivals[0].y, 1), round(rivals[0].fit, 3)] if rivals else None,
         "top1": [round(cands[0].x, 2), round(cands[0].y, 2), round(math.degrees(cands[0].yaw), 1), round(cands[0].fit, 3)]
         if cands else None}
    r["all_rules"] = all(r[k] for k in ("R_cover", "R_fit", "R_no_better", "R_no_rival", "R_topk", "R_near"))
    return r


def auto_find(cands, ref):
    out = {}
    for soft in (True, False):
        best, why = G.decide(cands, soft=soft)
        ok = best is not None
        agree = ok and math.hypot(best.x - ref[0], best.y - ref[1]) <= 0.5 and \
            abs(math.degrees(math.remainder(best.yaw - ref[2], 2 * math.pi))) <= 5.0
        out["soft" if soft else "hard"] = {"accept": ok, "agree": bool(agree), "why": why[:60]}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--site", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--lidars", type=Path, default=LIDARS)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    fr = Frames.load(a.map / "frames.json")
    front = OB.Mount.from_frames(fr)
    lid = load_lidars(a.lidars, up=fr.sensor_up, forward=fr.sensor_forward)
    rear = OB.RearMount(front=front, T_front_rear=lid.T_front_rear, calibrated=bool(lid.calibrated))
    p2 = P2.Prod2D(a.map)
    Q = [json.loads(x) for x in open(a.queries / "queries.jsonl")]
    setup = {"site": a.site, "map": str(a.map), "bag": str(a.bag), "lidars": str(a.lidars),
             "lidars_sha16": sha16(a.lidars), "rear_calibrated": bool(lid.calibrated),
             "floor_pgm_sha16": sha16(a.map / "floor.pgm"), "frames_sha16": sha16(a.map / "frames.json"),
             "queries_sha16": sha16(a.queries / "queries.jsonl"),
             "modules": {n: sys.modules[n].__file__ for n in ("nexwar_agent.globalloc", "nexwar_agent.prior_verify",
                                                               "nexwar_localizer.obstacles", "nexwar_contract.obsbridge")}}
    (a.out / "setup.json").write_text(json.dumps(setup, indent=1))
    with (a.out / "rows.jsonl").open("w") as f:
        for q in Q:
            ref = q["ref2d"][:2] + [math.radians(q["ref2d"][2])]
            row = {"site": a.site, "q": q["q"], "t": q["t"], "ref2d": q["ref2d"]}
            for arm, rr in (("P_FR", rear), ("P_F", None)):
                t1 = time.time()
                ws, check, height = walls_for(a.bag, q["t"], front, rr)
                pick = [(et, w) for et, w in ws if q["t"] - 0.3 <= et <= q["t"] + 2.1]
                if not pick:
                    row[arm] = {"wall": None, "check": check, "n_walls": len(ws)}
                    continue
                et, w = pick[0]
                pts = w.points()
                cands = p2.m.search(pts)
                v = p2.verify(pts, tuple(ref))
                p2._memo.clear()
                row[arm] = {"wall_t": round(et - q["t"], 2), "frames": w.frames, "check": check,
                            "height": None if height is None else round(height, 3),
                            "verify": {"ok": v["ok"], "why": v["why"][:70]}, "rules": rules(p2.m, pts, tuple(ref), cands),
                            "auto": auto_find(cands, ref), "t_s": round(time.time() - t1, 1)}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            print(json.dumps({k: (row[k]["verify"]["ok"] if isinstance(row.get(k), dict) and "verify" in row[k] else
                                  row.get(k) if k in ("q",) else None) for k in ("q", "P_FR", "P_F")}), flush=True)


if __name__ == "__main__":
    main()
