#!/usr/bin/env python3
"""R51 (phase 5): counterexample dossier for the phase-1 U3 disagreements on the POC site. Replays NOTHING new for
U3 (frozen phase-1 rows); adds two checks that are independent of the research reference pipeline:

  (1) PRODUCTION TRACKING POSE at the query time from the site database pose_track (robot build39 Super-LIO +
      agent, map version recorded per row). NOT truth (it is itself a localiser), but a different algorithm, running
      continuously on the robot, and the robot's own record of which map was loaded.
  (2) MAP-TO-MAP RIGID TRANSFORM SD1202 -> SD1203 from windows valid in BOTH references (same KISS odometry, same
      window index -> same mid scan): T_03<-02 = W03.T @ inv(W02.T). Spread across windows = how rigid the relation is.

Per case: query time / map in use / localisation episode, reference window validity + ambiguity, U3 best and its
rival cluster (phase-1 pooled solutions), production pose, distances between all of them, map coverage near each
position (map points within 3 m; distance to the mapping trajectory coverage.json).
Usage: r51_cases.py --out DIR
"""
from __future__ import annotations

import argparse, json, math, sqlite3, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "p0"))
import common as C  # noqa: E402
import evaluate as E  # noqa: E402

P0 = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p0")
DB = "/home/liang/nexwar-bags/2026-12-03/field-diag/site-export/site-copy.db"
MAPS = {"SD03": Path("/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1"),
        "SD02": Path("/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261202-1-dn1-dn1-dn1-dn1")}
BAG0 = 1796280836.0
CASES = [("SD1203-POC-vs1202", "L", 0, "SD02"), ("SD1203-POC-vs1202", "S", 9, "SD02"),
         ("SD1203-POC-amb", "L", 7, "SD03"), ("SD1203-POC-amb", "L", 13, "SD03")]


def T_rel_02_to_03():
    A = [json.loads(x) for x in open(P0 / "ref/SD1203-POC/windows.jsonl")]
    B = [json.loads(x) for x in open(P0 / "ref/SD1203-POC-vs1202/windows.jsonl")]
    Ts = []
    for a, b in zip(A, B):
        if a["valid"] and b["valid"] and a["mid"] == b["mid"]:
            Ts.append((a["w"], a["t_mid"], np.array(a["T"]) @ C.inv(np.array(b["T"]))))
    xyz = np.array([C.T_xyyaw(T) for _, _, T in Ts])
    med = np.median(xyz, axis=0)
    ref_i = int(np.argmin(np.hypot(xyz[:, 0] - med[0], xyz[:, 1] - med[1])))
    T0 = Ts[ref_i][2]
    spread = [[w, round(t - BAG0), *[round(v, 2) for v in C.T_xyyaw(T)]] for w, t, T in Ts]
    return T0, spread


def prod_pose(t):
    c = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    r = c.execute("select stamp_ms, map_version, x, y from pose_track where stamp_ms between ? and ? "
                  "order by abs(stamp_ms - ?) limit 1", (int((t - 30) * 1000), int((t + 30) * 1000), int(t * 1000))).fetchone()
    ep = c.execute("select kind, start_ms, end_ms, map_version from loc_episodes where start_ms <= ? and "
                   "(end_ms is null or end_ms >= ?)", (int(t * 1000), int(t * 1000))).fetchall()
    return ({"dt_s": round(r[0] / 1000 - t, 1), "map": r[1], "xy": [r[2], r[3]]} if r else None,
            [{"kind": k, "from_s": round(s / 1000 - BAG0), "to_s": None if e is None else round(e / 1000 - BAG0), "map": mv}
             for k, s, e, mv in ep])


def coverage(map_dir, xy, cache={}):
    if map_dir not in cache:
        m = C.Map(map_dir)
        cov = json.load(open(map_dir / "coverage.json"))
        pts = cov.get("path") or cov.get("points") or cov.get("track") or []
        cache[map_dir] = (m, np.array([p[:2] for p in pts], float) if pts else np.zeros((0, 2)))
    m, path = cache[map_dir]
    n3 = len(m.kd3.query_ball_point([xy[0], xy[1], 0.0], 3.0)) if hasattr(m.kd3, "query_ball_point") else None
    d_path = float(np.min(np.hypot(path[:, 0] - xy[0], path[:, 1] - xy[1]))) if len(path) else None
    return {"map_pts_3m": n3, "dist_to_mapping_path_m": None if d_path is None else round(d_path, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    T32, spread = T_rel_02_to_03()
    res = {"T_03_from_02_windows": spread, "T_03_from_02_used": [round(v, 3) for v in C.T_xyyaw(T32)], "cases": []}
    for site, form, q, mk in CASES:
        row = next(json.loads(x) for x in open(P0 / "m" / site / f"rows_{form}.jsonl") if json.loads(x)["q"] == q)
        meta = next(json.loads(x) for x in open(P0 / "q" / site / "queries.jsonl") if json.loads(x)["q"] == q)
        p = E.pool(row, E.POOLS["U3"])
        ref = E.ref_of(row)
        best = p["best"]
        # rival cluster: distinct pooled solutions (> 2 m / 20 deg from best), top 4
        riv = [s for s in p["sols"] if math.hypot(s[1] - best[0], s[2] - best[1]) > 2 or abs(C.wrap(s[3] - best[2])) > 20][:4]
        pp, eps = prod_pose(meta["t"])
        to03 = (lambda xy: (T32 @ np.array([xy[0], xy[1], 0.0, 1.0]))[:2].round(2).tolist()) if mk == "SD02" else (lambda xy: list(xy[:2]))
        case = {"site": site, "form": form, "q": q, "t_bag_s": round(meta["t"] - BAG0, 1), "map": mk,
                "window": meta.get("window"), "ref_status": meta.get("ref_status", "valid"), "win_amb": meta.get("win_amb"),
                "ref": [round(v, 2) for v in ref], "u3_best": best, "u3_inlier": p["inlier"], "u3_amb": p["amb"],
                "ref3d_inlier": (row.get("ref3d") or {}).get("inlier"), "rivals": riv,
                "d_u3_ref_m": round(math.hypot(best[0] - ref[0], best[1] - ref[1]), 2),
                "prod_pose": pp, "loc_episodes": eps,
                "ref_in_SD03": to03(ref), "u3_in_SD03": to03(best),
                "coverage_ref": coverage(MAPS[mk], ref), "coverage_u3": coverage(MAPS[mk], best)}
        if pp:
            for k in ("ref_in_SD03", "u3_in_SD03"):
                case["d_prod_" + k[:-8]] = round(math.hypot(case[k][0] - pp["xy"][0], case[k][1] - pp["xy"][1]), 2)
        res["cases"].append(case)
    (a.out / "r51_cases.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
