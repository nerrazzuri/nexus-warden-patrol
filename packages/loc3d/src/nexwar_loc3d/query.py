"""把一段采集(雷达帧 + 里程)变成一次查询:放平、去机身、拼局部图、生产墙层。

移植自研究线(``p0/common.py`` 的 ``level_scan`` / ``lidar_scans``、
``p0/prod2d.py`` 的 ``wall_points``)
和 D63 计算进程的做法;用的都是**生产**函数(``nexwar_localizer.obstacles.fit_ground`` /
``wall_cells`` / ``Mount``),不另写。

两种查询形式分开记(不混):

- ``S``:单帧(窗口最后一帧);
- ``L``:窗口 ``[t - local_s, t]`` 里的帧拼成局部图。**只在站定被证明时**才拼(不做运动补偿:研究线
  的 L 用 KISS 补偿,这里没有可信补偿就不拼,作废原因 ``moving`` / ``motion_unknown``)。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from nexwar_loc3d.mapmodel import HS, apply, voxel


@dataclass
class Frame:
    """一帧雷达:传感器报文头时间(纳秒,机器人钟)、收到时间(纳秒,可无)、序号(可无)、机体系点。"""
    stamp_ns: int
    pts: np.ndarray
    recv_ns: int | None = None
    seq: int | None = None
    #: 点云内容摘要(来源算;同内容新时间戳 = 疑似驱动冻结 / 旧扫描重打时间戳)
    content: str | None = None
    #: 原生采集身份(驱动给;没有 = None):``sensor_seq``、``hw_stamp_ns``、``driver_boot``;
    #: SRC-02 起还要 ``clock_verified``(雷达时钟核实过)才算物理采集
    native: dict[str, Any] | None = None
    #: SRC-02:旁听节点给的 ``observed`` 级采集身份引用(``sensor_evidence.InputRef`` 的字段);
    #: **不是**原生身份,永远不进 ``native``,不能让物理采集变 VALID
    observed: dict[str, Any] | None = None


@dataclass
class OdomSample:
    stamp_ns: int
    x: float
    y: float
    yaw: float


@dataclass
class Capture:
    """一个采集窗口(来源自己保证:帧按报文头时间升序、已去重)。

    ``integrity`` 是来源记下的完整性事实。"""
    source: str                      # "bag:<id>" / "live:<boot>"
    t_end_ns: int
    local_s: float
    frames: list[Frame]
    odom: list[OdomSample]
    integrity: dict[str, Any] = field(default_factory=dict)


def rot_a_to_b(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    v, c = np.cross(a, b), float(a @ b)
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3)
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K * (1.0 / (1.0 + c))


def level_scan(pb: np.ndarray, seed: int = 0) -> tuple[np.ndarray | None, np.ndarray | None]:
    """用生产局部地面拟合放平(查询时机器人自己有的信息)。→ (放平点云,地面在 z = -HS;4 × 4 L)。"""
    from nexwar_localizer.obstacles import LOCAL_GROUND_R_M, LOCAL_ITERS, LOCAL_MAX_PTS, fit_ground
    g = fit_ground(pb, iters=LOCAL_ITERS, seed=seed, max_pts=LOCAL_MAX_PTS,
                   r_max=LOCAL_GROUND_R_M)
    if g is None:
        return None, None
    n, h = np.asarray(g[0], float), float(g[1])
    R = rot_a_to_b(n if n[2] > 0 else -n, np.array([0.0, 0.0, 1.0]))
    L = np.eye(4)
    L[:3, :3] = R
    L[2, 3] = abs(h) - HS
    return pb @ R.T + L[:3, 3], L


def wall_points(Slev: np.ndarray, hs: float = HS) -> list[tuple[float, float]]:
    """放平点云 → 生产墙层的点(机体系,米),与 ``obsbridge.Wall.points`` 同一算法。"""
    from nexwar_localizer.obstacles import WALL_RES, WALL_SIZE, wall_cells
    b = wall_cells(Slev, hs)
    n, r = WALL_SIZE, WALL_RES
    idx = np.nonzero(b)[0]
    return [((i // n - n / 2 + 0.5) * r, (i % n - n / 2 + 0.5) * r) for i in idx]


def body_mask(p: np.ndarray) -> np.ndarray:
    from nexwar_localizer.obstacles import Config
    c = Config()
    hl, hw = c.body_len / 2 + c.margin, c.body_wid / 2 + c.margin
    return (np.abs(p[:, 0]) <= hl) & (np.abs(p[:, 1]) <= hw)


def motion_proof(od: list[OdomSample], t0: int, t1: int, *, max_move: float = 0.05,
                 max_rot_deg: float = 2.0, max_gap_s: float = 0.25
                 ) -> tuple[bool, str, dict[str, Any]]:
    """站定证明(D63 同款):窗口两头都有里程、中间没有大断档、位移 / 转角都在门限里。"""
    det: dict[str, Any] = {"n_odom": len(od)}
    if len(od) < 2:
        return False, "motion_unknown", det
    ts = [o.stamp_ns for o in od]
    gaps = [(b - a) / 1e9 for a, b in zip([t0, *ts], [*ts, t1], strict=True)]
    det["max_gap_s"] = round(max(gaps), 3)
    x0, y0, w0 = od[0].x, od[0].y, od[0].yaw
    mv = max(math.hypot(o.x - x0, o.y - y0) for o in od)
    rot = max(abs(math.degrees(math.remainder(o.yaw - w0, 2 * math.pi))) for o in od)
    det.update(max_move_m=round(mv, 4), max_rot_deg=round(rot, 3))
    if max(gaps) > max_gap_s:
        return False, "motion_unknown", det
    if mv > max_move or rot > max_rot_deg:
        return False, "moving", det
    return True, "", det


@dataclass
class Query:
    form: str                        # "S" / "L"
    Q: np.ndarray                    # 放平后的点(地面 z = -HS)
    wall: list[tuple[float, float]]
    level_L: np.ndarray
    n_frames: int
    detail: dict[str, Any] = field(default_factory=dict)


def build_query(cap: Capture, form: str, *, max_range_m: float = 60.0) -> tuple[Query | None, str]:
    """→ (查询, 作废原因)。放平用最后一帧(与 D63 一样),L 形式把窗口内各帧 0.2 m 体素后拼起来。"""
    if not cap.frames:
        return None, "no_scan"
    last = cap.frames[-1]
    pb = last.pts[~body_mask(last.pts)] if len(last.pts) else last.pts
    if len(pb) < 50:
        return None, "no_scan"
    Slev, Lm = level_scan(pb, seed=0)
    if Slev is None or Lm is None:
        return None, "no_ground"
    if form == "S":
        Q = apply(Lm, pb)
        n = 1
    elif form == "L":
        parts = []
        for f in cap.frames:
            p = f.pts[~body_mask(f.pts)] if len(f.pts) else f.pts
            p = p[np.linalg.norm(p, axis=1) <= max_range_m]
            if len(p):
                parts.append(voxel(p, 0.2))
        if not parts:
            return None, "no_scan"
        Q = apply(Lm, voxel(np.vstack(parts), 0.2))
        n = len(cap.frames)
    else:
        return None, "bad_request"
    Q = np.asarray(Q, dtype=float)
    return Query(form=form, Q=Q, wall=wall_points(Q), level_L=Lm, n_frames=n,
                 detail={"n_pts": int(len(Q))}), ""
