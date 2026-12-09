#!/usr/bin/env python3
"""D84 每次运行的四级计数 + 缺帧 + 数据年龄 + 积压 + 对历史输出的差(PROXY)。只读,不启动任何东西。

分母都写明。缺哪份输入,那一级就写 UNKNOWN,不猜。

- S0 录包:窗口里的雷达 / IMU 行数、历史 /nexwar_loc/lio/odom 条数;
- S1 播放器发出(``d84-play.py`` 的逐条日志 + 汇总);
- S2 引擎收到:``lidar_rx``(每次回调,含提前返回)、``lidar_tiny``、``imu_rx``、``in_seq``(D72 口径);
- S3 引擎消费 / 输出 / 身份;``imu_n = 0``、时戳 < 0 的条数;
- 缺帧:消费帧的报文头间隔(最长、≥ 1 s / ≥ 2 s 个数);播放器发了、引擎没消费的帧数;
- 数据年龄:引擎收到 − 播放器发出(同一个 CLOCK_MONOTONIC,按报文头时戳对);消费 − 收到(排队);
  积压:消费那一刻雷达 / IMU 缓冲长度;
- 卡住:相邻两次收到的墙钟间隔最大值(ICP 阻塞)和对应的报文头间隔;
- 对历史输出(同戳,**不是真值**):平面差、航向差。

用法:d84_count.py --rec rec.jsonl --db DB --t0 S --dur S [--play play.jsonl] [--load load.jsonl]
                   [--rate 1.0] --out count.json
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import struct
from pathlib import Path


def odom_pose(raw: bytes) -> tuple[int, tuple[float, float, float], float | None]:
    """CDR Odometry → (时戳 ns, 位置, 航向 rad)。"""
    sec, nsec = struct.unpack_from("<iI", raw, 4)
    n = struct.unpack_from("<I", raw, 12)[0]
    off = 16 + n
    off += (-off) % 4
    n2 = struct.unpack_from("<I", raw, off)[0]
    off += 4 + n2
    off = 4 + ((off - 4 + 7) // 8) * 8
    x, y, z, qx, qy, qz, qw = struct.unpack_from("<7d", raw, off)
    return sec * 10**9 + nsec, (x, y, z), yaw(qx, qy, qz, qw)


def yaw(qx: float, qy: float, qz: float, qw: float) -> float:
    return math.atan2(2 * (qw * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz))


def pct(xs, q):
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(q * len(s)))], 4) if s else None


def stats(xs):
    return {"n": len(xs), "p50": pct(xs, .5), "p95": pct(xs, .95),
            "max": round(max(xs), 4) if xs else None}


def load_jsonl(p):
    return [json.loads(ln) for ln in open(p) if ln.strip()] if p else []


def bag_window(db, t0, dur):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
    tmin = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
    lo, hi = int(tmin + t0 * 1e9), int(tmin + (t0 + dur) * 1e9)

    def cnt(t):
        return con.execute("SELECT COUNT(*) FROM messages WHERE topic_id=? AND timestamp>=? "
                           "AND timestamp<?", (tid[t], lo, hi)).fetchone()[0]
    hist = {}
    for (r,) in con.execute("SELECT data FROM messages WHERE topic_id=? AND timestamp>=? "
                            "AND timestamp<?", (tid["/nexwar_loc/lio/odom"], lo,
                                                int(hi + 2e9))):
        st, p, yw = odom_pose(bytes(r))
        hist[st] = (p, yw)
    return {"lidar": cnt("/front_lidar"), "imu": cnt("/front_lidar/imu"),
            "hist_odom": len(hist)}, hist


def analyse(rec, play, load, s0, hist, rate=1.0) -> dict:
    out: dict = {"S0_bag_window": s0}
    pl = [r for r in play if "seq" in r]
    summ = [r for r in play if r.get("k") == "summary"]
    if summ:
        out["S1_player"] = {**summ[-1]["published"], "stopped_by": summ[-1].get("stopped_by"),
                            "lockstep": summ[-1].get("lockstep"),
                            "lock_timeouts": summ[-1].get("lock_timeouts")}
    else:
        out["S1_player"] = "UNKNOWN(没有播放器汇总)"
    ids = [r["d"] for r in rec if r.get("k") == "ident"]
    od = [r for r in rec if r.get("k") == "odom"]
    cons = [d["consumed"] for d in ids if d.get("consumed")]
    last = cons[-1] if cons else {}
    out["S2_engine_rx"] = {
        "lidar_rx": last.get("lidar_rx", "UNKNOWN(旧引擎没有这个计数)"),
        "lidar_tiny": last.get("lidar_tiny", "UNKNOWN"),
        "imu_rx": last.get("imu_rx", "UNKNOWN(旧引擎没有这个计数)"),
        "in_seq_max": max((c["in_seq"] for c in cons), default=0),
        "note": "都是最后一次消费时的值:之后收到的不算(下界)"}
    neg = sum(1 for r in od if r["stamp_ns"] < 0)
    out["S3_engine"] = {"consumed": len(cons), "odom_out": len(od), "ident_out": len(ids),
                        "imu_n_zero": sum(1 for c in cons if c.get("imu_n") == 0),
                        "odom_stamp_negative": neg}
    # 缺帧
    hdr = sorted(c["hdr_ns"] for c in cons)
    gaps = [(b - a) / 1e9 for a, b in zip(hdr, hdr[1:], strict=False)]
    out["gaps"] = {"longest_s": round(max(gaps), 3) if gaps else None,
                   "n_ge_1s": sum(1 for g in gaps if g >= 1.0),
                   "n_ge_2s": sum(1 for g in gaps if g >= 2.0)}
    if pl:
        pub_l = {r["hdr_ns"]: r for r in pl if r["t"] == "lidar"}
        cons_h = {c["hdr_ns"] for c in cons}
        out["gaps"]["published_not_consumed"] = len(set(pub_l) - cons_h)
        out["gaps"]["published_lidar"] = len(pub_l)
        age = [(c["recv_mono_ns"] - pub_l[c["hdr_ns"]]["pub_mono_ns"]) / 1e6 for c in cons
               if c["hdr_ns"] in pub_l]
        out["age_ms_recv_minus_pub"] = stats(age)
    else:
        out["age_ms_recv_minus_pub"] = "UNKNOWN(没有播放器逐条日志)"
    out["queue_ms_consume_minus_recv"] = stats(
        [(c["consume_mono_ns"] - c["recv_mono_ns"]) / 1e6 for c in cons if "consume_mono_ns" in c])
    out["backlog_lidar"] = stats([c["backlog"] for c in cons if "backlog" in c])
    out["backlog_imu"] = (stats([c["imu_backlog"] for c in cons]) if cons and "imu_backlog"
                          in cons[0] else "UNKNOWN(旧引擎)")
    rx = sorted((c["recv_mono_ns"], c["hdr_ns"]) for c in cons)
    stall = max(((b[0] - a[0], b[1] - a[1]) for a, b in zip(rx, rx[1:], strict=False)),
                default=None)
    out["stall"] = ({"max_wall_gap_s": round(stall[0] / 1e9, 3),
                     "hdr_gap_there_s": round(stall[1] / 1e9, 3)} if stall else None)
    ratio = [((b[0] - a[0]) * rate) / (b[1] - a[1]) for a, b in zip(rx, rx[1:], strict=False)
             if b[1] > a[1]]
    out["recv_vs_hdr_interval_ratio"] = stats(ratio)
    # 对历史(PROXY)
    dxy, dyaw, have_q = [], [], False
    for r in od:
        h = hist.get(r["stamp_ns"])
        if h is None:
            continue
        dxy.append(math.hypot(r["p"][0] - h[0][0], r["p"][1] - h[0][1]))
        if "q" in r and h[1] is not None:
            have_q = True
            dyaw.append(abs(math.degrees(math.remainder(yaw(*r["q"]) - h[1], math.tau))))
    out["vs_history_PROXY"] = {"same_stamp": len(dxy), "dxy_m": stats(dxy),
                               "dyaw_deg": stats(dyaw) if have_q else
                               "UNKNOWN(记录器没记朝向)"}
    if load:
        out["load"] = {"max_load1": max(s["load1"] for s in load),
                       "min_mem_avail_gib": min(s["mem_avail_gib"] for s in load),
                       "max_psi_mem_full": max(s["psi_mem"].get("full", 0) for s in load),
                       "stops": [s["stop"] for s in load if s.get("stop")]}
    else:
        out["load"] = "UNKNOWN(没有负载采样)"
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rec", required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--t0", type=float, required=True)
    ap.add_argument("--dur", type=float, required=True)
    ap.add_argument("--play")
    ap.add_argument("--load")
    ap.add_argument("--rate", type=float, default=1.0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    s0, hist = bag_window(a.db, a.t0, a.dur)
    res = analyse(load_jsonl(a.rec), load_jsonl(a.play), load_jsonl(a.load), s0, hist, a.rate)
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
