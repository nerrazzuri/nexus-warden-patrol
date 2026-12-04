#!/usr/bin/env python3
"""离线回放一遍的「稳不稳」指标(用户 12-05 后端对照:统一上层指标,两种后端同一把尺)。

**没有独立真值时用**:只看输出节奏、收敛到哪、之后漂了多少;不算误差。机器人静止的切片(腿式里程
位移 ≈ 0)上,收敛后的漂移本身就是不稳的量。

    python3 tools/loc_run_stability.py --prior <地图目录> [--superlio-config <yaml>] RUN_DIR...

RUN_DIR 是 ``nexwar_loc replay --out`` 的目录:有 ``lio_bag/`` 的按 Super-LIO 读(``/lio/odom``,
IMU 位姿 → 雷达位姿 → 地图平面),否则按 MOLA 读(``replay.read_run``)。输出一行一遍的 TSV。
"""
from __future__ import annotations

import argparse
import math
import statistics as st
import sys
from collections.abc import Sequence
from pathlib import Path

#: 收敛后离中位数超过这么多(米)算「发散」。机器人静止时任何超过它的挪动都不是真的。
DIVERGE_M = 5.0
#: 输出相邻两帧(接收时刻)隔这么久(秒)算一次停顿。
GAP_S = 0.3


def stability(t: Sequence[float], xy: Sequence[tuple[float, float, float]],
              recv: Sequence[float] | None = None) -> dict:
    """``t`` 位姿时刻(秒),``xy`` 地图平面 (x, y, yaw);``recv`` 接收时刻(没有就用 ``t``)。

    ``start_*`` = 起步 1–6 秒的中位位置(收敛到哪);``x, y`` = 后半段中位(最后在哪);
    ``drift_max_m`` = 后半段离后半段中位最远;``diverged`` = 起步之后任何一帧离起步位置超过
    :data:`DIVERGE_M`,``diverged_at_s`` 是第一次超过的时刻。"""
    n = len(xy)
    if n < 4:
        return {"frames": n}
    rv = list(recv if recv is not None else t)
    gaps = [b - a for a, b in zip(rv, rv[1:], strict=False)]

    def med(ps):
        return (st.median(p[0] for p in ps), st.median(p[1] for p in ps),
                math.degrees(math.atan2(st.median(math.sin(p[2]) for p in ps),
                                        st.median(math.cos(p[2]) for p in ps))))
    early = [p for ti, p in zip(t, xy, strict=True) if 1.0 <= ti - t[0] <= 6.0]
    early = early or list(xy[:max(1, n // 10)])
    sx, sy, _ = med(early)
    half = xy[n // 2:]
    mx, my, yaw = med(half)
    drift = max(math.hypot(p[0] - mx, p[1] - my) for p in half)
    first = None
    for ti, p in zip(t, xy, strict=True):
        if ti - t[0] > 6.0 and math.hypot(p[0] - sx, p[1] - sy) > DIVERGE_M:
            first = ti - t[0]
            break
    return {"frames": n, "span_s": round(t[-1] - t[0], 1),
            "gaps": sum(g > GAP_S for g in gaps), "gap_max_s": round(max(gaps), 2),
            "start_x": round(sx, 2), "start_y": round(sy, 2),
            "x": round(mx, 2), "y": round(my, 2), "yaw_deg": round(yaw, 1),
            "drift_max_m": round(drift, 2), "diverged": first is not None,
            "diverged_at_s": None if first is None else round(first, 1)}


def _read_superlio(run: Path, fc, ext) -> tuple[list[float], list, list[float]]:
    import rosbag2_py
    from nexwar_localizer import slioloc as L
    t, xy, recv = [], [], []
    rd = rosbag2_py.SequentialReader()
    bag = run / "lio_bag"
    storage = "mcap" if any(bag.glob("*.mcap")) else "sqlite3"
    rd.open(rosbag2_py.StorageOptions(uri=str(bag), storage_id=storage),
            rosbag2_py.ConverterOptions("", ""))
    rd.set_filter(rosbag2_py.StorageFilter(topics=["/lio/odom"]))
    from nav_msgs.msg import Odometry
    from rclpy.serialization import deserialize_message
    while rd.has_next():
        _topic, data, rv = rd.read_next()
        m = deserialize_message(data, Odometry)
        ps, o = m.pose.pose.position, m.pose.pose.orientation
        stamp = m.header.stamp.sec + m.header.stamp.nanosec * 1e-9
        if stamp <= 0:
            continue
        p_l, q_l = L.lidar_pose((ps.x, ps.y, ps.z), (o.x, o.y, o.z, o.w), ext)
        t.append(stamp)
        xy.append(fc.to_map2d(p_l, q_l))
        recv.append(rv * 1e-9)
    return t, xy, recv


def _read_mola(run: Path, fc) -> tuple[list[float], list, None]:
    from nexwar_localizer import replay
    fr = replay.read_run(run)
    return [f.stamp for f in fr], [fc.to_map2d(f.p, f.q) for f in fr], None


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--prior", type=Path, required=True)
    ap.add_argument("--superlio-config", type=Path, default=None)
    ap.add_argument("runs", type=Path, nargs="+")
    a = ap.parse_args(argv)
    from nexwar_localizer.backend import FRAMES_FILE
    from nexwar_localizer.frames import Frames
    fc = Frames.load(a.prior / FRAMES_FILE)
    ext = None
    keys = ["frames", "span_s", "gaps", "gap_max_s", "start_x", "start_y", "x", "y", "yaw_deg",
            "drift_max_m", "diverged", "diverged_at_s"]
    print("\t".join(["run", "engine", *keys]))
    for run in a.runs:
        if (run / "lio_bag").is_dir():
            if ext is None:
                from nexwar_localizer import superlio as S
                ext = S.extrinsic(a.superlio_config or S.config_path())
            eng, (t, xy, rv) = "superlio", _read_superlio(run, fc, ext)
        else:
            eng, (t, xy, rv) = "mola", _read_mola(run, fc)
        s = stability(t, xy, rv)
        print("\t".join([run.name, eng, *(str(s.get(k, "")) for k in keys)]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
