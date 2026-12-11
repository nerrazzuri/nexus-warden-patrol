#!/usr/bin/env python3
"""3D-P0 第 3 轮 P3D-D4 / D5:**工程模式**在同一批固定样本上的差异报告(和冻结复现分开出)。

冻结复现照旧用 ``tools/loc3d_regress.py``(研究复现模式,一行不改)。本工具用工程模式的组件
(单调截止 ``Budget``、T3 ``run_eng``、``bbs_cli2`` 的 T5、``per_source_rows_eng``、只在该跑的源里合并)
跑同一份放平点云,报告:

- 一致性:和历史冻结值比(口径同 ``loc3d_regress.judge``:MATCH / DRIFT / MISMATCH);
- 每源搜索完整性:**分母固定 = 该跑的源 × 单元数**(全局 T1 / T3 / T5),超时 / 没跑 / 出错都算没搜完,
  **不因为新超时把单元从分母里拿掉**;
- 新超时:历史没超时、这边超时的单元逐条列;
- 时间、资源:每单元墙钟、本进程 + 子进程 CPU、``bbs_cli2`` 进程树常驻内存。

第 4 轮 E6:``--local R,YH,OFF`` 另跑**局部配置** ``local_eng/v2``(T3 有界 + 精配;T5 不跑、
不进分母 —— 窗口充分性没证明):窗口中心 = 历史最优位姿沿 x 偏 ``OFF`` 米(模拟预测误差),位置半径
``R``、航向半宽 ``YH``。报告局部候选召回(最优离历史最优 ≤ 0.5 m / 5°;历史最优是**冻结值**,不是
真值)、窗口内歧义、升级全局的次数和原因、时间;**分母 = 全部单元**,超时算没召回。旧配置
(``local_eng/v1``,T3 + T5 窗口)的失败照旧记在旧结果里,不改写。

**重型**:要先申请窗口(不与 W1 / X2 / RES 重负载重叠),第 3 / 4 轮都没跑。
用法:loc3d_regress_eng.py --fixture <p3d-fixture> --bbs-cli2 <bbs_cli2> --out <jsonl>
      [--units A,B] [--deadline-s 45] [--rep rep1] [--summary <json>] [--local 3,20,1.0]
"""
from __future__ import annotations

import argparse
import json
import resource
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from loc3d_regress import dpose, gate, judge  # noqa: E402

APPLICABLE = ("T1", "T3", "T5")


def _cpu() -> float:
    a = resource.getrusage(resource.RUSAGE_SELF)
    b = resource.getrusage(resource.RUSAGE_CHILDREN)
    return a.ru_utime + a.ru_stime + b.ru_utime + b.ru_stime


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", type=Path, required=True)
    ap.add_argument("--bbs-cli2", default="")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--cache", default="/tmp/pxd-loc3d-eng-cache")
    ap.add_argument("--units", default="")
    ap.add_argument("--rep", default="rep1")
    ap.add_argument("--deadline-s", type=float, default=45.0)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--summary", type=Path)
    ap.add_argument("--local", default="", help="R,YH,OFF:只跑局部配置 local_eng/v2")
    a = ap.parse_args(argv)
    if a.local:
        return run_local(a)

    from nexwar_loc3d.budget import Budget, Late
    from nexwar_loc3d.candidates import SourceRun, T1Prod2D, T3Elev, T5BbsWin
    from nexwar_loc3d.mapmodel import MapModel
    from nexwar_loc3d.query import wall_points
    from nexwar_loc3d.register import per_source_rows_eng, pool

    exp_rows = [json.loads(x) for x in open(a.fixture / "expected.jsonl")]
    want = set(a.units.split(",")) if a.units else None
    by_map: dict[str, list[dict]] = {}
    for e in exp_rows:
        if want is None or e["unit"] in want:
            by_map.setdefault(e["unit"].split("__on__")[1], []).append(e)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    rows_out = []
    with a.out.open("a") as fo:
        for mname, es in by_map.items():
            mdir = a.fixture / "maps" / mname
            t0 = time.monotonic()
            m = MapModel(mdir)
            t1, t3 = T1Prod2D(mdir), T3Elev(m)
            t5 = T5BbsWin(a.bbs_cli2, m, Path(a.cache) / m.digest[:16], threads=a.threads) \
                if a.bbs_cli2 else None
            setup_s = round(time.monotonic() - t0, 2)
            for e in es:
                z = np.load(a.fixture / "q" / e["unit"] / "queries.npz", allow_pickle=True)
                Q = np.asarray(z[e["form"]][e["q"]], float)
                b = Budget.relative(a.deadline_s)
                c0 = _cpu()
                runs: dict = {}
                late = ""
                try:
                    b.check("T1")
                    runs["T1"] = t1.run(m, wall_points(Q))
                    b.check("T3")
                    runs["T3"] = t3.run_eng(m, Q, b, None)
                    b.check("T5")
                    runs["T5"] = t5.run(m, Q, b, None) if t5 is not None else \
                        SourceRun("T5", status="NOT_RUN", reason="没给 bbs_cli2")
                    rows, _w = per_source_rows_eng(m, Q, runs, b, None)
                    pl = pool(rows, APPLICABLE)
                    b.check("发结果")
                except Late as x:
                    rows, pl, late = {}, None, x.stage
                for k in APPLICABLE:
                    runs.setdefault(k, SourceRun(k, status="NOT_RUN", reason="截止前没轮到"))
                ours = {"best": list(pl["best"]) if pl else None,
                        "inlier": pl["inlier"] if pl else None,
                        "amb": pl["amb"] if pl else None}
                verdict, why = judge(ours, e) if not late else ("VOID_TIMEOUT", [late])
                tree = None
                if t5 is not None and t5._p is not None:
                    try:
                        st = Path(f"/proc/{t5._p.pid}/status").read_text()
                        tree = int(next(x for x in st.splitlines()
                                        if x.startswith("VmRSS")).split()[1]) / 1024
                    except (OSError, StopIteration):
                        tree = None
                out = {"mode": "engineered", "rep": a.rep, "unit": e["unit"], "form": e["form"],
                       "q": e["q"], "verdict": verdict, "why": why, "void_stage": late or None,
                       "per_source": {k: {"status": runs[k].status, "complete": runs[k].complete,
                                          "reason": runs[k].reason, "t_s": round(runs[k].t_s, 3)}
                                      for k in APPLICABLE},
                       "t5_timeout": {"ours": runs["T5"].status == "TIMEOUT",
                                      "hist": bool(e.get("t5_timeout"))},
                       "ours": ours, "gate": {"ours": gate(ours["inlier"], ours["amb"]),
                                              "hist": gate(e["inlier"], e["amb"])},
                       "d_best": dpose(ours["best"], e["best"]),
                       "wall_s": round(b.elapsed_s(), 3), "cpu_s": round(_cpu() - c0, 3),
                       "bbs_rss_mb": tree, "map_setup_s": setup_s,
                       "max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                                           / 1024, 1)}
                rows_out.append(out)
                fo.write(json.dumps(out, ensure_ascii=False) + "\n")
                fo.flush()
                print(e["unit"], e["form"], e["q"], verdict, out["wall_s"], flush=True)
            if t5 is not None:
                t5.close()
    s = summarize(rows_out)
    print(json.dumps(s, ensure_ascii=False))
    if a.summary:
        a.summary.write_text(json.dumps(s, ensure_ascii=False, indent=1))
    return 0


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    comp = {k: sum(1 for r in rows if r["per_source"][k]["complete"]) for k in APPLICABLE}
    new_to = [r["unit"] + "/" + r["form"] for r in rows
              if r["t5_timeout"]["ours"] and not r["t5_timeout"]["hist"]]
    v: dict[str, int] = {}
    for r in rows:
        v[r["verdict"]] = v.get(r["verdict"], 0) + 1
    walls = sorted(r["wall_s"] for r in rows)
    n_all = sum(all(r["per_source"][k]["complete"] for k in APPLICABLE) for r in rows)
    return {"mode": "engineered", "units": n, "verdicts": v,
            "completeness": {k: f"{comp[k]}/{n}" for k in APPLICABLE},
            "all_sources_complete": f"{n_all}/{n}",
            "denominator_note": "分母 = 全部单元;新超时算没搜完,不剔除",
            "new_timeouts": new_to,
            "wall_s": {"p50": walls[n // 2] if n else None, "max": walls[-1] if n else None},
            "cpu_s_total": round(sum(r["cpu_s"] for r in rows), 2)}


def local_row(m, Q, hist_best, win, budget, t3) -> dict:
    """一个单元的局部配置(local_eng/v2):T3 窗口候选 + 精配(出窗口就丢)+ 升级条件。"""
    from nexwar_loc3d.budget import Late
    from nexwar_loc3d.engine import LOCAL_CONFIG, _escalate_why
    from nexwar_loc3d.register import per_source_rows_eng, pool
    late = ""
    pl = None
    run = None
    try:
        budget.check("T3")
        run = t3.run_eng(m, Q, budget, win)
        rows, _w = per_source_rows_eng(m, Q, {"T3": run}, budget, win)
        pl = pool(rows, ("T3",))
    except Late as x:
        late = x.stage
    complete = bool(run is not None and run.complete and not late)
    esc = _escalate_why({"search": {"status": "VALID" if complete else "INCOMPLETE"}}, pl, win)
    d = dpose(list(pl["best"]), hist_best) if pl else None
    hit = bool(d is not None and complete and d[0] <= 0.5 and d[1] <= 5.0)
    return {"config": LOCAL_CONFIG, "complete": complete, "void_stage": late or None,
            "best": list(pl["best"]) if pl else None,
            "inlier": pl["inlier"] if pl else None, "amb": pl["amb"] if pl else None,
            "d_hist": d, "recall": hit, "escalate": (esc or {}).get("to"),
            "escalate_why": (esc or {}).get("why"), "wall_s": round(budget.elapsed_s(), 3)}


def run_local(a) -> int:
    from nexwar_loc3d.budget import Budget
    from nexwar_loc3d.candidates import T3Elev
    from nexwar_loc3d.mapmodel import MapModel
    from nexwar_loc3d.protocol import Window
    r, yh, off = (float(v) for v in a.local.split(","))
    exp_rows = [json.loads(x) for x in open(a.fixture / "expected.jsonl")]
    want = set(a.units.split(",")) if a.units else None
    a.out.parent.mkdir(parents=True, exist_ok=True)
    out_rows = []
    models: dict[str, tuple] = {}
    with a.out.open("a") as fo:
        for e in exp_rows:
            if want is not None and e["unit"] not in want or not e.get("best"):
                continue
            mname = e["unit"].split("__on__")[1]
            if mname not in models:
                m = MapModel(a.fixture / "maps" / mname)
                models[mname] = (m, T3Elev(m))
            m, t3 = models[mname]
            z = np.load(a.fixture / "q" / e["unit"] / "queries.npz", allow_pickle=True)
            Q = np.asarray(z[e["form"]][e["q"]], float)
            hb = e["best"]
            win = Window(hb[0] + off, hb[1], hb[2], r, yh,
                         trust={"verified": True, "source": "regress_synthetic_offset"})
            c0 = _cpu()
            row = local_row(m, Q, hb, win, Budget.relative(a.deadline_s), t3)
            row.update(mode="engineered_local", rep=a.rep, unit=e["unit"], form=e["form"],
                       q=e["q"], window=[win.x, win.y, win.yaw_deg, r, yh],
                       cpu_s=round(_cpu() - c0, 3))
            out_rows.append(row)
            fo.write(json.dumps(row, ensure_ascii=False) + "\n")
            fo.flush()
    s = summarize_local(out_rows)
    print(json.dumps(s, ensure_ascii=False))
    if a.summary:
        a.summary.write_text(json.dumps(s, ensure_ascii=False, indent=1))
    return 0


def summarize_local(rows: list[dict]) -> dict:
    """局部配置汇总:分母 = 全部单元(超时 / 没搜完算没召回,不剔除)。"""
    n = len(rows)
    esc: dict[str, int] = {}
    for r in rows:
        if r["escalate"]:
            esc[r["escalate_why"]] = esc.get(r["escalate_why"], 0) + 1
    walls = sorted(r["wall_s"] for r in rows)
    amb = [r["amb"] for r in rows if r["amb"] is not None]
    return {"mode": "engineered_local", "config": rows[0]["config"] if rows else None,
            "units": n, "recall": f"{sum(r['recall'] for r in rows)}/{n}",
            "complete": f"{sum(r['complete'] for r in rows)}/{n}",
            "escalations": sum(esc.values()), "escalate_why": esc,
            "ambiguous_in_window": sum(1 for v in amb if v > 0.9),
            "amb_max": max(amb) if amb else None,
            "wall_s": {"p50": walls[n // 2] if n else None, "max": walls[-1] if n else None},
            "denominator_note": "分母 = 全部单元;召回参照 = 历史冻结最优(不是真值)",
            "t5": "不跑:窗口充分性没证明(不计入局部完整性)"}


if __name__ == "__main__":
    raise SystemExit(main())
