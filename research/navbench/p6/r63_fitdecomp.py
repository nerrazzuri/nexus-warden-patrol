#!/usr/bin/env python3
"""R63 (stage 6) low-load re-check: WHY does the production 2D check reject R53 poses that agree with the reference?
Paired decomposition on the SAME production wall layer (nexwar_localizer Perception, front + calibrated rear, 1 s OR,
built exactly as r52_wall.walls_for) and the SAME map, for R53 u3 rows that stayed still until the pose (pre-registered
R53 STILL_until_pose subset; moved rows are listed apart, never used):

  score      production Matcher.fit (sigma 0.10) at the R53 converged pose and at the query reference
  pose       best production fit in a small window around the converged pose (+-0.30 m step 0.05, +-3 deg step 0.5):
             if it reaches TRUST_FIT the rejection is a pose-precision / frame mismatch between the 3D pose and the 2D
             map, not a wrong place.  The argmax offset is reported (systematic offset = frame / map-alignment issue)
  map repr.  the same fit formula with sigma 0.20 / 0.30 (map nearness), same points, same pose
  clutter    per wall point distance to the nearest occupied cell at the converged pose: fraction > 0.3 / > 0.5 m
             (points the map cannot explain: people, furniture, glass, coverage) and the fit over explained points only
TRUST_FIT (0.55) and every production constant stay unchanged; nothing here is a proposed production change.
Read-only production modules from this worktree (blobs identical to nav-localization-impl@d0dcb666; build39 differs).
Usage: r63_fitdecomp.py --site SITE --map DIR --bag BAG --out FILE
"""
from __future__ import annotations

import argparse, json, math, sys
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "p0"))
sys.path.insert(0, str(HERE.parents[1] / "p5"))
import common as C  # noqa: E402,F401  (production package paths)
import prod2d as P2  # noqa: E402
import r52_wall as W  # noqa: E402
import r53_summary as S53  # noqa: E402
from nexwar_agent import globalloc as G  # noqa: E402
from nexwar_localizer import obstacles as OB  # noqa: E402
from nexwar_localizer.frames import Frames  # noqa: E402
from nexwar_localizer.lidars import load as load_lidars  # noqa: E402

RN = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark")


def fit_with(m, near, q, x, y, yaw):
    p = q @ G._rot(yaw).T
    h, w = near.shape
    c = np.floor((p[:, 0] + x - m.origin[0]) / m.res).astype(int)
    r = np.floor((p[:, 1] + y - m.origin[1]) / m.res).astype(int)
    ok = (r >= 0) & (r < h) & (c >= 0) & (c < w)
    v = np.zeros(len(q))
    v[ok] = near[r[ok], c[ok]]
    return v, ok, r, c


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    fr = Frames.load(a.map / "frames.json")
    front = OB.Mount.from_frames(fr)
    lid = load_lidars(W.LIDARS, up=fr.sensor_up, forward=fr.sensor_forward)
    rear = OB.RearMount(front=front, T_front_rear=lid.T_front_rear, calibrated=bool(lid.calibrated))
    p2 = P2.Prod2D(a.map)
    m = p2.m
    near = {0.1: m.fine, 0.2: G._near(m.occ, m.res, 0.2), 0.3: G._near(m.occ, m.res, 0.3)}
    dist = distance_transform_edt(~m.occ) * m.res
    still = S53.still_fn(a.site)
    rows = [json.loads(x) for x in open(RN / "p5/r53" / a.site / "r53.jsonl")]
    rows = [r for r in rows if r["mode"] == "u3" and r.get("stage") == "ran" and r.get("pose") and not r.get("load_contaminated")]
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w") as f:
        for r in rows:
            st = still(r)
            o = {"site": a.site, "q": r["q"], "still": st, "pose": r["pose"], "ref2d": r["ref2d"]}
            if not st:
                o["skipped"] = "moved_before_pose_or_unknown"
                f.write(json.dumps(o) + "\n")
                continue
            ws, check, height = W.walls_for(a.bag, r["t"], front, rear)
            pick = [(et, w) for et, w in ws if r["t"] - 0.3 <= et <= r["t"] + 2.1]
            if not pick:
                o["skipped"] = f"no_wall check={check}"
                f.write(json.dumps(o) + "\n")
                continue
            et, w = pick[0]
            pts = w.points()
            q = m._clean(pts)
            x, y, yd = r["pose"]
            yaw = math.radians(yd)
            v = p2.verify(pts, (x, y, yaw))
            p2._memo.clear()
            fits = {}
            for s, nr in near.items():
                fits[f"s{s}"] = round(float(fit_with(m, nr, q, x, y, yaw)[0].sum() / len(q)), 3)
            xr, yr, ydr = r["ref2d"]
            fit_ref = round(m.fit(pts, (xr, yr, math.radians(ydr))), 3)
            best = (-1.0, 0, 0, 0)
            for dx in np.arange(-0.3, 0.301, 0.05):
                for dy in np.arange(-0.3, 0.301, 0.05):
                    for da in np.arange(-3.0, 3.01, 0.5):
                        fv = m.fit(pts, (x + dx, y + dy, yaw + math.radians(da)))
                        if fv > best[0]:
                            best = (fv, dx, dy, da)
            vv, ok, rr, cc = fit_with(m, m.fine, q, x, y, yaw)
            d = np.full(len(q), np.inf)
            d[ok] = dist[rr[ok], cc[ok]]
            expl = d <= 0.5
            o.update({"wall_t": round(et - r["t"], 2), "n_pts": int(len(q)), "sectors": v["sectors"],
                      "verify_ok": v["ok"], "why": v["why"][:40],
                      "fit": fits, "fit_ref": fit_ref,
                      "local_opt": {"fit": round(best[0], 3), "dx": round(best[1], 2), "dy": round(best[2], 2), "dyaw": best[3]},
                      "clutter": {"gt0.3": round(float(np.mean(d > 0.3)), 3), "gt0.5": round(float(np.mean(d > 0.5)), 3),
                                  "off_map": round(float(np.mean(~ok)), 3),
                                  "fit_explained": round(float(vv[expl].mean()), 3) if expl.any() else None,
                                  "d_med_explained": round(float(np.median(d[expl])), 3) if expl.any() else None}})
            f.write(json.dumps(o) + "\n")
            f.flush()
            print(json.dumps({k: o.get(k) for k in ("q", "fit", "local_opt", "clutter")}), flush=True)


if __name__ == "__main__":
    main()
