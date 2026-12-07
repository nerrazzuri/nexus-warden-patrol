#!/usr/bin/env python3
"""D73 引擎段核对:真 ``relocation_node``(D72 补丁,带原生身份)按到达顺序重跑一段录包,把它的位姿
跟**当时生产引擎**录下的 ``/nexwar_loc/lio/odom`` 按**完全相同的时间戳**对(同一帧输入 → 同一个结束时刻;
不做最近时间匹配)。历史输出不是真值,只是「同一引擎、同一地图、同一输入」的对照。

用法:d73_engine_replay_check.py --rec rec.jsonl --db <db3> --t0 S --dur S --out check.json
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import struct
from pathlib import Path


def odom_xyz(raw: bytes) -> tuple[int, tuple[float, float, float]]:
    sec, nsec = struct.unpack_from("<iI", raw, 4)
    n = struct.unpack_from("<I", raw, 12)[0]                 # frame_id 长度
    off = 16 + n
    off += (-off) % 4
    n2 = struct.unpack_from("<I", raw, off)[0]               # child_frame_id
    off += 4 + n2
    off += (-off) % 8                                         # double 对齐(CDR 从第 4 字节算)
    off = 4 + ((off - 4 + 7) // 8) * 8
    x, y, z = struct.unpack_from("<ddd", raw, off)
    return sec * 10**9 + nsec, (x, y, z)


def pct(xs, q):
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(q * len(s)))], 3) if s else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k in ("--rec", "--db", "--out"):
        ap.add_argument(k, required=True)
    ap.add_argument("--t0", type=float, required=True)
    ap.add_argument("--dur", type=float, required=True)
    a = ap.parse_args(argv)
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
    tmin = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
    lo, hi = int(tmin + a.t0 * 1e9), int(tmin + (a.t0 + a.dur + 2) * 1e9)
    hist = dict(odom_xyz(bytes(r)) for (r,) in con.execute(
        "SELECT data FROM messages WHERE topic_id=? AND timestamp>=? AND timestamp<?",
        (tid["/nexwar_loc/lio/odom"], lo, hi)))
    rep = [json.loads(ln) for ln in open(a.rec)]
    od = [r for r in rep if r["k"] == "odom"]
    same = [(r["stamp_ns"], r["p"], hist[r["stamp_ns"]]) for r in od if r["stamp_ns"] in hist]
    d_xy = [math.hypot(p[0] - h[0], p[1] - h[1]) for _, p, h in same]
    d_z = [abs(p[2] - h[2]) for _, p, h in same]
    out = {"replay_odom": len(od), "hist_odom_in_window": len(hist),
           "same_stamp": len(same),
           "replay_stamps_not_in_hist": len(od) - len(same),
           "dxy_m_p50_p95_max": [pct(d_xy, .5), pct(d_xy, .95), round(max(d_xy), 3) if d_xy else None],
           "dz_m_p50_max": [pct(d_z, .5), round(max(d_z), 3) if d_z else None],
           "first_last_dxy": [round(d_xy[0], 3), round(d_xy[-1], 3)] if d_xy else None}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
