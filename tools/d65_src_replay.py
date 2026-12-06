#!/usr/bin/env python3
"""D65:D53 源端采样身份在**真实录包**上回放(整包,不抽段),外加在真实数据流上注入扰动。

被测的都是生产代码,原样调用、不复制:

- 定位器端:``nexwar_localizer.slioloc.scan_stamp``(从原始 CDR 取点云帧头时间)、
  ``SRC_KEEP``(定位器留的最近点云帧数)、``match_scan``(位姿按时间对到最近一帧,差 ≤ ``SRC_MATCH_S``);
  点云按录包里的**接收顺序**进缓存,位姿到达时对 —— 跟 ``slioros`` 在线时一样(录包的接收顺序近似
  定位器的接收顺序,这一点是近似,如实写);
- 代理端:``BridgeLocalizer._src_drop``(旧会话迟到 / 同会话不前进 → 丢)。

输出(``--out``):``summary.json`` + ``rows.jsonl``(每帧位姿:到达、帧头、对上的帧号、差、代理收不收)。

**身份是推出来的(``derived``),不是 Super-LIO 给的(``native``)**:对上 ≠ 证明真实用了那帧。
错误关联在真数据上没有真值,只能报「歧义」(两帧都在门限里)和合成反例里的分子 / 分母。

用法::

    PYTHONPATH=<wt>/packages/contract/src:<wt>/packages/localizer/src:\\
<wt>/packages/robot-agent/src \\
      python tools/d65_src_replay.py --bag <录包目录> --out <输出目录> [--t0 秒 --t1 秒]
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from nexwar_localizer import slioloc as L

from nexwar_agent.bridge_localizer import BridgeLocalizer

SCAN_TOPIC = "/front_lidar"
POSE_TOPIC = "/nexwar_loc/lio/odom"
#: 位姿流中断超过这么久算一段断档(引擎停了 / 重启)
GAP_S = 1.0


def read_events(bag: Path, t0: float | None, t1: float | None) -> list[tuple[int, str, float]]:
    """(录包接收时间 ns, 'scan' / 'pose', 帧头时间 s),按接收时间排。直接查 sqlite,每条只取前
    12 字节(封装头 + 帧头时间),不读整帧点云。"""
    import sqlite3
    dbs = sorted(Path(bag).glob("*.db3"))
    out = []
    for db in dbs:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
        t_min = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
        lo = int(t_min + t0 * 1e9) if t0 is not None else -1
        hi = int(t_min + t1 * 1e9) if t1 is not None else 1 << 62
        q = ("SELECT timestamp, topic_id, substr(data, 1, 12) FROM messages"
             " WHERE topic_id IN (?, ?) AND timestamp >= ? AND timestamp < ?")
        for t, k, raw in con.execute(q, (tid[SCAN_TOPIC], tid[POSE_TOPIC], lo, hi)):
            kind = "scan" if k == tid[SCAN_TOPIC] else "pose"
            out.append((int(t), kind, L.scan_stamp(bytes(raw))))
        con.close()
    out.sort(key=lambda e: e[0])
    return out


def _agent() -> SimpleNamespace:
    return SimpleNamespace(_src_proof="", _src_retired=collections.deque(maxlen=8), _src_epoch=None,
                           _src_last=0, stale_dropped=0, src_dup_dropped=0)


def match_end(scans, stamp: float, period: float) -> int | None:
    """**对照假设(不是生产代码)**:Super-LIO 位姿时间 = 所用那帧的**扫描结束**时刻 ≈ 帧头 + 一个
    扫描周期。按 ``stamp - period`` 找已收到的那帧,差 ≤ ``SRC_MATCH_S``。周期要按数据标定(CAL)。"""
    return L.match_scan(scans, stamp - period)


def run(events, *, epoch_of=lambda i: "e1", assoc: str = "nearest",
        period: float = 0.1) -> tuple[list[dict], dict]:
    """把事件流过生产的对帧 + 代理丢帧规则。``epoch_of(第几帧位姿)`` 用来注入「引擎重启」。
    ``assoc``:``nearest`` = 生产(D53);``end`` = 对照假设 :func:`match_end`。"""
    scans: collections.deque = collections.deque(maxlen=L.SRC_KEEP)
    n, ag, rows = 0, _agent(), []
    for t, kind, st in events:
        if kind == "scan":
            n += 1
            if st is not None:
                scans.append((st, n))
            continue
        if st is None:
            rows.append({"t": t, "stamp": None, "seq": None, "why": "pose_no_stamp"})
            continue
        ref = st if assoc == "nearest" else st - period
        seq = L.match_scan(scans, ref)
        near = sorted(abs(s - ref) for s, _ in scans)
        amb = len(near) > 1 and near[1] <= L.SRC_MATCH_S
        d = near[0] if near else None
        p = SimpleNamespace(src_epoch=epoch_of(len(rows)) if seq is not None else None,
                            src_seq=seq)
        dropped = BridgeLocalizer._src_drop(ag, p)
        rows.append({"t": t, "stamp": st, "seq": seq, "d": d, "amb": amb, "dropped": dropped,
                     "proof": not ag._src_proof and not dropped,
                     "latest": n, "lag_frames": (n - seq) if seq is not None else None})
    return rows, {"stale_dropped": ag.stale_dropped, "dup_dropped": ag.src_dup_dropped}


def summarize(rows: list[dict], extra: dict) -> dict:
    tot = len(rows)
    matched = [r for r in rows if r.get("seq") is not None]
    proof = [r for r in rows if r.get("proof")]
    # 最长「连续没有源端证明」:按录包接收时间
    longest, cur0, gaps = 0.0, None, []
    for r in rows:
        if r.get("proof"):
            if cur0 is not None:
                longest = max(longest, (r["t"] - cur0) / 1e9)
            cur0 = None
        elif cur0 is None:
            cur0 = r["t"]
    if cur0 is not None and rows:
        longest = max(longest, (rows[-1]["t"] - cur0) / 1e9)
    for a, b in zip(rows, rows[1:], strict=False):
        if (b["t"] - a["t"]) / 1e9 > GAP_S:
            gaps.append(round((b["t"] - a["t"]) / 1e9, 2))
    ds = sorted(r["d"] for r in matched if r.get("d") is not None)
    lag = collections.Counter(r["lag_frames"] for r in matched)

    def q(p):
        return round(ds[min(len(ds) - 1, int(p * len(ds)))] * 1000, 2) if ds else None
    dur = (rows[-1]["t"] - rows[0]["t"]) / 1e9 if len(rows) > 1 else 0.0
    return {
        "poses": tot, "duration_s": round(dur, 1),
        "matched": len(matched), "match_rate": round(len(matched) / tot, 4) if tot else None,
        "with_proof": len(proof), "proof_rate": round(len(proof) / tot, 4) if tot else None,
        "ambiguous": sum(1 for r in matched if r.get("amb")),
        "exact_equal": sum(1 for r in matched if r.get("d") == 0.0),
        "d_ms_p50_p95_p99_max": [q(0.5), q(0.95), q(0.99), q(1.0)],
        "lag_frames_hist": dict(sorted((str(k), v) for k, v in lag.items())),
        "longest_no_proof_s": round(longest, 2),
        "pose_gaps_over_1s": {"n": len(gaps), "max_s": max(gaps) if gaps else 0.0,
                              "list_first20": gaps[:20]},
        "pose_rate_hz": round(tot / dur, 2) if dur else None, **extra}


# ------------------------------------------------------------ 在真实数据流上注入扰动


def perturb(events, kind: str, *, at: float = 0.5, seed: int = 0):
    """返回 (新事件流, epoch_of, 说明)。``at`` = 从第几成的位置开始扰动。"""
    import random
    rnd = random.Random(seed)
    ev = list(events)
    poses = [i for i, e in enumerate(ev) if e[1] == "pose"]
    k = poses[int(len(poses) * at)]

    def epoch_of(i):
        return "e1"
    if kind == "reorder":                     # 位姿两两交换到达顺序(200 对)
        idx = poses[poses.index(k):poses.index(k) + 400]
        for a, b in zip(idx[::2], idx[1::2], strict=False):
            ev[a], ev[b] = (ev[a][0], "pose", ev[b][2]), (ev[b][0], "pose", ev[a][2])
        why = "200 对相邻位姿交换到达顺序"
    elif kind == "backlog":                   # 位姿积压 2 s 后一起到(点云照常)
        t_k = ev[k][0]
        held = [e for e in ev if e[1] == "pose" and t_k <= e[0] < t_k + 2_000_000_000]
        rest = [e for e in ev if not (e[1] == "pose" and t_k <= e[0] < t_k + 2_000_000_000)]
        rel = t_k + 2_000_000_000
        ev = sorted(rest + [(rel + i, "pose", e[2]) for i, e in enumerate(held)],
                    key=lambda e: e[0])
        why = f"{len(held)} 帧位姿积压 2 s 后一起到"
    elif kind == "scan_drop":                 # 定位器丢 30% 点云(随机)
        ev = [e for e in ev if not (e[1] == "scan" and e[0] >= ev[k][0] and rnd.random() < 0.3)]
        why = "从这里起定位器随机丢 30% 点云"
    elif kind == "restart":                   # 引擎重启:换 epoch,之后有一帧旧 epoch 迟到
        i0 = len([e for e in ev[:k] if e[1] == "pose"])
        ev.insert(k + 50, (ev[k + 49][0] + 1, "pose", ev[k - 1][2]))       # 旧帧迟到
        late = i0 + 49

        def epoch_of(i, i0=i0, late=late):
            return "e1" if i < i0 or i == late else "e2"
        why = "引擎重启换 epoch,重启后第 50 帧位置插入一帧旧 epoch 的迟到帧"
    elif kind == "clock_back":                # 定位器 / 雷达钟一起回拨 30 s
        t_k = ev[k][0]
        ev = [(t, kd, (st - 30.0) if (st is not None and t >= t_k) else st) for t, kd, st in ev]
        why = "雷达、位姿帧头一起回拨 30 s"
    elif kind == "freeze":                    # 位姿内容冻结:之后每帧帧头都是同一个旧值
        st0 = ev[k][2]
        ev = [(t, kd, st0 if (kd == "pose" and t >= ev[k][0]) else st) for t, kd, st in ev]
        why = "位姿帧头冻结在同一个旧值(源冻结)"
    elif kind == "old_new_stamp":             # 旧内容盖新时间戳(引擎重发,帧头 = 最新雷达)
        why = "旧位姿内容盖上最新一帧雷达的时间:时间推导看不出(只能靠 3D 打分)"
        out, last_scan = [], None
        for t, kd, st in ev:
            if kd == "scan":
                last_scan = st
            if kd == "pose" and t >= ev[k][0] and last_scan is not None:
                st = last_scan
            out.append((t, kd, st))
        ev = out
    else:
        raise ValueError(kind)
    return ev, epoch_of, why


PERTURB = ("reorder", "backlog", "scan_drop", "restart", "clock_back", "freeze", "old_new_stamp")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--t0", type=float)
    ap.add_argument("--t1", type=float)
    ap.add_argument("--perturb-window", type=float, default=300.0,
                    help="扰动只在一段(秒,从整段中间起)上做,省内存")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    t_read = time.time()
    ev = read_events(a.bag, a.t0, a.t1)
    t_read = time.time() - t_read
    sts = [e[2] for e in ev if e[1] == "scan" and e[2] is not None]
    import statistics
    period = statistics.median(b - a for a, b in zip(sts, sts[1:], strict=False) if 0 < b - a < 0.5)
    rows, extra = run(ev)
    base = summarize(rows, extra)
    # 离线「看得到全部帧」时最近那帧(D53 当时的比法)—— 会对到还没到的下一帧
    allst = sorted(sts)
    import bisect
    off = []
    for _t, kd, st in ev:
        if kd == "pose" and st is not None and allst:
            i = bisect.bisect_left(allst, st)
            c = [allst[j] for j in (i - 1, i) if 0 <= j < len(allst)]
            off.append(min(abs(x - st) for x in c))
    base["offline_lookahead_within_50ms"] = sum(1 for d in off if d <= L.SRC_MATCH_S)
    e_rows, e_extra = run(ev, assoc="end", period=period)
    end = summarize(e_rows, e_extra)
    end["period_s"] = round(period, 5)
    end["identity"] = "对照假设:位姿时间 = 扫描结束(帧头 + 周期),不是生产代码"
    base["read_s"] = round(t_read, 1)
    base["scans"] = sum(1 for e in ev if e[1] == "scan")
    base["identity"] = "derived(定位器按时间推导,不是 Super-LIO 原生)"
    with (a.out / "rows.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    # 扰动:取中间一段
    mid = ev[len(ev) // 2][0]
    seg = [e for e in ev if abs(e[0] - mid) <= a.perturb_window / 2 * 1e9]
    seg_rows, seg_extra = run(seg)
    pert = {"_baseline_segment": summarize(seg_rows, seg_extra)}
    for k in PERTURB:
        e2, epoch_of, why = perturb(seg, k)
        r2, x2 = run(e2, epoch_of=epoch_of)
        s2 = summarize(r2, x2)
        s2["what"] = why
        pert[k] = s2
    pert_end = {}
    for k in PERTURB:
        e2, epoch_of, why = perturb(seg, k)
        r2, x2 = run(e2, epoch_of=epoch_of, assoc="end", period=period)
        s2 = summarize(r2, x2)
        s2["what"] = why
        pert_end[k] = s2
    pert_end["_baseline_segment"] = summarize(*run(seg, assoc="end", period=period))
    out = {"bag": str(a.bag), "window": [a.t0, a.t1], "SRC_MATCH_S": L.SRC_MATCH_S,
           "SRC_KEEP": L.SRC_KEEP, "full": base, "full_end_hypothesis": end, "perturb": pert,
           "perturb_end_hypothesis": pert_end}
    (a.out / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({"full": base}, ensure_ascii=False)[:1500])
    print(json.dumps({"end": end}, ensure_ascii=False)[:1500])
    for name, pp in (("生产", pert), ("对照", pert_end)):
        for k, v in pp.items():
            print(name, k, {x: v[x] for x in ("poses", "match_rate", "proof_rate", "dup_dropped",
                                              "stale_dropped", "longest_no_proof_s", "ambiguous")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
