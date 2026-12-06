#!/usr/bin/env python3
"""R62 (stage 6): describe every phase-1 / R51 query on FOUR SEPARATE AXES, from frozen phase-1 rows (no new search,
no threshold fitted).  HISTORICAL REGRESSION / DESIGN INPUT ONLY: q0 / q7 / q13 are exposed counterexamples and the
phase-1 sets were already used; nothing here is a CAL result and no cut is chosen here.

  A search    U3 members present (T1 / T3 / T5), candidates per member, candidate time per member, distinct solutions
  B rivals    pooled U3 solutions clustered greedily (1.0 m / 10 deg, best score first). Rivals = clusters other than
              the best one, split by kind:  far_same_head (> 2 m, |dyaw| <= 20: corridor / repeated structure),
              head (|dyaw| > 20, any distance: symmetric / mirror),  near (<= 2 m and <= 20: same place, local slip).
              ratio = rival score / best score; n_r08 = rival clusters with ratio >= 0.8
  C local     R54 GICP Hessian at the refined U3 best (hmin_xy, schur_xy, weak_deg), joined, not recomputed
  D coverage  at the U3 best AND at the best rival: tight = fraction of query points with a map point <= 0.2 m
              (= 3D inlier), coarse = fraction with a map point <= 1.0 m.  coarse high + tight low = misaligned or
              changed scene; coarse low = map does not cover what the scan sees.  map_pts_r10 = map points within
              10 m (x-y) of the pose.
Labels (not truth): phase-1 judge vs reference (correct / fa3_far / fa3_local), R51 query audit (ref_status,
production distance) for POC rows, wrong-map rows: every accept is a false accept by construction.
Usage: r62_axes.py --out FILE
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
from scipy.spatial import cKDTree  # noqa: E402

RN = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark")
P0 = RN / "p0"
MALL3 = "/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3"
PLAZA2 = "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2"
M1120 = "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out"
SD03 = "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1"
SD02 = "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261202-1-dn1-dn1-dn1-dn1"
MAPKEY = {"MALL3": MALL3, "PLAZA2": PLAZA2, "M1120": M1120, "SD03": SD03}
# (row dir, query site, map dir, kind)
SETS = [(P0 / "m" / s, s, mp, next((k for k in ("static", "amb", "vs1202") if s.endswith(k)), "normal"))
        for s, mp in [("ROUTE2", MALL3), ("ROUTE2-static", MALL3), ("PATROL1", MALL3), ("PATROL1-static", MALL3),
                      ("PLAZAV4-plaza2", PLAZA2), ("PLAZAV4-plaza2-static", PLAZA2),
                      ("PATROL3-1120", M1120), ("PATROL3-1120-static", M1120),
                      ("NARROW-1120", M1120), ("NARROW-1120-static", M1120),
                      ("SD1203-POC", SD03), ("SD1203-POC-static", SD03), ("SD1203-POC-amb", SD03),
                      ("SD1203-POC-vs1202", SD02)]]
for d in sorted(list((RN / "p5/r51wm").glob("*__on__*")) + list((RN / "p6/r62wm").glob("*__on__*"))):
    if "." in d.name or not (d / "rows_L.jsonl").exists():
        continue
    qs, mk = d.name.split("__on__")
    SETS.append((d, qs, MAPKEY[mk], "wrongmap"))


def wrap(a):
    return (a + 180.0) % 360.0 - 180.0


def clusters(sols, dpos=1.0, dyaw=10.0):
    out = []
    for s in sols:                     # sorted best first
        for c in out:
            if math.hypot(s[1] - c[1], s[2] - c[2]) <= dpos and abs(wrap(s[3] - c[3])) <= dyaw:
                c[4] += 1
                break
        else:
            out.append([s[0], s[1], s[2], s[3], 1])
    return out


def support(m, mxy_tree, src, pose):
    T = T_of(*pose, m)
    p = C.apply(T, src)
    d, _ = m.kd3.query(p, distance_upper_bound=1.0)
    return {"tight": round(float(np.mean(d <= 0.2)), 3), "coarse": round(float(np.mean(np.isfinite(d))), 3),
            "map_pts_r10": int(len(mxy_tree.query_ball_point(pose[:2], 10.0)))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    qa = {}
    f = RN / "p5/r51/queryaudit.json"
    for x in json.load(open(f))["rows"]:
        qa[(x["set"], x["form"], x["q"])] = x
    r54 = {}
    for g in (RN / "p5/r54").glob("*.jsonl"):
        for x in open(g):
            x = json.loads(x)
            r54[(x["site"], x["form"], x["q"])] = x
    rows_out = []
    cache = {}
    for rdir, qsite, mdir, kind in SETS:
        if mdir not in cache:
            cache.clear()                                    # one map resident at a time
            m = C.Map(Path(mdir))
            cache[mdir] = (m, cKDTree(np.asarray(m.kd3.data)[:, :2]))
        m, mxy = cache[mdir]
        Qz = np.load(P0 / "q" / qsite / "queries.npz", allow_pickle=True)
        label_site = rdir.name
        for form in ("S", "L"):
            fr = rdir / f"rows_{form}.jsonl"
            if not fr.exists():
                continue
            for x in open(fr):
                r = json.loads(x)
                r["site"] = qsite
                p = E.pool(r, E.POOLS["U3"])
                srch = {k: {"n": len((r.get(k) or {}).get("cands", [])), "t": round((r.get(k) or {}).get("t_cand_s") or 0, 1),
                            "best": (r.get(k) or {}).get("best") is not None} for k in E.POOLS["U3"]}
                o = {"set": label_site, "kind": kind, "form": form, "q": r["q"], "search": srch}
                if not p:
                    o["stage"] = "no_solution"
                    rows_out.append(o)
                    continue
                j = E.judge(dict(r, U3=p), "U3", E.FROZEN_TAU) if kind != "wrongmap" else None
                acc3 = p["inlier"] >= E.FROZEN_TAU and (p["amb"] is None or p["amb"] <= E.AMB)
                cl = clusters(p["sols"])
                b = cl[0]
                riv = {"far_same_head": None, "head": None, "near": None}
                n08 = 0
                for c in cl[1:]:
                    dd, da = math.hypot(c[1] - b[1], c[2] - b[2]), abs(wrap(c[3] - b[3]))
                    k = "head" if da > 20 else "far_same_head" if dd > 2.0 else "near"
                    ratio = c[0] / b[0] if b[0] > 0 else None
                    if riv[k] is None:
                        riv[k] = {"ratio": round(ratio, 3), "d": round(dd, 1), "dyaw": round(da, 0)}
                    n08 += ratio is not None and ratio >= 0.8 and k != "near"
                src = np.asarray(Qz[form][r["q"]], dtype=np.float64)
                cov_b = support(m, mxy, src, p["best"])
                top_r = next((c for c in cl[1:] if math.hypot(c[1] - b[1], c[2] - b[2]) > 2.0 or abs(wrap(c[3] - b[3])) > 20), None)
                cov_r = support(m, mxy, src, top_r[1:4]) if top_r else None
                lo = r54.get((qsite if kind != "wrongmap" else "-", form, r["q"])) if kind != "wrongmap" else None
                o.update({"inlier": p["inlier"], "amb": p["amb"], "acc3": acc3, "n_sols": len(p["sols"]),
                          "n_clusters": len(cl), "top_clusters": [[round(c[0], 3), round(c[1], 2), round(c[2], 2),
                                                                   round(c[3], 1), c[4]] for c in cl[:5]],
                          "rivals": riv, "n_r08": n08, "cov_best": cov_b, "cov_rival": cov_r,
                          "local": {k: lo[k] for k in ("hmin", "schur", "weak_deg")} if lo else None,
                          "label": ("wrongmap_fa" if acc3 else "wrongmap_rej") if kind == "wrongmap" else
                          ("correct" if j["correct"] else "fa_far" if j.get("fa3_far") or (not j["correct"] and
                           (E.perr(p["best"], E.ref_of(r))[0] > 2 or E.perr(p["best"], E.ref_of(r))[1] > 20)) else "local_err"),
                          "audit": {k: v for k, v in (qa.get((label_site, form, r["q"])) or {}).items()
                                    if k in ("ref_status", "u3_vs_ref", "u3_vs_prod_m", "prod_in_pool_rank")}})
                rows_out.append(o)
        print(label_site, sum(1 for x in rows_out if x["set"] == label_site), flush=True)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows_out))


if __name__ == "__main__":
    main()
