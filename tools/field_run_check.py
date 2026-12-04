#!/usr/bin/env python3
"""现场每组实验结束**立刻**查数据完整性(Phase 6 L1/L2,用户 12-04:「每组实验结束后立即检查,
而不是全部做完才检查」)。

只读录包(rosbag2 sqlite3 ``.db3``,不要 ROS 环境),查:

- 必录话题在不在、条数、平均频率是否到下限(下限按 12-03 原包实测的约 80%);
- 每个话题最大的断档(接收时刻相邻两条的最大间隔)有没有超限;
- 录包时长、起止时刻(接收时刻 = 录包那台机器的系统钟);
- 可选 ``--control-log``:``field_control_watch.py`` 的 JSONL,这一段时间里控制权是否一直在 Orin。

输出一张表,最后一行 ``RESULT PASS`` / ``RESULT FAIL``(退出码 0 / 1)。FAIL 的组要当场重录,
不要带回去再发现。

用法::

    python3 tools/field_run_check.py <录包目录或 .db3> [--control-log ctl.jsonl] [--json out.json]
    python3 tools/field_run_check.py <...> --profile static   # L1 静止组:不要求里程在动
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

#: 话题 → (最低频率 Hz, 最大允许断档 s)。12-03 原包实测:雷达 9.9 Hz、雷达 IMU 199 Hz、腿式里程
#: 48 Hz、Super-LIO 输出 8.4 Hz、/odom/current_pose 28.5 Hz、/tf 37 Hz。下限取约 80%。
REQUIRED: dict[str, tuple[float, float]] = {
    "/front_lidar": (8.0, 0.5),
    "/rear_lidar": (8.0, 0.5),
    "/front_lidar/imu": (160.0, 0.1),
    "/rear_lidar/imu": (160.0, 0.1),
    "/odom/mc_odom": (38.0, 0.3),
    "/odom/current_pose": (20.0, 0.5),
    "/tf": (20.0, 0.5),
    "/tf_static": (0.0, float("inf")),
}
#: 定位器在跑时才有的(build 39 的 Super-LIO 输出);``--profile nolio`` 不要求。
LIO: dict[str, tuple[float, float]] = {
    "/nexwar_loc/lio/odom": (6.5, 1.0),
    "/nexwar_loc/lio/robo/odom": (130.0, 0.2),
}
#: 录了最好、没有只提醒(12-03 原包里 0 条)。
WANTED = ("/imu_driver/imu_central", "/uni_best_nav", "/cmd_vel")
ORIN = "192.168.168.100"


def _db(path: Path) -> Path:
    if path.is_file():
        return path
    got = sorted(path.glob("*.db3"))
    if not got:
        raise SystemExit(f"{path} 里没有 .db3(本工具只读 sqlite3 录包;录包时不要加 -s mcap)")
    if len(got) > 1:
        raise SystemExit(f"{path} 里有 {len(got)} 个 .db3(分卷了?),一个一个查")
    return got[0]


def topic_stats(db: Path) -> tuple[dict[str, dict], float, float]:
    """每个话题:条数、首末接收时刻、最大断档。只读打开。"""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        topics = {i: n for i, n in con.execute("SELECT id, name FROM topics")}
        out: dict[str, dict] = {n: {"count": 0, "first": None, "last": None, "max_gap": 0.0}
                                for n in topics.values()}
        prev: dict[int, int] = {}
        for tid, ts in con.execute("SELECT topic_id, timestamp FROM messages ORDER BY timestamp"):
            s = out[topics[tid]]
            s["count"] += 1
            if s["first"] is None:
                s["first"] = ts
            s["last"] = ts
            p = prev.get(tid)
            if p is not None:
                s["max_gap"] = max(s["max_gap"], (ts - p) / 1e9)
            prev[tid] = ts
        t0 = min((s["first"] for s in out.values() if s["first"] is not None), default=0)
        t1 = max((s["last"] for s in out.values() if s["last"] is not None), default=0)
    finally:
        con.close()
    return out, t0 / 1e9, t1 / 1e9


def control_check(log: Path, t0: float, t1: float) -> tuple[bool, str]:
    """这段时间(录包接收时刻,同一台机器的钟)里控制权是否一直在 Orin。"""
    at_start, bad = None, []
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        t, master = e.get("t"), e.get("master")
        if not isinstance(t, (int, float)) or master is None:
            continue
        if t <= t0:
            at_start = master                  # 录包开始那一刻的 master = 开始前最后一条
        elif t <= t1 and master != ORIN:
            bad.append(f"{e.get('iso', t)} master={master}")
    if at_start is None:
        return False, "控制权记录没覆盖录包开始时刻(监视晚开了、没开,或钟不对)"
    if at_start != ORIN:
        return False, f"录包开始时控制权在 {at_start},不在 Orin"
    if bad:
        return False, "录包期间控制权不在 Orin:" + ";".join(bad[:5])
    return True, "录包期间控制权一直在 Orin"


def check(db: Path, profile: str, control_log: Path | None) -> dict:
    stats, t0, t1 = topic_stats(db)
    dur = max(t1 - t0, 1e-9)
    need = dict(REQUIRED)
    if profile != "nolio":
        need.update(LIO)
    rows, ok = [], True
    for name, (min_hz, max_gap) in need.items():
        s = stats.get(name)
        if s is None or s["count"] == 0:
            rows.append((name, 0, 0.0, None, "FAIL", "没录上"))
            ok = False
            continue
        hz = s["count"] / dur
        why = []
        if hz < min_hz:
            why.append(f"频率 {hz:.1f} < {min_hz:g}")
        if s["max_gap"] > max_gap:
            why.append(f"断档 {s['max_gap']:.2f} s > {max_gap:g}")
        rows.append((name, s["count"], hz, s["max_gap"], "FAIL" if why else "ok", ";".join(why)))
        ok = ok and not why
    notes = [f"{n} 0 条(12-03 原包里也是 0;查发布方 / QoS)" for n in WANTED
             if stats.get(n, {}).get("count", 0) == 0]
    ctl = None
    if control_log is not None:
        cok, cwhy = control_check(control_log, t0, t1)
        ctl = {"ok": cok, "why": cwhy}
        ok = ok and cok
    return {"db": str(db), "start_s": t0, "end_s": t1, "duration_s": round(dur, 1),
            "profile": profile, "topics": rows, "notes": notes, "control": ctl,
            "result": "PASS" if ok else "FAIL"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("bag", type=Path)
    ap.add_argument("--profile", choices=("full", "static", "nolio"), default="full",
                    help="static = L1 静止组(要求同 full);nolio = 定位器没开")
    ap.add_argument("--control-log", type=Path)
    ap.add_argument("--json", type=Path, help="结果另存 JSON(进证据登记)")
    a = ap.parse_args(argv)
    r = check(_db(a.bag), a.profile, a.control_log)
    print(f"录包 {r['db']}")
    print(f"时长 {r['duration_s']} s(接收时刻 {r['start_s']:.3f} – {r['end_s']:.3f})")
    print(f"{'话题':42s} {'条数':>9s} {'Hz':>7s} {'最大断档s':>9s}  判定")
    for name, n, hz, gap, verdict, why in r["topics"]:
        g = "-" if gap is None else f"{gap:.2f}"
        print(f"{name:42s} {n:9d} {hz:7.1f} {g:>9s}  {verdict} {why}")
    for n in r["notes"]:
        print("提醒:", n)
    if r["control"] is not None:
        print("控制权:", "ok" if r["control"]["ok"] else "FAIL", r["control"]["why"])
    print("RESULT", r["result"])
    if a.json:
        a.json.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if r["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
