#!/usr/bin/env python3
"""SRC-01 离线回放:旁路里程帧 / 诊断版逐回调原始记录 → 证据报告。**只出报告,不升级任何时钟等级**。

    odom_evidence_replay.py [--frames F.jsonl] [--raw R.jsonl] [--model d1max] --out report.json

- ``--frames``:代理这边收到的旁路帧,一行一帧。可以是帧本身(``{"t":"odom",...}``),
  也可以是 ``{"rx_mono_ns": 代理收到时刻, "frame": {...}}``。
  旧旁路(没有 ``ev``)照样能读,只是等级是 ``read``。
- ``--raw``:诊断版旁路 ``NEXWAR_ODOM_RAWLOG`` 写的逐回调记录(``epoch / cb_seq / vendor_ns /
  steady_ns / wall_ns``),用来核实厂家时钟:单调性、重复、频率(50 还是 100 Hz)、跟旁路单调钟 / 墙钟的
  偏差与漂移、有没有跟着墙钟跳。

结论只写「候选」。厂家时钟要升 ``verified``,得把这份报告连同原始数据做成核实记录(带 sha256),走
``nexwar_contract.odom_evidence.vendor_clock_from_record``,并单独评审。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "contract" / "src"))

from nexwar_contract.errors import ContractError  # noqa: E402
from nexwar_contract.odom_evidence import OdomEvidenceTracker, parse_wire  # noqa: E402

#: 判钟域的诊断阈值(不是生产值):残差标准差小于这个、斜率小于这个 → 认为两个钟「同源候选」
SAME_RESID_MS = 2.0
SAME_SLOPE_PPM = 200.0
#: 墙钟单步跳变超过这个算一次跳
WALL_JUMP_MS = 50.0


def _lines(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _fit(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """最小二乘 y = a + b x;回 (a, b, 残差标准差)。"""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    b = 0.0 if sxx == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    a = my - b * mx
    r = [y - (a + b * x) for x, y in zip(xs, ys, strict=True)]
    return a, b, (statistics.pstdev(r) if n > 1 else 0.0)


def frames_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    clock = {"t": 0}
    tr = OdomEvidenceTracker(mono_ns=lambda: clock["t"])
    out: dict[str, Any] = {"n": 0, "with_ev": 0, "ev_error": 0, "link_lost": 0, "throttled": 0,
                           "rejected": {}, "items": {}}
    for i, r in enumerate(rows):
        f = r.get("frame", r)
        if f.get("t") != "odom":
            continue
        out["n"] += 1
        clock["t"] = int(r.get("rx_mono_ns", i * 50_000_000))
        if f.get("ev") is None:
            continue
        try:
            e = parse_wire(f["ev"])
        except ContractError:
            out["ev_error"] += 1
            continue
        out["with_ev"] += 1
        c = tr.feed(e, (f.get("x", 0.0), f.get("y", 0.0), f.get("yaw", 0.0)),
                    (f.get("vx", 0.0), f.get("vy", 0.0), f.get("vyaw", 0.0)))
        out["link_lost"] += c.link_lost
        out["throttled"] += c.throttled
        if not c.ok:
            out["rejected"][c.why] = out["rejected"].get(c.why, 0) + 1
        for k, v in c.items.items():
            out["items"].setdefault(k, {}).setdefault(v, 0)
            out["items"][k][v] += 1
    out["counts"] = dict(tr.counts)
    out["level_without_record"] = ("read" if out["with_ev"] == 0 else "vendor_unverified")
    return out


def _same(o: dict[str, float]) -> bool:
    return o["resid_ms"] < SAME_RESID_MS and abs(o["slope_ppm"]) < SAME_SLOPE_PPM


def raw_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(str(r.get("epoch")), []).append(r)
    rep: dict[str, Any] = {"n": len(rows), "epochs": len(by), "per_epoch": {}}
    for ep, rs in by.items():
        rs.sort(key=lambda r: r["cb_seq"])
        cb = [r["cb_seq"] for r in rs]
        v = [r["vendor_ns"] for r in rs]
        st = [r["steady_ns"] for r in rs]
        wl = [r["wall_ns"] for r in rs]
        d: dict[str, Any] = {"n": len(rs),
                            "cb_gaps": sum(b - a - 1 for a, b in zip(cb, cb[1:], strict=False))}
        dv = [(b - a) / 1e6 for a, b in zip(v, v[1:], strict=False)]
        d["vendor_backwards"] = sum(1 for x in dv if x < 0)
        d["vendor_repeats"] = sum(1 for x in dv if x == 0)
        pos = sorted(x for x in dv if x > 0)
        if pos:
            d["vendor_dt_ms"] = {"p5": pos[len(pos) // 20], "median": statistics.median(pos),
                                 "p95": pos[min(len(pos) - 1, len(pos) * 19 // 20)]}
            d["vendor_rate_hz_candidate"] = round(1000.0 / statistics.median(pos), 1)
        if len(rs) >= 20 and v[-1] > v[0]:
            x = [(t - st[0]) / 1e9 for t in st]
            for name, ref in (("steady", st), ("wall", wl)):
                y = [((vv - v[0]) - (rr - ref[0])) / 1e6 for vv, rr in zip(v, ref, strict=True)]
                _, b, res = _fit(x, y)
                d[f"offset_vs_{name}"] = {"slope_ppm": round(b * 1000.0, 1),
                                          "resid_ms": round(res, 3)}
            dwall = [((b2 - a2) - (s2 - s1)) / 1e6
                     for a2, b2, s1, s2 in zip(wl, wl[1:], st, st[1:], strict=False)]
            d["wall_jumps"] = sum(1 for x in dwall if abs(x) > WALL_JUMP_MS)

            sw, ss = _same(d["offset_vs_wall"]), _same(d["offset_vs_steady"])
            cand = ("same_as_wall" if sw and d["wall_jumps"] > 0
                    else "same_as_steady_or_synced" if ss
                    else "same_as_wall_or_synced" if sw
                    else "independent_or_jittery")
            d["clock_candidate"] = cand
        else:
            d["clock_candidate"] = "insufficient_data"
        rep["per_epoch"][ep] = d
    rep["verdict"] = "UNVERIFIED"          # 本工具从不给 verified
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=Path)
    ap.add_argument("--raw", type=Path)
    ap.add_argument("--model", default="d1max")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    rep: dict[str, Any] = {"model": a.model,
                           "note": "候选结论;升级厂家时钟要核实记录 + 单独评审"}
    if a.frames:
        rep["frames"] = frames_report(_lines(a.frames))
    if a.raw:
        rep["raw"] = raw_report(_lines(a.raw))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False)[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
