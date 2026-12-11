#!/usr/bin/env python3
"""3D-P0 第 3 轮 P3D-C6:把代理的影子记录(``shadow3d.*.jsonl``)和周期记录(``NEXWAR_CYCLE_LOG``)
转成 RES R05 v3b 判读的输入(``research/navbench/p3d/shadow_judge.py`` @3abe2b10 的 shadow / timing 格式)。

    shadow3d_to_v3b.py --shadow DIR --cycle-on F1 --cycle-off F2 --out DIR

输出 ``shadow.jsonl``、``timing_on.jsonl``、``timing_off.jsonl``。生产 / 基线记录(``prod`` / ``base``:
``{t, session, map_digest, pose, permit, permit_id}``)代理现在不单独导出 —— 判读要的话这一项
记 BLOCKED(见第 3 轮报告);``truth`` 可选。没有真机日志时这个工具只在合成记录上测过。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def outcome(row: dict[str, Any]) -> str:
    sh = row.get("shadow") or {}
    disc = row.get("discard") or ""
    if disc in ("timeout", "late") or sh.get("void") in ("timeout", "late"):
        return "timeout"
    if disc or row.get("shadow_error") or not sh:
        return "error"
    if sh.get("decision") == "accept" and sh.get("pose") is not None:
        return "accept_shadow"
    return "reject"


def shadow_row(row: dict[str, Any]) -> dict[str, Any]:
    q, sh, cost = row["query"], row.get("shadow") or {}, row.get("cost") or {}
    forms = ((sh.get("evidence") or {}).get("forms")) or {}
    f = forms.get("L") if (forms.get("L") or {}).get("query") else forms.get("S") or {}
    f = f or {}
    integ = f.get("input_integrity") or {}
    cov = (f.get("map_coverage") or {})
    mi = q.get("map_identity")
    pose = sh.get("pose")
    return {"req_id": q["qid"], "epoch": q.get("src_epoch"), "seq": q.get("src_seq"),
            "session": q.get("loc_session"),
            "map_digest": mi[3] if mi else q.get("map_digest"),
            "t_req": q.get("mono_s"), "t_in": cost.get("t_in"), "t_done": cost.get("t_done"),
            "outcome": outcome(row), "n_pts": (f.get("query") or {}).get("n_pts"),
            "sectors": cov.get("sectors8"), "frames": integ.get("n_frames"),
            "frames_expected": integ.get("expected_frames"),
            "best": None if pose is None else {"x": pose[0], "y": pose[1], "yaw": pose[2]},
            "writes": [], "gen": q.get("gen"), "discard": row.get("discard") or ""}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shadow", type=Path, required=True)
    ap.add_argument("--cycle-on", type=Path)
    ap.add_argument("--cycle-off", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(a.out / "shadow.jsonl", "w", encoding="utf-8") as fo:
        for f in sorted(a.shadow.glob("shadow3d.*.jsonl"), reverse=True):
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    fo.write(json.dumps(shadow_row(json.loads(line)), ensure_ascii=False) + "\n")
                    n += 1
    for tag, src in (("on", a.cycle_on), ("off", a.cycle_off)):
        if src is None:
            continue
        with open(a.out / f"timing_{tag}.jsonl", "w", encoding="utf-8") as fo:
            for line in src.read_text(encoding="utf-8").splitlines():
                d = json.loads(line)
                if d.get("loop") in ("loc", "ctl"):
                    fo.write(json.dumps({"loop": d["loop"], "t": d["t"],
                                         "period_ms": d["period_ms"]}) + "\n")
    print(json.dumps({"shadow_rows": n, "out": str(a.out)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
