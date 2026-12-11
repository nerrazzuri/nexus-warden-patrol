#!/usr/bin/env python3
"""3D-R01: single entry for the FROZEN research U3 (= T1 + T3 + T5 candidates -> per-method GICP -> pool). Research only.

It does not re-implement anything: it runs the unchanged p0/run_methods.py with --methods T1,T3,T5 on a query dir and
then applies the unchanged p0/evaluate.py::pool, emitting one canonical JSON line per (form, query) with every
intermediate output (candidates per source, refined solutions per source, pooled best / inlier / ambiguity, timings,
T5 status). The gate fields use the RESEARCH frozen operating point (tau 0.7, ambiguity 0.9) and are labelled
RESEARCH_FROZEN_NOT_PRODUCTION: they reproduce history, they are not a production criterion.

Usage: u3_ref.py --map MAP_DIR --queries QUERY_DIR --out OUT_DIR [--qform S,L]
Env (recorded in OUT/env.json): OMP_NUM_THREADS / OPENBLAS_NUM_THREADS; the T5 CLI path is p0/run_methods.BBS_CLI.
"""
from __future__ import annotations

import argparse, json, os, platform, subprocess, sys, time
from pathlib import Path

H = Path(__file__).resolve()
P0 = H.parents[1] / "p0"
sys.path.insert(0, str(P0))
import evaluate as E  # noqa: E402

TAU, AMB = 0.7, 0.9          # research frozen operating point (eval-tune/FROZEN.json); NOT production
LABEL = "RESEARCH_FROZEN_NOT_PRODUCTION"


def canon(row, form):
    u = E.pool(row, E.POOLS["U3"])
    mem = {}
    for k in ("T1", "T3", "T5"):
        r = row.get(k) or {}
        mem[k] = {"cands": r.get("cands", []), "sols": r.get("sols", []), "best": r.get("best"), "inlier": r.get("inlier"),
                  "amb": r.get("amb"), "t_cand_s": r.get("t_cand_s"), "t_verify_s": r.get("t_verify_s"),
                  "native": r.get("native")}
    out = {"form": form, "q": row["q"], "n_pts": row.get("n_pts"), "wall_pts": row.get("wall_pts"), "members": mem,
           "pooled": None, "research_gate": None}
    if u is not None:
        out["pooled"] = {"best": u["best"], "inlier": u["inlier"], "amb": u["amb"], "sols": u["sols"],
                         "t_total_s": round(u["t_cand_s"] + u["t_verify_s"], 2),
                         "prod2d_of_owner": u.get("prod2d")}
        acc = u["inlier"] >= TAU and (u["amb"] is None or u["amb"] <= AMB)
        out["research_gate"] = {"tau": TAU, "amb_max": AMB, "accept": bool(acc), "label": LABEL}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--qform", default="S,L")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    env = {k: os.environ.get(k) for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")}
    env.update(python=sys.version.split()[0], host=platform.node(), affinity=sorted(os.sched_getaffinity(0)),
               map=str(a.map), queries=str(a.queries), started=time.strftime("%F %T"))
    t0 = time.time()
    p = subprocess.run([sys.executable, "-B", str(P0 / "run_methods.py"), "--map", str(a.map), "--queries", str(a.queries),
                        "--out", str(a.out / "raw"), "--methods", "T1,T3,T5", "--qform", a.qform],
                       capture_output=True, text=True)
    (a.out / "run_methods.stdout.txt").write_text(p.stdout)
    (a.out / "run_methods.stderr.txt").write_text(p.stderr[-20000:])
    env.update(rc=p.returncode, wall_s=round(time.time() - t0, 1))
    (a.out / "env.json").write_text(json.dumps(env, indent=1))
    if p.returncode != 0:
        sys.exit(f"run_methods failed rc={p.returncode}")
    with (a.out / "u3.jsonl").open("w") as f:
        for form in a.qform.split(","):
            for x in open(a.out / "raw" / f"rows_{form}.jsonl"):
                f.write(json.dumps(canon(json.loads(x), form)) + "\n")


if __name__ == "__main__":
    main()
