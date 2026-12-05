#!/usr/bin/env python3
"""定位器到底处理了哪几帧雷达(用户 12-05「数据传输完整性」P0)。

录包里的雷达帧 ↔ Super-LIO 位姿,逐帧对时刻。

为什么:Super-LIO 输出稳定 10 Hz **不能**说明它没丢输入。它每处理一帧雷达发一条位姿,位姿时刻 = 那帧
雷达的时刻(12-03 B02 实测差 -0.004 s);所以录包里同时有雷达和位姿时,对不上位姿的雷达帧就是定位器
**没处理**的(或者位姿在路上丢了 —— 位姿很小,少见;两者在录包里分不开,照实写)。

**只读录包**,不上 ROS 网、不订话题(现场不加负载)。只解析消息头(CDR 里 header 的
时刻),点云不反序列化。

    python3 tools/lio_frame_match.py <录包目录> [--lidar /front_lidar] [--odom /nexwar_loc/lio/odom]
        [--imu /front_lidar/imu] [--json out.json]

报:雷达 / IMU 的帧数、实际频率、断档、重复、乱序;位姿对上了几帧雷达;**定位器在输出期间漏了哪几帧**
(只算位姿第一帧到最后一帧之间:之前之后是没在跑 / 在等初值,不算丢)。录包自己没收全(笔记本那头丢)
时雷达帧本来就少 —— 那是录包链路的数,跟定位器分开报。
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import statistics as st
import struct
import sys
from collections.abc import Sequence
from pathlib import Path

#: 位姿时刻对雷达时刻,差这么多(秒,扣掉中位偏差后)以内算同一帧。雷达 10 Hz,半个周期以内。
MATCH_TOL_S = 0.03
#: 回放产物的帧完整性要求(用户 12-05:没达到预先定的要求 → 实验 INVALID、地图待复核,
#: 不悄悄当正式基线)。
#: 量的是「位姿输出数 / 录包雷达帧数」—— **代理指标**:分不开「订阅没收到」和「收到没处理」,也含
#: Super-LIO 起步前不出位姿的几帧;不是逐帧证据。暂定 0.95:修复前建图 81%、B02 31–48%,修复后 12 遍
#: 最低 98.4%。跟 ``nexwar_localizer.superlio.REPLAY_MIN_FRAME_RATIO`` 同值(测试核)。
MIN_FRAME_RATIO = 0.95
#: 相邻两帧隔了超过这么多个周期算断档。
GAP_PERIODS = 1.5
#: 连续漏这么多帧以上算「停」(重启、等初值、重定位中):不在跟踪,跟「运行中漏帧」分开数。
STALL_FRAMES = 10


def header_stamp(cdr: bytes) -> float:
    """CDR 序列化的带 header 消息(PointCloud2 / Imu / Odometry):4 字节封装头后面就是 stamp。"""
    s, ns = struct.unpack_from("<iI", cdr, 4)
    return s + ns * 1e-9


def series(stamps: Sequence[float]) -> dict:
    """一条话题按**到达顺序**的时刻:频率、断档、重复、乱序。"""
    n = len(stamps)
    if n < 2:
        return {"n": n}
    back = sum(b < a for a, b in zip(stamps, stamps[1:], strict=False))
    dup = n - len(set(stamps))
    s = sorted(set(stamps))
    d = [b - a for a, b in zip(s, s[1:], strict=False)]
    period = st.median(d)
    gaps = [(a - s[0], b - a) for a, b in zip(s, s[1:], strict=False)
            if b - a > GAP_PERIODS * period]
    missing = sum(max(0, round(g / period) - 1) for _, g in gaps)
    return {"n": n, "span_s": round(s[-1] - s[0], 2), "hz": round((len(s) - 1) / (s[-1] - s[0]), 3),
            "period_s": round(period, 5), "duplicates": dup, "out_of_order": back,
            "gaps": len(gaps), "gap_max_s": round(max(d), 3), "missing_by_gaps": missing,
            "gaps_first": " ".join(f"{t:.1f}s+{g:.2f}" for t, g in gaps[:20])}


def match(lidar: Sequence[float], odom: Sequence[float]) -> dict:
    """每条位姿配最近的雷达帧;扣掉中位偏差后差 ≤ :data:`MATCH_TOL_S` 算对上。

    只看位姿首尾之间的雷达帧。"""
    ls = sorted(set(lidar))
    os_ = sorted(set(odom))
    if not ls or not os_:
        return {"lidar": len(ls), "odom": len(os_), "note": "没有雷达或没有位姿,对不了"}

    def nearest(o: float) -> float:
        i = bisect.bisect_left(ls, o)
        c = [ls[j] for j in (i - 1, i) if 0 <= j < len(ls)]
        return min(c, key=lambda x: abs(o - x))
    off = st.median(o - nearest(o) for o in os_)
    hit: set[float] = set()
    odom_unmatched = 0
    for o in os_:
        x = nearest(o - off)
        if abs(o - off - x) <= MATCH_TOL_S:
            hit.add(x)
        else:
            odom_unmatched += 1
    lo, hi = os_[0] - off - MATCH_TOL_S, os_[-1] - off + MATCH_TOL_S
    inside = [x for x in ls if lo <= x <= hi]
    miss = [x for x in inside if x not in hit]
    # 连续漏的段:(起点相对位姿首帧秒, 漏了几帧)
    runs: list[list[float]] = []
    for x in miss:
        if runs and x - runs[-1][1] < 0.15:
            runs[-1][1] = x
            runs[-1][2] += 1
        else:
            runs.append([x, x, 1])
    stalls = [r for r in runs if r[2] >= STALL_FRAMES]
    short = [r for r in runs if r[2] < STALL_FRAMES]
    stall_frames = int(sum(r[2] for r in stalls))
    running = len(inside) - stall_frames
    run_skip = int(sum(r[2] for r in short))
    return {"offset_s": round(off, 4), "lidar_in_window": len(inside), "processed": len(hit),
            "skipped": len(miss),
            "processed_pct": round(100.0 * len(hit) / len(inside), 2) if inside else None,
            "odom_unmatched": odom_unmatched, "skip_runs": len(runs),
            # 停(连续 ≥ STALL_FRAMES 帧):不在跟踪;运行中漏帧(短的):在跟踪却没处理这一帧
            "stalls": len(stalls), "stall_frames": stall_frames,
            "stalls_list": " ".join(f"{a - lo:.1f}s+{(b - a) + 0.1:.1f}s" for a, b, _ in stalls),
            "running_frames": running, "running_skipped": run_skip,
            "running_skip_runs": len(short),
            "running_processed_pct": round(100.0 * (running - run_skip) / running, 3)
            if running > 0 else None,
            "skip_runs_first": " ".join(f"{a - lo:.1f}s×{int(k)}" for a, _, k in runs[:30]),
            "window_s": round(hi - lo, 1)}


def meta_count(bag: Path, topic: str) -> int | None:
    """录包 ``metadata.yaml`` 里这个话题的消息数(不读包);读不到是 None。"""
    try:
        text = (Path(bag) / "metadata.yaml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"name: " + re.escape(topic) + r"\n(?:.*\n){0,12}?\s*message_count: (\d+)", text)
    return int(m.group(1)) if m else None


def integrity(bag: Path, lio_bag: Path, *, lidar: str = "/front_lidar",
              odom: str = "/lio/odom") -> dict:
    """回放用的录包 vs 回放输出,跟 :data:`MIN_FRAME_RATIO` 比;不跟被测代码走(老代码的产物也能核)。

    优先**逐帧对时**,只算位姿第一帧到最后一帧之间的雷达帧(重定位模式起步时等初值、不出位姿,
    那段不算丢;12-05 B02 按条数只有 82%,逐帧 98.4%),中途的停顿照算。读不出时刻才退回按条数
    (``metadata.yaml``,建图模式适用)。不够或数不出来都带 ``invalid``。"""
    d: dict = {"min_ratio": MIN_FRAME_RATIO}
    try:
        got = read(Path(bag), [lidar]) | read(Path(lio_bag), [odom])
        m = match(got[lidar], got[odom])
        ratio = round(m["processed_pct"] / 100.0, 4) if m.get("processed_pct") is not None else None
        d.update({"method": "逐帧对时(位姿首尾之间,代理指标)", "ratio": ratio,
                  "lidar_in_window": m.get("lidar_in_window"), "processed": m.get("processed"),
                  "stalls": m.get("stalls"), "bag_lidar": len(got[lidar]),
                  "odom_out": len(got[odom])})
    except Exception:                                        # noqa: BLE001 读不了时刻 → 按条数
        n_lidar, n_odom = meta_count(bag, lidar), meta_count(lio_bag, odom)
        ratio = round(n_odom / n_lidar, 4) if n_lidar and n_odom is not None else None
        d.update({"method": "按条数(位姿输出数 / 录包雷达帧数,代理指标;重定位模式偏低)",
                  "ratio": ratio, "bag_lidar": n_lidar, "odom_out": n_odom})
    if d["ratio"] is None:
        d["invalid"] = f"帧数 UNKNOWN({lidar} 或 {odom} 读不到)"
    elif d["ratio"] < MIN_FRAME_RATIO:
        d["invalid"] = (f"{d['method'].split('(')[0]}:只有 {d['ratio']:.1%} 的雷达帧有位姿"
                        f"(要求 ≥ {MIN_FRAME_RATIO:.0%})")
    return d


def read(bag: Path, topics: Sequence[str]) -> dict[str, list[float]]:
    """``.db3`` 直接用 sqlite 读(不要 ROS 环境,现场笔记本少一处出错);mcap 走 rosbag2_py。"""
    dbs = sorted(bag.glob("*.db3"))
    if dbs:
        import sqlite3
        out: dict[str, list[float]] = {}
        for db in dbs:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            ids = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
            for t in topics:
                if t in ids:
                    out.setdefault(t, []).extend(
                        header_stamp(d) for (d,) in con.execute(
                            "SELECT substr(data, 1, 16) FROM messages WHERE topic_id=? "
                            "ORDER BY timestamp",
                            (ids[t],)))
            con.close()
        return out
    import rosbag2_py
    storage = "mcap" if any(bag.glob("*.mcap")) else "sqlite3"
    rd = rosbag2_py.SequentialReader()
    rd.open(rosbag2_py.StorageOptions(uri=str(bag), storage_id=storage),
            rosbag2_py.ConverterOptions("", ""))
    have = {m.name for m in rd.get_all_topics_and_types()}
    want = [t for t in topics if t in have]
    rd.set_filter(rosbag2_py.StorageFilter(topics=want))
    out: dict[str, list[float]] = {t: [] for t in want}
    while rd.has_next():
        t, data, _ = rd.read_next()
        out[t].append(header_stamp(data))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("bag", type=Path)
    ap.add_argument("--lidar", default="/front_lidar")
    ap.add_argument("--odom", default="/nexwar_loc/lio/odom")
    ap.add_argument("--imu", default="/front_lidar/imu")
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--lidar-bag", type=Path, default=None,
                    help="雷达 / IMU 从这个录包读(台式机回放:位姿在回放输出 lio_bag 里,"
                         "配 --odom /lio/odom)")
    a = ap.parse_args(argv)
    if a.lidar_bag is not None:
        got = read(a.lidar_bag, [a.lidar, a.imu]) | read(a.bag, [a.odom])
    else:
        got = read(a.bag, [a.lidar, a.odom, a.imu])
    rep: dict = {"bag": str(a.bag)}
    for name, t in (("lidar", a.lidar), ("imu", a.imu), ("odom", a.odom)):
        rep[name] = series(got[t]) if t in got else {"n": "UNKNOWN(录包里没有 " + t + ")"}
    if a.lidar in got and a.odom in got:
        rep["match"] = match(got[a.lidar], got[a.odom])
    else:
        rep["match"] = {"note": "UNKNOWN:录包里缺雷达或位姿,分不清定位器处理了几帧"}
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    if a.json:
        a.json.write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
