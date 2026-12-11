#!/usr/bin/env python3
"""SRC-02 离线录包引用链:真包里的前 / 后雷达 → 旁听节点核心(observed 身份)→ 身份与点云**打乱到达**
后有界配对 → 几种消费者引用(U3 窗口、3D→2D 派生、D72 形状)→ 核对引用链。

    sensor_evidence_bag.py --bag DIR [--seconds 60] [--front /front_lidar] [--rear /rear_lidar]
                           --out report.json [--captures captures.jsonl]

核的是:每个消费者引用的每一帧都能在采集身份里**唯一**找到;前后雷达不串号;派生数据带着原始引用;
等级全部是 observed(旁听节点到不了 driver / physical)。没在机器人上跑,不涉及 ROS 运行时。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for p in ("packages/contract/src", "packages/localizer/src"):
    sys.path.insert(0, str(ROOT / p))

from nexwar_contract.sensor_evidence import (  # noqa: E402
    ConsumeRef,
    Derived,
    Pairer,
    unknown_ref,
)
from nexwar_localizer.capture_tap import TapCore, TapSensor  # noqa: E402


def read_bag(bag: Path, topics: dict[str, str], seconds: float) -> Iterator[tuple[str, int, int,
                                                                                  str]]:
    """(sensor_id, 报文头 ns, 点数, 原始字节摘要),按录包顺序;只读前 ``seconds`` 秒。"""
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    inv = {t: s for s, t in topics.items()}
    with AnyReader([bag], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cs = [c for c in rd.connections if c.topic in inv]
        t_end = rd.start_time + int(seconds * 1e9)
        for c, _t, raw in rd.messages(connections=cs, stop=t_end):
            m = rd.deserialize(raw, c.msgtype)
            h = m.header.stamp
            dig = hashlib.sha1(bytes(raw[:4096]) + bytes(raw[-4096:])).hexdigest()[:16]
            yield inv[c.topic], h.sec * 10**9 + h.nanosec, int(m.width) * int(m.height), dig


def chain(stream: Iterable[tuple[str, int, int, str]], sensors: list[TapSensor], *,
          seed: int = 7, window: int = 10, max_wait_ms: float = 200.0) -> dict[str, Any]:
    tap = TapCore(sensors, epoch="bagtap")
    clock = {"t": 0}
    pairer = Pairer(mono_ns=lambda: clock["t"], max_wait_ns=int(max_wait_ms * 1e6))
    rng = random.Random(seed)
    caps: dict[tuple[str, str, str, int], Any] = {}
    by_hdr: dict[tuple[str, int], tuple[str, str, str, int]] = {}
    arrivals: list[tuple[int, str, Any]] = []         # (到达时刻, 种类, 内容)
    n_in = {s.sensor_id: 0 for s in sensors}
    for i, (sid, hdr, n, dig) in enumerate(stream):
        n_in[sid] += 1
        e = tap.on_cloud(sid, hdr, digest=dig, n_pts=n)
        t = i * 10_000_000
        arrivals.append((t + rng.randint(0, 30_000_000), "cloud", (sid, hdr)))
        if e is not None:
            caps[e.key] = e
            by_hdr[(sid, hdr)] = e.key
            # 身份走另一条话题:到达有先有后(±30 ms),偶尔丢(1%)
            if rng.random() >= 0.01:
                arrivals.append((t + rng.randint(0, 30_000_000), "ident", e))
    arrivals.sort(key=lambda a: a[0])
    paired: dict[str, list[Any]] = {s.sensor_id: [] for s in sensors}
    for t, kind, obj in arrivals:
        clock["t"] = t
        for p in pairer.expire():
            paired[p.sensor_id].append(p)
        got = pairer.add_ident(obj) if kind == "ident" else pairer.add_cloud(*obj)
        if got is not None:
            paired[got.sensor_id].append(got)
    clock["t"] += 10 * int(max_wait_ms * 1e6)
    for p in pairer.expire():
        paired[p.sensor_id].append(p)
    for v in paired.values():
        v.sort(key=lambda p: p.hdr_stamp_ns)
    # 消费者:U3 窗口(前雷达每 window 帧一次)、3D→2D 派生(前 + 时间最近的后雷达)
    cons: list[ConsumeRef] = []
    fr = paired.get("front", [])
    for k in range(window, len(fr) + 1, window):
        refs = tuple(p.ref for p in fr[k - window:k])
        cons.append(ConsumeRef("u3_window", "bag", refs, k, "bag", out_ref=f"w{k}"))
    rr = paired.get("rear", [])
    if rr:
        j = 0
        for p in fr[::window]:
            while j + 1 < len(rr) and abs(rr[j + 1].hdr_stamp_ns - p.hdr_stamp_ns) <= abs(
                    rr[j].hdr_stamp_ns - p.hdr_stamp_ns):
                j += 1
            d = Derived("3d_to_2d_merge", (p.ref, rr[j].ref))
            cons.append(ConsumeRef("scan2d_projection", "bag", (d,), p.hdr_stamp_ns, "bag"))
    # 核引用链
    resolved = unresolved = cross = unknown = 0
    levels: dict[str, int] = {}
    for c in cons:
        for r in c.leaves():
            levels[r.level] = levels.get(r.level, 0) + 1
            if r.level == "unknown":
                unknown += 1
                if (r.sensor_id, r.hdr_stamp_ns) not in by_hdr:
                    unresolved += 1
                continue
            k = (r.sensor_id, r.producer, r.producer_epoch, r.seq)
            e = caps.get(k)
            if e is None or e.hdr_stamp_ns != r.hdr_stamp_ns:
                unresolved += 1
            elif e.sensor_id != r.sensor_id:
                cross += 1
            else:
                resolved += 1
    d72 = [r.to_d72() for c in cons[:1] for r in c.leaves()]
    return {
        "frames_in": n_in, "captures": len(caps),
        "per_sensor_seq": {s: tap._seq[s] for s in n_in}, "tap_counts": dict(tap.counts),
        "tap_seq_check": dict(tap.check.counts), "pairer": dict(pairer.counts),
        "paired_with_ident": {s: sum(p.ident is not None for p in v) for s, v in paired.items()},
        "paired_unknown": {s: sum(p.ident is None for p in v) for s, v in paired.items()},
        "consumers": {k: sum(c.consumer_id == k for c in cons)
                      for k in ("u3_window", "scan2d_projection")},
        "leaf_refs": {"resolved": resolved, "unresolved": unresolved, "cross_sensor": cross,
                      "unknown_level": unknown, "by_level": levels},
        "levels_seen": sorted({e.level for e in caps.values()}),
        "d72_shape_example": d72[:2],
        "unknown_ref_example": unknown_ref("front", 1).to_d72(),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bag", type=Path, required=True)
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--front", default="/front_lidar")
    ap.add_argument("--rear", default="/rear_lidar")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    sensors = [TapSensor("front", a.front, "install:front"),
               TapSensor("rear", a.rear, "install:rear")]
    topics = {s.sensor_id: s.topic for s in sensors}
    rep = chain(read_bag(a.bag, topics, a.seconds), sensors)
    rep.update(bag=a.bag.name, seconds=a.seconds)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
