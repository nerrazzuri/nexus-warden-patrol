#!/usr/bin/env python3
"""3D-P0 D02:工程化 U3(``nexwar_loc3d``)对研究线冻结结果做差异回归(固定样本、同一份输入点云)。

固定样本 = 研究线 3D-R01-1 的样本包(``p3d-fixture``:``expected.jsonl`` 26 个单元
= 13 个查询 × S / L,5 张图;``q/<单元>/queries.npz`` 是研究分支 ``6e456d62`` 做好的
放平点云)。只读访问,不改。
``expected`` = 历史 ``rows_{S,L}.jsonl`` 经研究 ``pool`` 合并的值。

这里**不重做查询**,只把同一份点云喂给工程化的 T1 / T3 / T5 → 精配 → 合并。比较口径照研究线预注册
(``work/p3d-prereg.md`` §1):

- MATCH:最优位姿差 ≤ 0.05 m 且 ≤ 0.5°,内点率差 ≤ 0.01,歧义比差 ≤ 0.02(或两边都没有),研究门判定相同;
- DRIFT:判定相同但超出容差;MISMATCH:判定不同;
- 有 T5 超时的单元(历史或这边任一)单独列,不进主判。

T1 用**当前检出**的生产二维代码;研究线核对过 U3 用到的生产模块 blob 与 ``62a0a1c8`` 相同。
台式机实测,不外推 Orin。不改任何阈值;研究门(τ 0.7 / 歧义比 0.9)只用来复现冻结基线。

用法:loc3d_regress.py --fixture <p3d-fixture> --bbs-cli <bbs_cli> --out <jsonl>
      [--units A,B] [--rep N]
"""
from __future__ import annotations

import argparse
import json
import math
import resource
import time
from pathlib import Path

import numpy as np


def gate(inl, amb):
    if inl is None:
        return "reject"
    if inl >= 0.7 and (amb is None or amb <= 0.9):
        return "accept"
    return "ambiguous" if inl >= 0.7 else "reject"


def dpose(a, b):
    if a is None or b is None:
        return None
    return [round(math.hypot(a[0] - b[0], a[1] - b[1]), 3),
            round(abs((a[2] - b[2] + 180) % 360 - 180), 2)]


def judge(ours: dict, exp: dict) -> tuple[str, list[str]]:
    why = []
    go, ge = gate(ours["inlier"], ours["amb"]), gate(exp["inlier"], exp["amb"])
    if go != ge:
        return "MISMATCH", [f"判定 {go} ≠ 历史 {ge}"]
    d = dpose(ours["best"], exp["best"])
    if d is None:
        if ours["best"] is not None or exp["best"] is not None:
            why.append("一边没有解")
    else:
        if d[0] > 0.05 or d[1] > 0.5:
            why.append(f"位姿差 {d[0]} m / {d[1]}°")
    if ours["inlier"] is not None and exp["inlier"] is not None \
            and abs(ours["inlier"] - exp["inlier"]) > 0.01:
        why.append(f"内点率 {ours['inlier']} vs {exp['inlier']}")
    ao, ae = ours["amb"], exp["amb"]
    if (ao is None) != (ae is None) or (ao is not None and ae is not None and abs(ao - ae) > 0.02):
        why.append(f"歧义比 {ao} vs {ae}")
    return ("DRIFT" if why else "MATCH"), why


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", type=Path, required=True)
    ap.add_argument("--bbs-cli", default="")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--cache", default="/tmp/pxd-loc3d-cache")
    ap.add_argument("--units", default="")
    ap.add_argument("--rep", default="rep1")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    from nexwar_loc3d.candidates import SourceRun, T1Prod2D, T3Elev, T5Bbs
    from nexwar_loc3d.mapmodel import MapModel
    from nexwar_loc3d.query import wall_points
    from nexwar_loc3d.register import per_source_rows, pool

    exp_rows = [json.loads(x) for x in open(a.fixture / "expected.jsonl")]
    want = set(a.units.split(",")) if a.units else None
    by_map: dict[str, list[dict]] = {}
    for e in exp_rows:
        if want is not None and e["unit"] not in want:
            continue
        by_map.setdefault(e["unit"].split("__on__")[1], []).append(e)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("a") as fo:
        for mname, es in by_map.items():
            mdir = a.fixture / "maps" / mname
            t0 = time.time()
            m = MapModel(mdir)
            t1, t3 = T1Prod2D(mdir), T3Elev(m)
            t5 = T5Bbs(a.bbs_cli, m, Path(a.cache) / m.digest[:16], threads=a.threads) \
                if a.bbs_cli else None
            setup_s = round(time.time() - t0, 2)
            for e in es:
                z = np.load(a.fixture / "q" / e["unit"] / "queries.npz", allow_pickle=True)
                Q = np.asarray(z[e["form"]][e["q"]], float)
                ts = time.time()
                runs = {"T1": t1.run(m, wall_points(Q)), "T3": t3.run(m, Q)}
                runs["T5"] = t5.run(m, Q) if t5 is not None else SourceRun("T5",
                                                                          status="NOT_RUN")
                rows = per_source_rows(m, Q, runs)
                pl = pool(rows)
                wall = round(time.time() - ts, 2)
                ours = {"best": list(pl["best"]) if pl else None,
                        "inlier": pl["inlier"] if pl else None,
                        "amb": pl["amb"] if pl else None}
                t5_to = runs["T5"].status == "TIMEOUT"
                verdict, why = judge(ours, e)
                members = {}
                for k in ("T1", "T3", "T5"):
                    o, h = rows.get(k, {}), (e.get("members") or {}).get(k) or {}
                    members[k] = {"ours_best": o.get("best"), "hist_best": h.get("best"),
                                  "ours_inlier": o.get("inlier"), "hist_inlier": h.get("inlier"),
                                  "d": dpose(o.get("best"), h.get("best")),
                                  "ours_n_cands": len(runs[k].cands),
                                  "hist_n_cands": h.get("n_cands"), "status": runs[k].status,
                                  "native": runs[k].native if k == "T5" else None}
                out = {"rep": a.rep, "unit": e["unit"], "form": e["form"], "q": e["q"],
                       "wrong_map": e.get("wrong_map"), "map_digest": m.digest,
                       "verdict": verdict, "why": why,
                       "main_judge": not (t5_to or e.get("t5_timeout")),
                       "t5_timeout": {"ours": t5_to, "hist": e.get("t5_timeout")},
                       "ours": ours, "hist": {k: e[k] for k in ("best", "inlier", "amb")},
                       "gate": {"ours": gate(ours["inlier"], ours["amb"]),
                                "hist": gate(e["inlier"], e["amb"])},
                       "d_best": dpose(ours["best"], e["best"]), "members": members,
                       "wall_s": wall, "map_setup_s": setup_s,
                       "t5_build_ms": t5.build_ms if t5 else None,
                       "max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                                           / 1024, 1)}
                fo.write(json.dumps(out, ensure_ascii=False) + "\n")
                fo.flush()
                print(e["unit"], e["form"], e["q"], verdict, why, wall, flush=True)
            if t5 is not None:
                t5.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
