#!/usr/bin/env python3
"""R53 (phase 5): U3 -> the PRODUCTION chain, offline. Per stationary query:
  init sources
    u3      seed = phase-1 pooled U3 best (frozen rows_L, only if the 3D gate accepted it: tau 0.7, amb <= 0.9)
    auto    production auto-find on the PRODUCTION wall layer (R52 P_FR: Perception front + calibrated rear, 1 s OR)
            + Matcher.search + decide(soft=True) (runtime._global_find)
    prior3  operator prior: reference + 3 m (fixed direction per query) + 15 deg (as phase-1 T0)
  engine    Super-LIO relocation_node (field build f89f48d, read-only) + production config, nexwar_localizer.replay at
            1x on [t-1 s, t+30 s]; sqlite bags sliced with tools/bag_slice.py, MCAP bags with r53_mcap_slice.py
            (byte-identical, verified per slice; a failed verification -> stage 'blocked_slice', no run)
  trust     first converged pose (~0.5 s after the first published pose): production MapFit quality5 and the
            production 2D check (GlobalLocVerifier) on the PRODUCTION wall layer at that time (P_FR) and on the phase-1
            research proxy (front-only levelled scan) for comparison
  compare   reference (window registration; NOT independent truth); for POC the R51 production-track status is
            attached later by the summary.
Same load gate as phase-1 T0 (1-min load < 12, no X2 mj_eval); rows carry load_contaminated.
Usage: r53_chain.py --map M --bag B --ref REF --queries Q --rows ROWS_L --out O --modes u3,auto,prior3
"""
from __future__ import annotations

import argparse, json, math, shutil, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "p0"))
sys.path.insert(0, str(HERE.parent))
import common as C  # noqa: E402
import evaluate as E  # noqa: E402
import t0_chain as T0  # noqa: E402
import r52_wall as RW  # noqa: E402
import r53_mcap_slice as MS  # noqa: E402
from prod2d import Prod2D, wall_points  # noqa: E402
from nexwar_agent import globalloc as G  # noqa: E402
from nexwar_localizer import obstacles as OB  # noqa: E402
from nexwar_localizer.frames import Frames  # noqa: E402
from nexwar_localizer.lidars import load as load_lidars  # noqa: E402


def is_mcap(bag: Path) -> bool:
    return bool(list(Path(bag).glob("*.mcap")))


def prod_wall(bag, t, front, rear):
    ws, check, _ = RW.walls_for(bag, t, front, rear)
    pick = [(et, w) for et, w in ws if t - 0.3 <= et <= t + 2.1]
    return (pick[0][1].points(), check) if pick else (None, check)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--ref", type=Path, required=True)
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--rows", type=Path, required=True, help="phase-1 m/<site>/rows_L.jsonl (frozen U3)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--modes", default="u3,auto,prior3")
    ap.add_argument("--qs", default="", help="optional comma list of query ids (scope cut); default all")
    ap.add_argument("--scratch", type=Path, default=Path("/media/liang/E/navbench-wt/tmp-r53"))
    a = ap.parse_args()
    from nexwar_localizer.core import SLIO_QUALITY
    fr = Frames.load(a.map / "frames.json")
    front = OB.Mount.from_frames(fr)
    lid = load_lidars(RW.LIDARS, up=fr.sensor_up, forward=fr.sensor_forward)
    rear = OB.RearMount(front=front, T_front_rear=lid.T_front_rear, calibrated=bool(lid.calibrated))
    meta = [json.loads(x) for x in open(a.queries / "queries.jsonl")]
    if a.qs:
        keep = {int(x) for x in a.qs.split(",")}
        meta = [m for m in meta if int(m["q"]) in keep]
    rows = {json.loads(x)["q"]: json.loads(x) for x in open(a.rows)}
    ref_at = T0.ref_fn(a.ref)
    p2 = Prod2D(a.map)
    mount = C.mount_of(a.map)
    a.out.mkdir(parents=True, exist_ok=True)
    a.scratch.mkdir(parents=True, exist_ok=True)
    fo = a.out / "r53.jsonl"
    done = {(r["q"], r["mode"]) for r in (json.loads(x) for x in open(fo))} if fo.exists() else set()
    dirs = np.random.default_rng(7).uniform(0, 2 * math.pi, 10000)       # same prior3 directions as phase-1 T0
    mc = is_mcap(a.bag)
    print(json.dumps({"superlio_root": str(T0.SLIO_ROOT), "cfg": str(T0.SLIO_CFG), "queries": len(meta), "mcap": mc,
                      "quality_scale": str(SLIO_QUALITY), "lidars": str(RW.LIDARS)}), flush=True)
    for q in meta:
        xr, yr, ywr = q["ref2d"]
        modes = {}
        if "u3" in a.modes:
            r = rows.get(q["q"])
            p = E.pool(r, E.POOLS["U3"]) if r else None
            j = E.judge(dict(r, U3=p), "U3", E.FROZEN_TAU) if p else None
            ok = bool(j and j["acc3"])
            modes["u3"] = (((p["best"][0], p["best"][1], math.radians(p["best"][2])) if ok else None),
                           {"u3": p and {"best": p["best"], "inlier": p["inlier"], "amb": p["amb"]}, "u3_acc3": ok})
        if "auto" in a.modes:
            pts, check = prod_wall(a.bag, q["t"], front, rear)
            if pts is None:
                modes["auto"] = (None, {"why": f"no production wall ({check})"})
            else:
                try:
                    cands = p2.m.search(pts)
                except G.GlobalLocError:
                    cands = []
                best, why = G.decide(cands, soft=True)
                modes["auto"] = (None if best is None else (best.x, best.y, best.yaw),
                                 {"why": why[:80], "fit": None if best is None else round(best.fit, 3)})
        if "prior3" in a.modes:
            d = dirs[q["q"]]
            modes["prior3"] = ((xr + 3 * math.cos(d), yr + 3 * math.sin(d), math.radians(ywr + 15.0)), {})
        for mode, (init, info) in modes.items():
            if (q["q"], mode) in done:
                continue
            row = {"q": q["q"], "mode": mode, "t": q["t"], "ref2d": q["ref2d"], **info,
                   "init": None if init is None else [round(init[0], 2), round(init[1], 2), round(math.degrees(init[2]), 1)]}
            if init is None:
                row["stage"] = "no_seed"
            else:
                tq = int(q["t"] * 1e9)
                sl = a.scratch / f"q{q['q']}_{mode}"
                wk = a.scratch / f"w{q['q']}_{mode}"
                shutil.rmtree(sl, ignore_errors=True)
                shutil.rmtree(wk, ignore_errors=True)
                try:
                    if mc:
                        v = MS.slice_mcap(a.bag, sl, tq - int(1e9), tq + int(30e9))
                        row["slice"] = v
                        if not v["ok"]:
                            row["stage"] = "blocked_slice"
                            raise StopIteration
                    else:
                        T0.slice_bag(a.bag, sl, tq - int(1e9), tq + int(30e9))
                    off = T0.stamp_offset(sl)
                    row["gate_wait_s"] = T0.wait_quiet()
                    la0 = T0.busy()
                    r = T0.run_one(sl, a.map, init, wk)
                    la1 = T0.busy()
                    row["load"] = [la0[0], la1[0]]
                    row["load_contaminated"] = bool(la1[0] >= T0.LOAD_MAX or la1[1] or la0[1])
                    row["wall_s"], row["attempts"] = r["wall_s"], r["attempts"]
                    fr_ = [f for f in r["frames"] if f.stamp > 0]
                    row["n_poses"] = len(fr_)
                    if fr_:
                        f0 = fr_[min(4, len(fr_) - 1)]
                        x, y, yw = fr.to_map2d(f0.p, f0.q)
                        row["pose"] = [round(x, 3), round(y, 3), round(math.degrees(yw), 2)]
                        row["quality5"] = [round(f.quality, 3) for f in fr_[:5]]
                        tpose = f0.stamp + off if off is not None else None
                        row["t_first_s"] = round(fr_[0].stamp + off - q["t"], 2) if off is not None else None
                        Tr = ref_at(int(tpose * 1e9)) if tpose is not None else None
                        if Tr is not None:
                            rx, ry, ryw = C.T_xyyaw(Tr)
                            row["ref_at_pose"] = [round(rx, 3), round(ry, 3), round(ryw, 2)]
                            row["err"] = [round(math.hypot(x - rx, y - ry), 3), round(abs(C.wrap(math.degrees(yw) - ryw)), 2)]
                        if tpose is not None:
                            wp, chk = prod_wall(a.bag, tpose, front, rear)
                            row["prod2d_PFR"] = None if wp is None else p2.verify(wp, (x, y, yw))
                            p2._memo.clear()
                            best_scan = None
                            for ts, pb in C.lidar_scans(sl, mount, every_s=0.0):
                                if best_scan is None or abs(ts - tpose * 1e9) < abs(best_scan[0] - tpose * 1e9):
                                    best_scan = (ts, pb)
                            if best_scan is not None:
                                Slev, _L = C.level_scan(best_scan[1])
                                if Slev is not None:
                                    row["prod2d_proxy"] = p2.verify(wall_points(Slev), (x, y, yw))
                                    p2._memo.clear()
                    row["stage"] = "ran"
                except StopIteration:
                    pass
                except Exception as e:  # noqa: BLE001
                    row["stage"] = "error"
                    row["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                finally:
                    shutil.rmtree(sl, ignore_errors=True)
                    if wk.exists():
                        for x_ in ("superlio.log", "play.log"):
                            if (wk / x_).exists():
                                (a.out / "logs").mkdir(exist_ok=True)
                                shutil.copy(wk / x_, a.out / "logs" / f"q{q['q']}_{mode}_{x_}")
                    shutil.rmtree(wk, ignore_errors=True)
            with fo.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(q["q"], mode, row.get("stage"), row.get("err"), (row.get("prod2d_PFR") or {}).get("ok"),
                  (row.get("prod2d_proxy") or {}).get("ok"), flush=True)


if __name__ == "__main__":
    main()
