#!/usr/bin/env python3
"""3D-R01: build the fixed small U3 reproduction sample (prereg p3d-prereg.md §1). Research only.

Copies the 5 map files U3 actually reads (superlio_map.pcd, floor.pgm, floor.yaml, frames.json, coverage.json; plus
build.json / map.json for provenance; NOT prior.mm) and a subset of the frozen phase-1 query clouds into OUT, verifies
every copy against its source by sha256, and writes expected.jsonl = the FROZEN pooled U3 result per unit, computed
with the unchanged p0/evaluate.py::pool from the historical rows. Sources are opened read-only.
Usage: build_fixture.py OUT
"""
from __future__ import annotations

import hashlib, json, shutil, sys
from pathlib import Path

import numpy as np

R = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(R / "research/navbench/p0"))
import evaluate as E  # noqa: E402

MAPS = {"MALL3": "/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3",
        "PLAZA2": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2",
        "M1120": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out",
        "SD03": "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1",
        "SD02": "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261202-1-dn1-dn1-dn1-dn1"}
MAP_FILES = ("superlio_map.pcd", "floor.pgm", "floor.yaml", "frames.json", "coverage.json", "build.json", "map.json")
P0 = R / "runs/navigation-benchmark/p0"
P5 = R / "runs/navigation-benchmark/p5/r51wm"
# (query set, map, historical rows dir, [original q indices]) -- fixed in the prereg before any run
SAMPLE = [("ROUTE2", "MALL3", P0 / "m/ROUTE2", [0]),
          ("PATROL1-static", "MALL3", P0 / "m/PATROL1-static", [0, 1]),
          ("PLAZAV4-plaza2", "PLAZA2", P0 / "m/PLAZAV4-plaza2", [7]),
          ("ROUTE2", "PLAZA2", P5 / "ROUTE2__on__PLAZA2", [8]),
          ("PLAZAV4-plaza2", "MALL3", P5 / "PLAZAV4-plaza2__on__MALL3", [7]),
          ("NARROW-1120", "M1120", P0 / "m/NARROW-1120", [16]),
          ("PATROL3-1120", "M1120", P0 / "m/PATROL3-1120", [17]),
          ("SD1203-POC-amb", "SD03", P0 / "m/SD1203-POC-amb", [7, 13]),
          ("SD1203-POC-static", "SD03", P0 / "m/SD1203-POC-static", [1]),
          ("SD1203-POC", "SD03", P0 / "m/SD1203-POC", [16]),
          ("SD1203-POC-vs1202", "SD02", P0 / "m/SD1203-POC-vs1202", [0])]
WRONG_MAP = {("ROUTE2", "PLAZA2"), ("PLAZAV4-plaza2", "MALL3")}


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    out = Path(sys.argv[1])
    if out.exists() and any(out.iterdir()):
        sys.exit(f"{out} not empty: refusing to overwrite a frozen fixture")
    man = {"built_from_research_sha": None, "maps": {}, "queries": {}, "expected": None}
    for name, src in MAPS.items():
        d = out / "maps" / name
        d.mkdir(parents=True)
        for fn in MAP_FILES:
            s = Path(src) / fn
            if not s.exists():
                continue
            shutil.copy2(s, d / fn)
            a, b = sha(s), sha(d / fn)
            assert a == b, (s, a, b)
            man["maps"].setdefault(name, {"source": src, "files": {}})["files"][fn] = {"sha256": a, "bytes": s.stat().st_size}
    exp = []
    for qset, mp, mdir, qs in SAMPLE:
        unit = f"{qset}__on__{mp}"
        qd = out / "q" / unit
        qd.mkdir(parents=True)
        srcq = P0 / "q" / qset
        meta = {json.loads(x)["q"]: json.loads(x) for x in open(srcq / "queries.jsonl")}
        z = np.load(srcq / "queries.npz", allow_pickle=True)
        sub_meta, arrs = [], {"S": [], "L": []}
        for new, oq in enumerate(qs):
            m = dict(meta[oq])
            m["orig_q"], m["q"] = oq, new
            sub_meta.append(m)
            for f in "SL":
                arrs[f].append(np.asarray(z[f][oq]))
        with (qd / "queries.jsonl").open("w") as f:
            for m in sub_meta:
                f.write(json.dumps(m) + "\n")
        oa = {f: np.empty(len(arrs[f]), dtype=object) for f in "SL"}
        for f in "SL":
            for i, a in enumerate(arrs[f]):
                oa[f][i] = a
        np.savez(qd / "queries.npz", **oa)
        man["queries"][unit] = {"source": str(srcq), "orig_q": qs, "wrong_map": (qset, mp) in WRONG_MAP,
                                "files": {fn: {"sha256": sha(qd / fn), "bytes": (qd / fn).stat().st_size}
                                          for fn in ("queries.jsonl", "queries.npz")}}
        for f in "SL":
            rows = {json.loads(x)["q"]: json.loads(x) for x in open(mdir / f"rows_{f}.jsonl")}
            for new, oq in enumerate(qs):
                row = rows[oq]
                u = E.pool(row, E.POOLS["U3"])
                t5 = (row.get("T5") or {}).get("native", {})
                exp.append({"unit": unit, "form": f, "q": new, "orig_q": oq, "wrong_map": (qset, mp) in WRONG_MAP,
                            "ref2d": row["ref2d"], "best": None if u is None else u["best"],
                            "inlier": None if u is None else u["inlier"], "amb": None if u is None else u["amb"],
                            "t5_timeout": bool(t5.get("timeout")),
                            "members": {k: {"best": (row.get(k) or {}).get("best"),
                                            "inlier": (row.get(k) or {}).get("inlier"),
                                            "n_cands": len((row.get(k) or {}).get("cands", []))}
                                        for k in ("T1", "T3", "T5")},
                            "hist_rows": str(mdir / f"rows_{f}.jsonl")})
    with (out / "expected.jsonl").open("w") as f:
        for e in exp:
            f.write(json.dumps(e) + "\n")
    man["expected"] = {"sha256": sha(out / "expected.jsonl"), "units": len(exp)}
    (out / "MANIFEST.json").write_text(json.dumps(man, indent=1))
    print(json.dumps({"units": len(exp), "maps": len(man["maps"]), "query_sets": len(man["queries"])}))


if __name__ == "__main__":
    main()
