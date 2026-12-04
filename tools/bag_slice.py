#!/usr/bin/env python3
"""按接收时刻从大录包里切一段出来(实验 A/B 回放用;12-03 原包 88 GB,整包回放 35 分钟一趟)。

**原包只读**(sqlite ``mode=ro``):新建一个 ``.db3``,拷 ``schema`` / ``metadata`` / ``topics``
表和时间窗里的消息,再用 ``ros2 bag reindex`` 生成 ``metadata.yaml``。可选:

- ``--topic``(可多个):只要这些话题(默认全部);
- ``--odom-tum``:把 ``/odom/mc_odom``(腿式里程,``nav_msgs/Odometry``)导成 TUM 文本给回放基线的
  ``odom_tum``。时刻默认用**消息头**(``--odom-stamp header``):回放出的 Super-LIO 位姿按雷达消息头
  计时,12-03 原包所有话题的消息头都是厂家板的钟(比接收时刻慢 19 880 142.9 s),用接收时刻就对不上;
- ``--sha256``:切完打印 ``loc_baseline`` 清单要的目录哈希(跟 ``tools/loc_baseline.py`` 同一算法)。

用法::

    source /opt/ros/humble/setup.bash
    python3 tools/bag_slice.py <原包目录> <输出目录> --from "2026-12-03 15:11:40" \\
        --to "2026-12-03 15:13:10" --odom-tum <输出目录>.mc_odom.tum --sha256
"""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
ODOM_TOPIC = "/odom/mc_odom"


def _stamp(s: str) -> int:
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp() * 1e9)


def _src(path: Path) -> Path:
    if path.is_file():
        return path
    got = sorted(path.glob("*.db3"))
    if len(got) != 1:
        raise SystemExit(f"{path}:要正好一个 .db3,找到 {len(got)} 个")
    return got[0]


def slice_db(src: Path, out_dir: Path, t0: int, t1: int, topics: list[str] | None) -> Path:
    """时间窗 [t0, t1](纳秒,接收时刻)的消息拷到 ``out_dir/<名>_0.db3``。"""
    if out_dir.exists():
        raise SystemExit(f"{out_dir} 已经有了(不覆盖)")
    out_dir.mkdir(parents=True)
    dst = out_dir / f"{out_dir.name}_0.db3"
    con = sqlite3.connect(dst)
    try:
        con.execute(f"ATTACH DATABASE 'file:{src}?mode=ro' AS s")
        for (sql,) in con.execute("SELECT sql FROM s.sqlite_master WHERE type='table'"):
            con.execute(sql)
        for t in ("schema", "metadata"):
            if con.execute(f"SELECT count(*) FROM s.sqlite_master WHERE name='{t}'").fetchone()[0]:
                con.execute(f"INSERT INTO main.{t} SELECT * FROM s.{t}")
        con.execute("INSERT INTO main.topics SELECT * FROM s.topics")
        q = "INSERT INTO main.messages SELECT * FROM s.messages WHERE timestamp BETWEEN ? AND ?"
        args: list = [t0, t1]
        if topics:
            q += " AND topic_id IN (SELECT id FROM s.topics WHERE name IN "
            q += f"({','.join('?' * len(topics))}))"
            args += topics
        con.execute(q, args)
        con.execute("CREATE INDEX timestamp_idx ON messages (timestamp ASC)")
        con.commit()
        con.execute("DETACH DATABASE s")
    finally:
        con.close()
    return dst


def export_tum(db: Path, out: Path, topic: str = ODOM_TOPIC, stamp: str = "header") -> int:
    from rclpy.serialization import deserialize_message
    from rosidl_runtime_py.utilities import get_message
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    n = 0
    try:
        row = con.execute("SELECT id, type FROM topics WHERE name=?", (topic,)).fetchone()
        if row is None:
            raise SystemExit(f"切片里没有 {topic}")
        cls = get_message(row[1])
        with open(out, "w", encoding="utf-8") as fh:
            what = "消息头时刻" if stamp == "header" else "接收时刻"
            fh.write(f"# {topic} {what}(秒) x y z qx qy qz qw;来源 {db.name}\n")
            for ts, data in con.execute(
                    "SELECT timestamp, data FROM messages WHERE topic_id=? ORDER BY timestamp",
                    (row[0],)):
                m = deserialize_message(data, cls)
                p, o = m.pose.pose.position, m.pose.pose.orientation
                t = (m.header.stamp.sec + m.header.stamp.nanosec * 1e-9) if stamp == "header" \
                    else ts / 1e9
                fh.write(f"{t:.6f} {p.x:.6f} {p.y:.6f} {p.z:.6f} "
                         f"{o.x:.9f} {o.y:.9f} {o.z:.9f} {o.w:.9f}\n")
                n += 1
    finally:
        con.close()
    return n


def tree_sha256(p: Path) -> str:
    """跟 ``tools/loc_baseline.py`` 的 ``_sha256`` 一样:目录按相对路径排序,路径名 + 内容。"""
    h = hashlib.sha256()
    files = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
    for f in files:
        if p.is_dir():
            h.update(str(f.relative_to(p)).encode())
        with f.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--from", dest="t0", required=True, help='"2026-12-03 15:11:40"(+08)')
    ap.add_argument("--to", dest="t1", required=True)
    ap.add_argument("--topic", action="append")
    ap.add_argument("--odom-tum", type=Path)
    ap.add_argument("--odom-stamp", choices=("header", "recv"), default="header")
    ap.add_argument("--sha256", action="store_true")
    a = ap.parse_args(argv)
    db = slice_db(_src(a.src), a.out, _stamp(a.t0), _stamp(a.t1), a.topic)
    r = subprocess.run(["ros2", "bag", "reindex", "-s", "sqlite3", str(a.out)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not (a.out / "metadata.yaml").is_file():
        print(r.stdout[-2000:], r.stderr[-2000:], file=sys.stderr)
        raise SystemExit("ros2 bag reindex 失败(先 source /opt/ros/humble/setup.bash)")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    n = con.execute("SELECT count(*) FROM messages").fetchone()[0]
    con.close()
    print(f"切片 {a.out}:{n} 条,{db.stat().st_size / 1e9:.2f} GB")
    if a.odom_tum:
        print(f"腿式里程 TUM {a.odom_tum}:{export_tum(db, a.odom_tum, stamp=a.odom_stamp)} 行")
    if a.sha256:
        print(f"bag_sha256 {tree_sha256(a.out)}")
        if a.odom_tum:
            print(f"odom_tum_sha256 {tree_sha256(a.odom_tum)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
