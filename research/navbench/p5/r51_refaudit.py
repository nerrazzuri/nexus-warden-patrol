#!/usr/bin/env python3
"""R51/R52 (phase 5): audit of the phase-1 REFERENCE windows (ref_build.py, 15 s KISS local map -> GICP to the map).

Structural weaknesses checked (no new registration, reads phase-1 outputs only):
  J  KISS odometry jumps (step speed > JUMP_MPS or yaw rate > JUMP_DPS): a window spanning one stitches a corrupt
     local map; its neighbours share the same corrupt scans, so the neighbour-consistency gate does not catch it.
  S  stationary windows (KISS displacement over the window < 0.2 m and < 5 deg): neighbouring windows hold nearly the
     same cloud, so neighbour consistency is automatically satisfied and is no independent evidence.
External check on the POC site only (the one site with an exported site DB): production pose_track (build39 Super-LIO
+ MapFit, a different algorithm, xy only, map version per row), outside 'lost' episodes, nearest row within +-PT_S
and with no KISS jump in between -> distance to the reference. Production is NOT truth either; agreement of two
independent localisers is the evidence level reported.
Usage: r51_refaudit.py --out DIR
"""
from __future__ import annotations

import argparse, json, math, sqlite3
from pathlib import Path

import numpy as np

P0 = Path("/home/liang/Projects/D1_Max/navigation_research/runs/navigation-benchmark/p0")
DB = "/home/liang/nexwar-bags/2026-12-03/field-diag/site-export/site-copy.db"
REFS = ["ROUTE2", "PATROL1", "PLAZAV4-plaza2", "PATROL3-1120", "NARROW-1120", "SD1203-POC", "SD1203-POC-vs1202"]
POC_MAP = {"SD1203-POC": "20261203-1-dn1", "SD1203-POC-vs1202": "20261202-1-dn1-dn1-dn1-dn1"}
JUMP_MPS, JUMP_DPS, PT_S = 3.0, 180.0, 10.0


def yaw(R):
    return math.degrees(math.atan2(R[1, 0], R[0, 0]))


def jumps(T, O):
    d = np.linalg.norm(np.diff(O[:, :2, 3], axis=0), axis=1)
    dy = np.abs([math.remainder(math.radians(yaw(O[k + 1]) - yaw(O[k])), 2 * math.pi) for k in range(len(O) - 1)])
    dt = np.maximum(np.diff(T), 1e-3)
    bad = np.where((d / dt > JUMP_MPS) | (np.degrees(dy) / dt > JUMP_DPS))[0]
    return [(int(k), float(T[k]), float(d[k])) for k in bad]


def poc_prod():
    c = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
    rows = c.execute("select stamp_ms, x, y, map_version from pose_track order by stamp_ms").fetchall()
    pt = np.array([(s / 1000, x, y) for s, x, y, _ in rows], float)
    mv = [r[3] for r in rows]
    lost = [(s / 1000, (e or 9e15) / 1000) for s, e in c.execute("select start_ms, end_ms from loc_episodes where kind='lost'")]
    return pt, np.array(mv), lost


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    pt, mv, lost = poc_prod()
    mv = np.array(mv)
    import r51_cases
    T32, _ = r51_cases.T_rel_02_to_03()
    res, perwin = {}, {}
    for site in REFS:
        d = P0 / "ref" / site
        W = [json.loads(x) for x in open(d / "windows.jsonl")]
        od = np.load(d / "odom.npz")
        T, O = od["t"] / 1e9, od["O"]
        J = jumps(T, O)
        jk = np.array([k for k, _, _ in J], int)
        rows = []
        for w in W:
            i0, i1 = w["idx0"], w["idx1"]
            span_j = bool(len(jk) and np.any((jk >= i0) & (jk < i1)))
            disp = float(np.max(np.linalg.norm(O[i0:i1 + 1, :2, 3] - O[i0, :2, 3], axis=1)))
            dyaw = max(abs(math.remainder(math.radians(yaw(O[k]) - yaw(O[i0])), 2 * math.pi)) for k in range(i0, i1 + 1))
            stat = disp < 0.2 and math.degrees(dyaw) < 5
            status = "valid" if w["valid"] else ("no_reg" if w.get("pose") is None else
                                                 "ambiguous" if (w.get("amb") or 0) > 0.85 else
                                                 "low_inlier" if (w.get("inlier") or 0) < 0.6 else "inconsistent")
            r = {"w": w["w"], "t": w["t_mid"], "status": status, "spans_jump": span_j, "stationary": stat,
                 "pose": w.get("pose")}
            if site in POC_MAP and w.get("pose"):
                # cross-map: production on the OTHER map -> carry the reference over with T_03<-02 (r51_cases)
                other = [m for m in POC_MAP.values() if m != POC_MAP[site]][0]
                okx = (mv == other) & (np.abs(pt[:, 0] - w["t_mid"]) <= PT_S)
                okx &= ~np.array([any(s <= t <= e for s, e in lost) for t in pt[:, 0]])
                if okx.any():
                    k = np.where(okx)[0][np.argmin(np.abs(pt[okx, 0] - w["t_mid"]))]
                    ka, kb = sorted([int(np.argmin(abs(T - pt[k, 0]))), int(np.argmin(abs(T - w["t_mid"])))])
                    if not (len(jk) and np.any((jk >= ka) & (jk < kb))) and np.linalg.norm(O[kb, :2, 3] - O[ka, :2, 3]) < 0.3:
                        M = T32 if site == "SD1203-POC-vs1202" else np.linalg.inv(T32)
                        p = M @ np.array([w["pose"][0], w["pose"][1], 0.0, 1.0])
                        r["d_prod_xmap_m"] = round(math.hypot(p[0] - pt[k, 1], p[1] - pt[k, 2]), 2)
                ok = (mv == POC_MAP[site]) & (np.abs(pt[:, 0] - w["t_mid"]) <= PT_S)
                ok &= ~np.array([any(s <= t <= e for s, e in lost) for t in pt[:, 0]])
                if ok.any():
                    k = np.where(ok)[0][np.argmin(np.abs(pt[ok, 0] - w["t_mid"]))]
                    ka, kb = sorted([int(np.argmin(abs(T - pt[k, 0]))), int(np.argmin(abs(T - w["t_mid"])))])
                    no_j = not (len(jk) and np.any((jk >= ka) & (jk < kb)))
                    mov = float(np.linalg.norm(O[kb, :2, 3] - O[ka, :2, 3]))
                    if no_j and mov < 0.3:
                        r["d_prod_m"] = round(math.hypot(w["pose"][0] - pt[k, 1], w["pose"][1] - pt[k, 2]), 2)
            rows.append(r)
        perwin[site] = rows

        def cnt(f):
            return sum(1 for r in rows if f(r))
        s = {"windows": len(rows), "kiss_jumps": len(J), "jump_times_s": [round(t - T[0], 1) for _, t, _ in J][:20],
             "status": {k: cnt(lambda r, k=k: r["status"] == k) for k in ("valid", "ambiguous", "low_inlier", "inconsistent", "no_reg")},
             "valid_spanning_jump": cnt(lambda r: r["status"] == "valid" and r["spans_jump"]),
             "valid_stationary": cnt(lambda r: r["status"] == "valid" and r["stationary"]),
             "valid_moving_no_jump": cnt(lambda r: r["status"] == "valid" and not r["stationary"] and not r["spans_jump"])}
        if site in POC_MAP:
            P = [r for r in rows if "d_prod_m" in r]
            for st in ("valid", "all"):
                Q = [r for r in P if st == "all" or r["status"] == "valid"]
                dd = np.array([r["d_prod_m"] for r in Q])
                s[f"prod_check_{st}"] = {"n": len(Q), "le_0.5m": int((dd <= 0.5).sum()), "le_1m": int((dd <= 1).sum()),
                                         "gt_2m": int((dd > 2).sum()),
                                         "gt_2m_list": [[r["w"], round(r["t"] - T[0]), r["status"], r["stationary"], r["spans_jump"], r["d_prod_m"]]
                                                        for r in Q if r["d_prod_m"] > 2]} if len(Q) else {"n": 0}
                X = [r for r in rows if "d_prod_xmap_m" in r and (st == "all" or r["status"] == "valid")]
                dx = np.array([r["d_prod_xmap_m"] for r in X])
                s[f"prod_xmap_check_{st}"] = {"n": len(X), "le_1m": int((dx <= 1).sum()), "gt_2m": int((dx > 2).sum()),
                                              "gt_2m_list": [[r["w"], round(r["t"] - T[0]), r["status"], r["stationary"], r["d_prod_xmap_m"]]
                                                             for r in X if r["d_prod_xmap_m"] > 2]} if len(X) else {"n": 0}
        res[site] = s
    (a.out / "refaudit.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
    (a.out / "refaudit_windows.json").write_text(json.dumps(perwin, ensure_ascii=False))
    print(json.dumps(res, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
