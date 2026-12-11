#!/usr/bin/env python3
"""3D-P0 第 3 / 4 轮:把代理的影子记录(``shadow3d.*.jsonl``)、
身份事件流(``events/identity_events.*.jsonl``)、生产 / 基线记录(``NEXWAR_PROD_LOG``)和周期记录(``NEXWAR_CYCLE_LOG``)转成 RES R05 v3b 判读的输入
(``research/navbench/p3d/shadow_judge.py`` @3abe2b10 的 shadow / prod / base / timing 格式)。

    shadow3d_to_v3b.py --shadow DIR [--prod F] [--base F] [--cycle-on F1] [--cycle-off F2] --out DIR

第 4 轮 F(RES 9513ffdd R-V2-06 的三条风险):

- ``writes`` **不再写死成空数组**:有生产记录(带实际写回监控)时,按影子查询的 ``t_in`` ~ ``t_done``
  区间取监控到的、来自影子的写;没开监控(没给 ``--prod``,或记录里没有 ``monitor`` 行)→ ``null``
  (UNKNOWN),不冒充「没有写回」。
- 作废 / 撤销**不再统一成** ``error``:历史诊断(身份变过、迟到)记 ``historical``,其余作废记
  ``void``;每行带 ``evidence_class``、``session_at_done``、``gen_at_done``。
- 周期:``timing`` 的 ``loc`` **只**来自定位后端(``loc_backend``),``ctl`` **只**来自执行端
  (``exec``);代理自己的循环(``agent_loc`` / ``agent_ctl``)不冒充,没有就不写并在摘要里记
  ``BLOCKED``。

没有真机日志时这个工具只在合成记录上测过。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

#: 周期来源 → v3b 的循环名(代理自己的循环不映射)
LOOP_MAP = {"loc_backend": "loc", "exec": "ctl"}


def outcome(row: dict[str, Any]) -> str:
    sh = row.get("shadow") or {}
    disc = row.get("discard") or ""
    cls = row.get("evidence_class") or ("current_run" if not disc else "void")
    if disc in ("timeout", "late", "late_attempt", "attempt_expired") or \
            sh.get("void") in ("timeout", "late"):
        return "timeout"
    if cls == "historical_diagnostic":
        return "historical"
    if disc:
        return "void"
    if row.get("shadow_error") or not sh:
        return "error"
    if sh.get("decision") == "accept" and sh.get("pose") is not None:
        return "accept_shadow"
    return "reject"


def _writes(prod: list[dict[str, Any]] | None, t0: Any, t1: Any) -> list[dict[str, Any]] | None:
    """监控到的、来自影子的生产写(在 [t0, t1] 里)。没开监控 → None(UNKNOWN)。"""
    if prod is None or not any(r.get("kind") == "monitor" for r in prod):
        return None
    if t0 is None or t1 is None:
        return None
    return [{"t": r["t"], "target": r.get("target")} for r in prod
            if r.get("kind") == "write" and r.get("from_shadow") and t0 <= r.get("t", -1) <= t1]


def shadow_row(row: dict[str, Any], prod: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    q, sh, cost = row["query"], row.get("shadow") or {}, row.get("cost") or {}
    forms = ((sh.get("evidence") or {}).get("forms")) or {}
    f = forms.get("L") or {}                              # 第 4 轮 B4:L 是主输入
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
            "writes": _writes(prod, cost.get("t_in"), cost.get("t_done")),
            "writes_measured": _writes(prod, 0, 0) is not None,
            "gen": q.get("gen"), "discard": row.get("discard") or "",
            "evidence_class": row.get("evidence_class"), "purpose": q.get("purpose"),
            "session_at_done": row.get("session_at_done"), "gen_at_done": row.get("gen_at_done")}


def _jsonl(p: Path | None) -> list[dict[str, Any]] | None:
    if p is None:
        return None
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shadow", type=Path, required=True)
    ap.add_argument("--prod", type=Path, help="影子开那一轮的生产记录(NEXWAR_PROD_LOG)")
    ap.add_argument("--base", type=Path, help="影子关那一轮的基线记录(NEXWAR_PROD_LOG)")
    ap.add_argument("--cycle-on", type=Path)
    ap.add_argument("--cycle-off", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    prod = _jsonl(a.prod)
    summary: dict[str, Any] = {"out": str(a.out)}
    n = 0
    with open(a.out / "shadow.jsonl", "w", encoding="utf-8") as fo:
        for f in sorted(a.shadow.glob("shadow3d.*.jsonl"), reverse=True):
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    fo.write(json.dumps(shadow_row(json.loads(line), prod),
                                        ensure_ascii=False) + "\n")
                    n += 1
    summary["shadow_rows"] = n
    ev = sorted((a.shadow / "events").glob("identity_events.*.jsonl"), reverse=True)
    with open(a.out / "identity_events.jsonl", "w", encoding="utf-8") as fo:
        for f in ev:
            fo.write(f.read_text(encoding="utf-8"))
    summary["identity_events"] = "present" if ev else "BLOCKED(没有身份事件流)"
    for tag, rows in (("prod", prod), ("base", _jsonl(a.base))):
        if rows is None:
            summary[tag] = "BLOCKED(没给生产 / 基线记录)"
            continue
        with open(a.out / f"{tag}.jsonl", "w", encoding="utf-8") as fo:
            for r in rows:
                if r.get("kind") == "sample":
                    fo.write(json.dumps({k: r.get(k) for k in (
                        "t", "session", "map_digest", "pose", "permit", "permit_id")}) + "\n")
        summary[tag] = "present"
    for tag, src in (("on", a.cycle_on), ("off", a.cycle_off)):
        if src is None:
            summary[f"timing_{tag}"] = "BLOCKED(没给周期记录)"
            continue
        seen: set[str] = set()
        with open(a.out / f"timing_{tag}.jsonl", "w", encoding="utf-8") as fo:
            for d in _jsonl(src) or []:
                lp = LOOP_MAP.get(d.get("loop"))
                if lp is not None:
                    seen.add(lp)
                    fo.write(json.dumps({"loop": lp, "t": d["t"],
                                         "period_ms": d["period_ms"]}) + "\n")
        summary[f"timing_{tag}"] = {lp: ("present" if lp in seen else
                                         "BLOCKED(没有定位后端 / 执行端周期;代理循环不冒充)")
                                    for lp in ("loc", "ctl")}
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
