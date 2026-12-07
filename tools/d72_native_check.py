#!/usr/bin/env python3
"""D72:核对 Super-LIO 原生消费身份(补丁 ``lio.nexwar.src_ident``)在真录包回放上的结果。

输入:回放时记下的 ``rec.jsonl``(每行 ``odom`` 或 ``ident``)、录包数据库、回放起点 / 时长。
核对(**不**拿推导规则当答案,只拿录包里真实存在的东西对照):

1. 每条输出位姿有没有**恰好一条**身份,且 ``odom_stamp_ns`` 一样;
2. 身份里「消费的那帧」的帧头是不是录包里真有的一帧 ``/front_lidar``;
3. ``in_seq`` 是不是跟回放发出去的雷达帧顺序一致(第 n 帧帧头 = 录包窗口里第 n 帧帧头);
4. 输出时间戳跟消费那帧的结束时刻差多少(D65 推导规则说是帧头 + 一个周期);
5. 跟 D65 两条推导规则比:按到达顺序「最近一帧」/「位姿帧头 − 0.1 s」各对上多少,对上的是不是原生
   身份说的那一帧(推导覆盖率 ≠ 正确率);
6. 延迟(收到 → 消费 → 发出)P50 / P95 / 最大;积压、丢旧帧计数。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import struct
import sys
from pathlib import Path


def stamp(raw: bytes) -> int:
    sec, nsec = struct.unpack_from("<iI", raw, 4)          # CDR:4 字节封装头 + header.stamp
    return sec * 1_000_000_000 + nsec


def pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 2)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rec", type=Path, required=True)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--t0", type=float, required=True)
    ap.add_argument("--dur", type=float, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
    tmin = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
    lo, hi = int(tmin + a.t0 * 1e9), int(tmin + (a.t0 + a.dur) * 1e9)
    scans = [(ts, stamp(bytes(raw))) for ts, raw in con.execute(
        "SELECT timestamp, data FROM messages WHERE topic_id = ? AND timestamp >= ? AND "
        "timestamp < ? ORDER BY timestamp", (tid["/front_lidar"], lo, hi))]
    hdrs = [h for _, h in scans]
    hdr_set = set(hdrs)
    odom, ident = [], []
    for line in a.rec.read_text().splitlines():
        r = json.loads(line)
        (odom if r["k"] == "odom" else ident).append(r)
    by_stamp: dict[int, list] = {}
    for r in ident:
        by_stamp.setdefault(r["d"]["odom_stamp_ns"], []).append(r["d"])
    rep: dict = {"scans_in_window": len(scans), "odom": len(odom), "ident": len(ident)}
    exactly_one = sum(1 for o in odom if len(by_stamp.get(o["stamp_ns"], [])) == 1)
    rep["odom_with_exactly_one_ident"] = exactly_one
    null_consumed = sum(1 for d in (r["d"] for r in ident) if d["consumed"] is None)
    rep["ident_consumed_null"] = null_consumed
    cons = [r["d"] for r in ident if r["d"]["consumed"] is not None]
    rep["consumed_hdr_in_bag"] = sum(1 for d in cons if d["consumed"]["hdr_ns"] in hdr_set)
    # in_seq = 引擎**自己收到**的第几帧(传输丢的帧它没收到,不计),所以不能跟录包序号比;
    # 只核:随输出单调增、帧头也单调增(引擎不回头吃旧帧)
    ins = [d["consumed"]["in_seq"] for d in cons]
    hs = [d["consumed"]["hdr_ns"] for d in cons]
    rep["in_seq_strictly_increasing"] = all(b > a for a, b in zip(ins, ins[1:]))
    rep["consumed_hdr_strictly_increasing"] = all(b > a for a, b in zip(hs, hs[1:]))
    rep["engine_received_frames"] = max(ins, default=0)
    rep["received_without_output"] = (max(ins) - len(set(ins))) if ins else None
    bag_idx = {h: i for i, h in enumerate(hdrs)}
    span = [bag_idx[h] for h in hs if h in bag_idx]
    rep["bag_frames_in_consumed_span"] = (max(span) - min(span) + 1) if span else None
    dt_end = [(d["odom_stamp_ns"] - d["consumed"]["end_ns"]) / 1e6 for d in cons]
    dt_hdr = [(d["odom_stamp_ns"] - d["consumed"]["hdr_ns"]) / 1e6 for d in cons]
    rep["odom_minus_end_ms_p50_p95_max"] = [pct(dt_end, .5), pct(dt_end, .95),
                                            max(dt_end, default=None)]
    rep["odom_minus_hdr_ms_p50_p95_max"] = [pct(dt_hdr, .5), pct(dt_hdr, .95),
                                            max(dt_hdr, default=None)]
    # D65 两条推导规则(按本次回放的到达顺序):对上的是不是原生身份说的那一帧
    truth = {d["odom_stamp_ns"]: d["consumed"]["hdr_ns"] for d in cons}
    rule_prod = rule_end = right_prod = right_end = 0
    for o in odom:
        s = o["stamp_ns"]
        if s not in truth:
            continue
        near = min(hdrs, key=lambda h: abs(h - s)) if hdrs else None   # 生产:最近一帧 ±50 ms
        if near is not None and abs(near - s) <= 50_000_000:
            rule_prod += 1
            right_prod += near == truth[s]
        end = min(hdrs, key=lambda h: abs(h - (s - 100_000_000))) if hdrs else None
        if end is not None and abs(end - (s - 100_000_000)) <= 50_000_000:
            rule_end += 1
            right_end += end == truth[s]
    rep["derived_rules_vs_native"] = {
        "production_nearest": {"associated": rule_prod, "correct": right_prod},
        "end_minus_period": {"associated": rule_end, "correct": right_end}}
    lat_c = [(d["consumed"]["consume_mono_ns"] - d["consumed"]["recv_mono_ns"]) / 1e6
             for d in cons]
    lat_p = [(d["pub_mono_ns"] - d["consumed"]["recv_mono_ns"]) / 1e6 for d in cons]
    rep["recv_to_consume_ms_p50_p95_max"] = [pct(lat_c, .5), pct(lat_c, .95),
                                             round(max(lat_c), 2) if lat_c else None]
    rep["recv_to_publish_ms_p50_p95_max"] = [pct(lat_p, .5), pct(lat_p, .95),
                                             round(max(lat_p), 2) if lat_p else None]
    rep["backlog_max"] = max((d["consumed"]["backlog"] for d in cons), default=None)
    rep["dropped_old_last"] = ident[-1]["d"]["dropped_old"] if ident else None
    rep["epochs"] = sorted({r["d"]["epoch"] for r in ident})
    outs = [r["d"]["out_seq"] for r in ident]
    rep["out_seq_contiguous"] = outs == list(range(1, len(outs) + 1))
    a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    print(json.dumps(rep, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
