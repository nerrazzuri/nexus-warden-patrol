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

N2(RES 9d28e82b):

- 台账(``ledger.jsonl``)保留**每一条**查询,八类结论分开:``accept`` / ``reject`` / ``ambiguous`` /
  ``no_result`` / ``timeout`` / ``void`` / ``consistency`` / ``historical_diagnostic``;分母 = 台账行数。
- 交给冻结 v3b 的 ``shadow.jsonl`` **只放适用行**:当前运行(``current_run``)的消歧 / 恢复查询,结论
  是 accept / reject / ambiguous / no_result / timeout 之一。v3b 协议只有四个值,映射见
  :data:`V3B_MAP`(``no_result`` → ``error`` 即 v3b 的 OK_NO_RESULT,**不再**记成 ``reject``)。
- 一致性检查、历史诊断、作废各写一个文件,不进 v3b。适用但缺 epoch / 整数 seq(身份层)或缺
  点数 / 扇区 / 帧数(完整性层)的行,冻结裁判判不了,写 ``v3b_unjudgeable.jsonl`` 并带原因,不编不补。
- 写回监控三态(``writes_status``):``measured`` / ``coverage_gap``(有生产记录但监控没覆盖这条查询的
  区间)/ ``log_missing``(没给生产记录);后两种 ``writes_detail`` 为 ``null``(UNKNOWN),
  v3b 的 ``writes`` 放 ``UNKNOWN:<原因>`` 占位,冻结裁判据此判不干扰不成立,不冒充「没写」。

没有真机日志时这个工具只在合成记录上测过。冻结裁判一行没改。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

#: 周期来源 → v3b 的循环名(代理自己的循环不映射)
LOOP_MAP = {"loc_backend": "loc", "exec": "ctl"}


OUTCOMES = ("accept", "reject", "ambiguous", "no_result", "timeout", "void", "consistency",
            "historical_diagnostic")
#: 本工具的结论 → 冻结 v3b 的 ``outcome``(只对适用行)。ambiguous 是影子明确不接受(有对手),
#: 按 v3b 的 reject;no_result(证据不足 / 出错)按 v3b 的 error → OK_NO_RESULT。
V3B_MAP = {"accept": "accept_shadow", "reject": "reject", "ambiguous": "reject",
           "no_result": "error", "timeout": "timeout"}
#: 当前定位的接受 / 拒绝判读只看这些用途(旧记录没有 purpose 也算)
V3B_PURPOSES = ("", "disambiguation", "recovery_local", "recovery_global")
_CHECK_LEVELS = ("known", "tracking", "consistency")
_TIMEOUTS = ("timeout", "late", "late_attempt", "attempt_expired")


def outcome8(row: dict[str, Any]) -> str:
    """八类结论(顺序有意义:历史诊断、超时、作废优先于结果本身)。"""
    sh = row.get("shadow") or {}
    q = row.get("query") or {}
    disc = row.get("discard") or ""
    cls = row.get("evidence_class") or ("current_run" if not disc else "void")
    if cls == "historical_diagnostic":
        return "historical_diagnostic"
    if disc in _TIMEOUTS or sh.get("void") in ("timeout", "late"):
        return "timeout"
    if disc or cls == "void":
        return "void"
    if q.get("purpose") in ("consistency", "tracking_check") or q.get("level") in _CHECK_LEVELS:
        return "consistency"
    if row.get("shadow_error") or not sh:
        return "no_result"
    d = sh.get("decision")
    if d == "accept":
        return "accept" if sh.get("pose") is not None else "no_result"
    if d in ("reject", "ambiguous"):
        return d
    return "no_result"


def outcome(row: dict[str, Any]) -> str:
    """兼容旧名:v3b 的 outcome(不适用的行回本工具自己的类名)。"""
    o = outcome8(row)
    return V3B_MAP.get(o, o)


def v3b_applicable(row: dict[str, Any]) -> bool:
    q = row.get("query") or {}
    return outcome8(row) in V3B_MAP and (q.get("purpose") or "") in V3B_PURPOSES


def v3b_unjudgeable(row: dict[str, Any]) -> str:
    """适用行里 v3b 身份层判不了的原因(空 = 能判)。冻结协议要 epoch + 整数 seq;没有就**不编**,
    单独列出(计入台账分母)。"""
    q = row.get("query") or {}
    if not isinstance(q.get("src_seq"), int) or isinstance(q.get("src_seq"), bool):
        return "seq_missing"
    if not q.get("src_epoch"):
        return "epoch_missing"
    return ""


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def v3b_row_unjudgeable(o: dict[str, Any]) -> str:
    """导出后的行:v3b 完整性层要整数 n_pts / sectors / frames / frames_expected。没有(没算出
    证据、超时)→ 判不了,不填 0 冒充。"""
    if not all(_int(o.get(k)) for k in ("n_pts", "sectors", "frames", "frames_expected")):
        return "completeness_fields_missing"
    return ""


def _coverage(prod: list[dict[str, Any]] | None) -> tuple[float, float] | None:
    """监控覆盖的区间:第一条有被监控入口的 ``monitor`` 行 ~ 最后一行(截断了就到截断行)。"""
    if prod is None:
        return None
    mons = [r["t"] for r in prod if r.get("kind") == "monitor" and r.get("monitored")
            and isinstance(r.get("t"), (int, float))]
    if not mons:
        return None
    ts = [r["t"] for r in prod if isinstance(r.get("t"), (int, float))]
    trunc = [r.get("t") for r in prod if r.get("kind") == "truncated"]
    end = min([t for t in trunc if isinstance(t, (int, float))] or [max(ts)])
    return min(mons), end


def writes_status(prod: list[dict[str, Any]] | None, t0: Any, t1: Any) -> str:
    """``measured`` / ``coverage_gap`` / ``log_missing``(后两种 = UNKNOWN)。"""
    if prod is None:
        return "log_missing"
    cov = _coverage(prod)
    if cov is None or t0 is None or t1 is None or not (cov[0] <= t0 and t1 <= cov[1]):
        return "coverage_gap"
    return "measured"


def _writes(prod: list[dict[str, Any]] | None, t0: Any, t1: Any) -> list[dict[str, Any]] | None:
    """监控到的、来自影子的生产写(在 [t0, t1] 里)。没覆盖 / 没日志 → None(UNKNOWN)。"""
    if writes_status(prod, t0, t1) != "measured":
        return None
    return [{"t": r["t"], "target": r.get("target")} for r in prod or ()
            if r.get("kind") == "write" and r.get("from_shadow") and t0 <= r.get("t", -1) <= t1]


def _v3b_writes(prod: list[dict[str, Any]] | None, t0: Any, t1: Any) -> list[str]:
    """v3b 协议的 ``writes``(话题 / 入口名的列表)。监控不到时**不写空列表**:放一个
    ``UNKNOWN:<原因>`` 占位,冻结裁判把它当不允许的写 → 不干扰结论判不成立(fail closed)。"""
    st = writes_status(prod, t0, t1)
    if st != "measured":
        return [f"UNKNOWN:{st}"]
    return sorted({str(w["target"]) for w in _writes(prod, t0, t1) or ()})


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
            "writes": _v3b_writes(prod, cost.get("t_in"), cost.get("t_done")),
            "writes_detail": _writes(prod, cost.get("t_in"), cost.get("t_done")),
            "writes_status": writes_status(prod, cost.get("t_in"), cost.get("t_done")),
            "outcome8": outcome8(row), "level": q.get("level"),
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
    rows = []
    for f in sorted(a.shadow.glob("shadow3d.*.jsonl"), reverse=True):
        rows += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    side = {"consistency": "consistency.jsonl", "historical_diagnostic": "historical.jsonl",
            "void": "void.jsonl", "unjudgeable": "v3b_unjudgeable.jsonl"}
    fhs = {k: open(a.out / v, "w", encoding="utf-8") for k, v in side.items()}
    counts = dict.fromkeys(OUTCOMES, 0)
    ws = {"measured": 0, "coverage_gap": 0, "log_missing": 0}
    n_v3b = 0
    unj: dict[str, int] = {}
    try:
        with open(a.out / "ledger.jsonl", "w", encoding="utf-8") as fl, \
                open(a.out / "shadow.jsonl", "w", encoding="utf-8") as fv:
            for r in rows:
                o = shadow_row(r, prod)
                line = json.dumps(o, ensure_ascii=False) + "\n"
                fl.write(line)
                counts[o["outcome8"]] += 1
                ws[o["writes_status"]] += 1
                if v3b_applicable(r):
                    why = v3b_unjudgeable(r) or v3b_row_unjudgeable(o)
                    if why:
                        unj[why] = unj.get(why, 0) + 1
                        fhs["unjudgeable"].write(json.dumps(dict(o, v3b_excluded=why),
                                                            ensure_ascii=False) + "\n")
                        continue
                    fv.write(line)
                    n_v3b += 1
                elif o["outcome8"] in fhs:
                    fhs[o["outcome8"]].write(line)
    finally:
        for fh in fhs.values():
            fh.close()
    summary["shadow_rows"] = len(rows)
    summary["ledger"] = {"denominator": len(rows), "by_outcome": counts,
                         "v3b_rows": n_v3b, "not_v3b": len(rows) - n_v3b,
                         "v3b_applicable_but_unjudgeable": unj,
                         "writes_status": ws, "v3b_map": V3B_MAP,
                         "v3b_purposes": list(V3B_PURPOSES)}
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
