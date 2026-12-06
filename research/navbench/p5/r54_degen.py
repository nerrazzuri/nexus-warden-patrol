#!/usr/bin/env python3
"""R54 (phase 5): separate LOCAL DEGENERACY (GICP Hessian), GLOBAL AMBIGUITY (U3 rival ratio) and COVERAGE, and measure
how stable the phase-1 exploratory degeneracy probe (hmin = min eig of the x-y block of H / num_inliers, cut 3.0) is.
No new search: U3 pooled best pose of phase 1 (frozen rows). No threshold is proposed; 3.0 is only used to count
decision flips under perturbation.

Per query (forms S and L):
  base   : H (6x6, small_gicp order rx ry rz tx ty tz) at the refined U3 best -> hmin_xy, hmax_xy, weak-axis direction
           (deg, map frame), h_yaw = H[rz,rz]/n, hmin_xy_schur (x-y block after marginalising rotation), inlier
  perturb: resolution 0.1 / 0.4 (base 0.2); points 25 % / 50 % (fixed RNG); Gaussian noise 0.02 / 0.05 m;
           tilt roll +2 deg / pitch +2 deg of the initial pose (levelling error) -> hmin_xy each
  context: U3 amb (rivals), production 2D sectors of the query cloud (prior_verify.sectors on points 0.4-1.8 m above
           the levelled ground), set tag (amb / static / normal), phase-1 reference verdict (correct / fa)
Usage: r54_degen.py --out DIR SITE=MAPDIR [...]
"""
from __future__ import annotations

import argparse, json, math, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "p0"))
import common as C  # noqa: E402
import evaluate as E  # noqa: E402
from run_methods import T_of  # noqa: E402
from nexwar_agent import prior_verify as PV  # noqa: E402

P0 = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p0")


def rot(axis, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    R = np.eye(4)
    if axis == "x":
        R[1:3, 1:3] = [[c, -s], [s, c]]
    else:
        R[0, 0], R[0, 2], R[2, 0], R[2, 2] = c, s, -s, c
    return R


def hess(m, src, T, res=0.2):
    import small_gicp
    s, _ = small_gicp.preprocess_points(src, downsampling_resolution=res)
    r = small_gicp.align(m.target, s, m.target_tree, init_T_target_source=T, registration_type="GICP",
                         max_correspondence_distance=0.3)
    H = np.asarray(r.H) / max(r.num_inliers, 1)
    w, V = np.linalg.eigh(H[3:5, 3:5])
    Hrr, Hrt, Htt = H[:3, :3], H[:3, 3:5], H[3:5, 3:5]
    try:
        S = Htt - Hrt.T @ np.linalg.solve(Hrr + 1e-9 * np.eye(3), Hrt)
        schur = float(np.linalg.eigvalsh(S)[0])
    except np.linalg.LinAlgError:
        schur = float("nan")
    T1 = np.asarray(r.T_target_source)
    weak = V[:, 0]
    ang = math.degrees(math.atan2(weak[1], weak[0])) % 180.0
    return {"hmin": float(w[0]), "hmax": float(w[1]), "weak_deg": ang, "hyaw": float(H[2, 2]), "schur": schur,
            "n": int(r.num_inliers)}, T1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("sites", nargs="+")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(54)
    for arg in a.sites:
        site, mdir = arg.split("=", 1)
        f_out = a.out / f"{site}.jsonl"
        if f_out.exists() and f_out.stat().st_size:
            print("skip", site, flush=True)
            continue
        m = C.Map(Path(mdir))
        Qz = np.load(P0 / "q" / site / "queries.npz", allow_pickle=True)
        rows = []
        for form in ("S", "L"):
            fr = P0 / "m" / site / f"rows_{form}.jsonl"
            if not fr.exists():
                continue
            for x in open(fr):
                r = json.loads(x)
                r["site"] = site
                p = E.pool(r, E.POOLS["U3"])
                if not p:
                    continue
                j = E.judge(dict(r, U3=p), "U3", E.FROZEN_TAU)
                src = np.asarray(Qz[form][r["q"]], dtype=np.float64)
                T0, inl = m.refine(src, T_of(*p["best"], m))
                base, T1 = hess(m, src, T0)
                pert = {}
                pert["res0.1"] = hess(m, src, T0, 0.1)[0]["hmin"]
                pert["res0.4"] = hess(m, src, T0, 0.4)[0]["hmin"]
                for frac in (0.25, 0.5):
                    k = rng.choice(len(src), max(50, int(frac * len(src))), replace=False)
                    pert[f"pts{int(frac * 100)}"] = hess(m, src[k], T0)[0]["hmin"]
                for sg in (0.02, 0.05):
                    pert[f"noise{sg}"] = hess(m, src + rng.normal(0, sg, src.shape), T0)[0]["hmin"]
                pert["roll2"] = hess(m, src, T0 @ rot("x", 2.0))[0]["hmin"]
                pert["pitch2"] = hess(m, src, T0 @ rot("y", 2.0))[0]["hmin"]
                # coverage as production counts it: wall band points around the robot (query cloud is levelled base frame)
                z = src[:, 2]
                g = np.percentile(z, 5)
                band = src[(z > g + 0.4) & (z < g + 1.8)][:, :2]
                sec = PV.sectors([tuple(v) for v in band[:: max(1, len(band) // 4000)]]) if len(band) else 0
                row = {"site": site, "form": form, "q": r["q"], "set": "amb" if site.endswith("-amb") else
                       "static" if site.endswith("-static") else "normal",
                       "inlier": round(inl, 3), "amb": p["amb"], "acc3": bool(j and j["acc3"]),
                       "correct": bool(j and j["correct"]), "fa3": bool(j and j.get("fa3")), "sectors": sec,
                       **{k: round(v, 3) if isinstance(v, float) else v for k, v in base.items()},
                       "pert": {k: round(v, 3) for k, v in pert.items()}}
                rows.append(row)
                print(json.dumps(row), flush=True)
        f_out.write_text("".join(json.dumps(r) + "\n" for r in rows))


if __name__ == "__main__":
    main()
