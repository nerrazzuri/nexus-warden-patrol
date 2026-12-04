#!/usr/bin/env python3
"""定位现场取证分析(Phase 6 L0;用户 12-04:「477、1385、55 万不一定在录包里,
也可能来自定位器内部计算或日志,分析脚本要同时支持日志和录包输入」)。

**只读。** 三类输入,任意组合:

- ``--bag``:rosbag2 sqlite3(``.db3``)。按接收时刻(录包那台机器的钟)截时间窗,解里程类话题
  (``nav_msgs/Odometry``、``geometry_msgs/PoseStamped``;要 ROS 2 Python 环境),算每个话题的
  位置、单步跳变、离窗口起点最远、速度,找**重新输出**(断档后又来)和**发散**(速度超限)。
- ``--log``:文本日志(journal 导出、站点 robot-logs 的 ``.gz``、厂家板 ``*.stdout``),可以多个。
  每行按行首时刻换算到同一个钟(``--log-offset 文件名片段=秒``),截时间窗。
- 两者都给时合成一条时间线。

**找 477 / 1385 / 55 万**(``--magnitudes``,默认这三个):日志里任何数字、录包里每个话题的
「位置模长 / 单步跳变 / 离起点最远」,落在 ±``--tol``(默认 10%)以内的都列出来,带时刻、来源、
变量。找到 ≠ 就是那个数:报告里只列候选,由人对照代码和坐标系认定(用户:不得直接等同)。

用法::

    source /opt/ros/humble/setup.bash
    python3 tools/loc_forensics.py --bag <原包目录> --log orin.log --log site-logs/*.gz \\
        --log rk3588/robot_remote.stdout --log-offset robot_remote=19880141 \\
        --from "2026-12-03 15:12:00" --to "2026-12-03 15:16:00" --out runs/forensics/1203
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

#: 现场钟(马来西亚 +08)。日志行首没有时区的按这个读。
TZ = timezone(timedelta(hours=8))
ODOM_TYPES = ("nav_msgs/msg/Odometry", "geometry_msgs/msg/PoseStamped")
#: 单步速度超过这个(m/s)算发散候选:腿式机器人最快约 1 m/s(低档实测 0.98)。
DIVERGE_MPS = 3.0
#: 话题断档超过这个(s)之后又来,算一次「重新输出」。
RESTART_GAP_S = 1.0
RE_TS = [
    # journal short-iso-precise / 站点 robot-logs:2026-12-03T15:01:37.767835+0800
    (re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+)([+-]\d{4})"), "iso"),
    # 厂家板:[2026-04-17 12:58:04.970]
    (re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\]"), "local"),
    # Python logging:2026-12-03 15:03:40,084
    (re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3})"), "comma"),
    # journal short-unix:1796281511.759563
    (re.compile(r"^(\d{10}\.\d+)\s"), "unix"),
]
RE_NUM = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\w.])")
#: 定位相关的日志行(时间线只收这些 + 命中数值的行)。
LOC_WORDS = re.compile(
    r"重定位|定位|Global ICP|FitnessScore|INIT start|KF init|Map init|relocal|reloc|jump|跳|发散|"
    r"锁存|FATAL|会话|loc_|is now master|set client|cannot be preempted|控制权|Move cmd|"
    r"map_activ|换图|切图", re.I)


def parse_time(line: str) -> float | None:
    """行首时刻 → Unix 秒(没时区的按 :data:`TZ`);认不出回 None。"""
    for rx, kind in RE_TS:
        m = rx.search(line[:80])
        if not m:
            continue
        if kind == "iso":
            return datetime.strptime(m[1] + m[2], "%Y-%m-%dT%H:%M:%S.%f%z").timestamp()
        if kind == "local":
            return datetime.strptime(m[1][:26], "%Y-%m-%d %H:%M:%S.%f").replace(
                tzinfo=TZ).timestamp()
        if kind == "comma":
            return datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=TZ).timestamp() + int(m[2]) / 1000
        return float(m[1])
    return None


#: 速度按离当前至少这么久(秒)以前的那一点算:接收时刻常有几毫秒的挤兑,直接除会放大成上百 m/s。
SPEED_BASE_S = 0.2
#: 同一来源、同一变量、同一目标的命中,间隔不超过这么久(秒)算同一段,只记第一条和条数。
HIT_MERGE_S = 2.0


def parse_mags(spec: str, tol: float) -> list[tuple[float, float]]:
    """``"477,1385,550000:0.1"`` → [(目标, 容差比例)]。没写容差的用 ``tol``。"""
    out = []
    for item in spec.split(","):
        if not item.strip():
            continue
        v, _, t = item.partition(":")
        out.append((float(v), float(t) if t else tol))
    return out


def near(v: float, targets: list[tuple[float, float]], tol: float | None = None) -> float | None:
    """``v`` 离哪个目标在各自容差以内(比例);都不在回 None。``tol`` 给了就统一用它(测试用)。"""
    for t, tt in targets:
        if t and abs(abs(v) - t) <= (tol if tol is not None else tt) * t:
            return t
    return None


@dataclass
class Hit:
    t: float
    source: str
    what: str
    value: float
    target: float
    context: str = ""
    count: int = 1
    last_t: float = 0.0


@dataclass
class Report:
    hits: list[Hit] = field(default_factory=list)
    _open: dict[tuple[str, str, float], Hit] = field(default_factory=dict)

    def hit(self, h: Hit) -> None:
        """连着的同类命中并成一段(发散一路经过 477、1385 会连命中几百帧)。"""
        k = (h.source, h.what, h.target)
        cur = self._open.get(k)
        if cur is not None and h.t - cur.last_t <= HIT_MERGE_S:
            cur.count += 1
            cur.last_t = h.t
            return
        h.last_t = h.t
        self._open[k] = h
        self.hits.append(h)

    timeline: list[tuple[float, str, str]] = field(default_factory=list)
    topics: dict[str, dict[str, Any]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)


def scan_log(path: Path, offset: float, t0: float, t1: float, mags: list[tuple[float, float]],
             rep: Report) -> None:
    opener = gzip.open if path.suffix == ".gz" else open
    last_t: float | None = None
    n = 0
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            t = parse_time(line)
            if t is None:
                t = last_t                      # 续行(矩阵、栈)跟上一行同一时刻
            else:
                t += offset
                last_t = t
            if t is None or not t0 <= t <= t1:
                continue
            n += 1
            hit = False
            body = line
            for rx, _ in RE_TS:                 # 去掉行首时刻本身(它的数字不算命中)
                body = rx.sub(" ", body, count=1)
            for m in RE_NUM.finditer(body):
                try:
                    v = float(m[0])
                except ValueError:
                    continue
                tgt = near(v, mags)
                if tgt is not None:
                    rep.hit(Hit(t, path.name, "日志数字", v, tgt, line[:300]))
                    hit = True
            if hit or LOC_WORDS.search(line):
                rep.timeline.append((t, path.name, line[:300]))
    if n == 0:
        rep.missing.append(f"{path.name}:时间窗内没有行(钟差给对了吗?)")


def _xyz(msg: Any) -> tuple[float, float, float]:
    p = msg.pose.pose.position if hasattr(msg.pose, "pose") else msg.pose.position
    return float(p.x), float(p.y), float(p.z)


def scan_bag(path: Path, t0: float, t1: float, mags: list[tuple[float, float]], rep: Report,
             topics: list[str] | None) -> None:
    db = path if path.is_file() else next(iter(sorted(path.glob("*.db3"))), None)
    if db is None:
        rep.missing.append(f"{path}:没有 .db3")
        return
    try:
        from rclpy.serialization import deserialize_message
        from rosidl_runtime_py.utilities import get_message
    except ImportError:
        rep.missing.append("录包:没有 ROS 2 Python 环境(先 source /opt/ros/humble/setup.bash)")
        return
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        tmap = {i: (n, ty) for i, n, ty in con.execute("SELECT id, name, type FROM topics")}
        want = {i: (n, ty) for i, (n, ty) in tmap.items()
                if ty in ODOM_TYPES and (not topics or n in topics)}
        types = {ty: get_message(ty) for _, ty in want.values()}
        state: dict[int, dict[str, Any]] = {}
        q = ("SELECT topic_id, timestamp, data FROM messages WHERE timestamp BETWEEN ? AND ? "
             f"AND topic_id IN ({','.join(str(i) for i in want) or '-1'}) ORDER BY timestamp")
        for tid, ts, data in con.execute(q, (int(t0 * 1e9), int(t1 * 1e9))):
            name, ty = want[tid]
            t = ts / 1e9
            x, y, z = _xyz(deserialize_message(data, types[ty]))
            s = state.setdefault(tid, {"n": 0, "first": (t, x, y, z), "last": None,
                                        "base": (t, x, y, z),
                                        "max_from_first": 0.0, "max_step": 0.0,
                                        "max_speed": 0.0, "restarts": [], "diverge": []})
            s["n"] += 1
            fx, fy, fz = s["first"][1:]
            dist0 = math.dist((x, y, z), (fx, fy, fz))
            s["max_from_first"] = max(s["max_from_first"], dist0)
            norm = math.hypot(x, y, z)
            for what, v in (("位置模长", norm), ("离窗口起点", dist0)):
                tgt = near(v, mags)
                if tgt is not None:
                    rep.hit(Hit(t, name, what, v, tgt))
            if s["last"] is not None:
                lt, lx, ly, lz = s["last"]
                dt = t - lt
                step = math.dist((x, y, z), (lx, ly, lz))
                s["max_step"] = max(s["max_step"], step)
                tgt = near(step, mags)
                if tgt is not None:
                    rep.hit(Hit(t, name, "单步跳变", step, tgt))
                bt, bx, by, bz = s["base"] if s["base"] is not None else s["last"]
                if dt > RESTART_GAP_S:
                    s["restarts"].append((t, dt, (x, y, z)))
                    s["base"] = (t, x, y, z)
                    rep.timeline.append((t, name, f"断档 {dt:.1f} s 后重新输出,位置 "
                                                  f"({x:.2f}, {y:.2f}, {z:.2f})"))
                elif t - bt >= SPEED_BASE_S:
                    sp = math.dist((x, y, z), (bx, by, bz)) / (t - bt)
                    s["base"] = (t, x, y, z)
                    s["max_speed"] = max(s["max_speed"], sp)
                    if sp > DIVERGE_MPS and (not s["diverge"] or t - s["diverge"][-1][0] > 5):
                        s["diverge"].append((t, sp, (x, y, z)))
                        rep.timeline.append((t, name, f"速度 {sp:.1f} m/s(> {DIVERGE_MPS:g}),"
                                                      f"位置 ({x:.2f}, {y:.2f}, {z:.2f})"))
            s["last"] = (t, x, y, z)
        for tid, s in state.items():
            name = want[tid][0]
            rep.topics[name] = {"messages": s["n"], "max_from_window_start_m": round(
                s["max_from_first"], 3), "max_step_m": round(s["max_step"], 3),
                "max_speed_mps": round(s["max_speed"], 2), "restarts": len(s["restarts"]),
                "diverge_marks": len(s["diverge"])}
        for i, (n, _) in want.items():
            if i not in state:
                rep.missing.append(f"录包 {n}:时间窗内 0 条")
    finally:
        con.close()


def _stamp(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, TZ).strftime("%H:%M:%S.%f")[:-3]


def write(rep: Report, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    rep.timeline.sort()
    with open(out / "timeline.tsv", "w", encoding="utf-8") as fh:
        for t, src, text in rep.timeline:
            fh.write(f"{_iso(t)}\t{src}\t{text}\n")
    with open(out / "magnitudes.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["时刻", "到", "连续条数", "来源", "变量", "首条数值", "接近", "原文"])
        for h in sorted(rep.hits, key=lambda h: h.t):
            w.writerow([_iso(h.t), _iso(h.last_t), h.count, h.source, h.what, f"{h.value:.3f}",
                        f"{h.target:g}", h.context])
    (out / "summary.json").write_text(json.dumps({
        "topics": rep.topics, "missing": rep.missing,
        "hits_by_target": {str(k): sum(1 for h in rep.hits if h.target == k)
                           for k in sorted({h.target for h in rep.hits})},
        "note": "命中只是候选:要对照打印它的代码、变量、单位、坐标系认定,不直接等同"},
        ensure_ascii=False, indent=1), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--bag", type=Path)
    ap.add_argument("--log", type=Path, action="append", default=[])
    ap.add_argument("--log-offset", action="append", default=[],
                    help="文件名片段=秒:这类日志的时刻加多少秒换到统一的钟(厂家板 19880141)")
    ap.add_argument("--from", dest="t0", required=True, help='"2026-12-03 15:12:00"(+08)')
    ap.add_argument("--to", dest="t1", required=True)
    ap.add_argument("--magnitudes", default="477,1385,550000:0.1",
                    help="目标数值,逗号分;「值:容差比例」单独给容差(「约 55 万」给 10%%)")
    ap.add_argument("--tol", type=float, default=0.02, help="没单独给容差的目标用这个(比例)")
    ap.add_argument("--topic", action="append", help="只看这些录包话题(默认全部里程类)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    t0, t1 = _stamp(a.t0), _stamp(a.t1)
    mags = parse_mags(a.magnitudes, a.tol)
    offs = dict(kv.split("=", 1) for kv in a.log_offset)
    rep = Report()
    for p in a.log:
        off = next((float(v) for k, v in offs.items() if k in p.name), 0.0)
        scan_log(p, off, t0, t1, mags, rep)
    if a.bag is not None:
        scan_bag(a.bag, t0, t1, mags, rep, a.topic)
    write(rep, a.out)
    print(f"时间线 {len(rep.timeline)} 行,数值候选 {len(rep.hits)} 个 → {a.out}")
    for name, s in sorted(rep.topics.items()):
        print(f"  {name}: {s}")
    for m in rep.missing:
        print("  缺:", m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
