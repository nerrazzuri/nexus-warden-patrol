"""D68 在线高程几何隔离原型(分支 ``d68-online-geom``,默认不接线;**不进**生产守卫 / 规划)。

在 D59 接口(:mod:`nexwar_agent.geom3d`:``OBSERVED`` / ``UPPER_BOUND`` / ``UNOBSERVED``、派生的高度 /
坡度 / 粗糙度 / 落差、会话 / 地图作废、有效期)上,做一个**因果的**在线累积:

- 输入是一帧一帧的点云(雷达系)加**这一帧对应的**位姿(定位器 / 里程,雷达在参考系里的位姿);只用
  已经到了的数据,**不看未来帧**(:meth:`OnlineElevation.add` 按到达顺序调,帧时刻倒退的直接丢);
- 以机器人为中心的滚动网格(默认 8 m × 8 m、0.1 m),每格留最近 ``window_s`` 秒内的最高 / 最低 /
  点数 / 最后更新时刻;``min_pts`` 个点以上才算 ``OBSERVED``(高度 = 该格最高点,高于雷达
  ``ceiling_m`` 以上的点不算地面以上的东西 —— 头顶的门框、树枝不当地面);
- ``UPPER_BOUND``:**本原型不产**(要射线穿透的自由空间推断,R67 研究线提供后再加);如实留空;
- 作废:定位会话 / 地图换了、位姿一帧跳了超过 ``jump_m`` / ``jump_deg``、参考系不是声明的那个 →
  **整张网格清空**,这一帧不出;过期由 :class:`~nexwar_agent.geom3d.GeomStore` 管。

能力判断层(:func:`judge`)另设:``TRAVERSABLE`` / ``NON_TRAVERSABLE`` / ``UNKNOWN``。**没有机器人能力
档案时一律 UNKNOWN**(``profile=None``);给了档案也只是原型(``provisional``),**不给生产通行结论**。
不用 ANYmal CNN。不清障:没观测 / 不确定永远不是 TRAVERSABLE,本模块也没有「把格子判成空」的出口。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from nexwar_agent.geom3d import OBSERVED, UNOBSERVED, GeomFrame

VERSION = "d68-proto-1"
TRAVERSABLE, NON_TRAVERSABLE, UNKNOWN = "TRAVERSABLE", "NON_TRAVERSABLE", "UNKNOWN"


@dataclass(frozen=True)
class Profile:
    """机器人能力档案(物理能力:能跨多高的台阶、多陡的坡)。**现在没有 D1 Max 的正式档案**;
    测试 / 调试用的必须标 ``provisional``。"""
    name: str
    step_m: float
    slope_deg: float
    rough_m: float
    provisional: bool = True


def _yaw_rot(q: tuple[float, float, float, float]) -> np.ndarray:
    x, y, z, w = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


class OnlineElevation:
    def __init__(self, *, frame_id: str = "odom", size_m: float = 8.0, res_m: float = 0.1,
                 window_s: float = 3.0, min_pts: int = 3, ceiling_m: float = 0.5,
                 max_range_m: float = 6.0, jump_m: float = 0.5, jump_deg: float = 15.0,
                 ttl_s: float = 1.0) -> None:
        self.frame_id = frame_id
        self.n = int(round(size_m / res_m))
        self.res = res_m
        self.window_s, self.min_pts, self.ceiling_m = window_s, min_pts, ceiling_m
        self.max_range = max_range_m
        self.jump_m, self.jump_rad = jump_m, math.radians(jump_deg)
        self.ttl_s = ttl_s
        self.stats = {"frames": 0, "out": 0, "dropped_old": 0, "invalidated_jump": 0,
                      "invalidated_session": 0, "rejected_frame": 0, "cpu_ms_max": 0.0}
        self._reset()
        self._session: tuple[Any, Any] | None = None
        self._last_pose: tuple[np.ndarray, np.ndarray] | None = None
        self._last_t: float | None = None

    def _reset(self) -> None:
        # 全局(参考系)网格坐标下的稀疏累积:格号 → (最高, 最低, 点数, 最后时刻)
        self._cells: dict[tuple[int, int], list[float]] = {}

    def add(self, *, t: float, frame_id: str, pos: tuple[float, float, float],
            quat: tuple[float, float, float, float], pts: np.ndarray,
            loc_session: Any, map_ref: Any) -> GeomFrame | None:
        """一帧:``pts`` 雷达系 (N, 3);``pos`` / ``quat`` 雷达在参考系里的位姿(采这一帧时)。"""
        c0 = time.process_time()
        self.stats["frames"] += 1
        if frame_id != self.frame_id:
            self.stats["rejected_frame"] += 1
            return None
        if self._last_t is not None and t <= self._last_t:
            self.stats["dropped_old"] += 1                 # 不看未来、也不回头补旧帧
            return None
        if self._session is not None and (loc_session, map_ref) != self._session:
            self.stats["invalidated_session"] += 1
            self._reset()
            self._last_pose = None
        self._session = (loc_session, map_ref)
        R = _yaw_rot(quat)
        p = np.asarray(pos, float)
        if self._last_pose is not None:
            lp, lR = self._last_pose
            # 两帧之间的整体转角(雷达可能斜装:不能只看由雷达 x 轴算的航向,那个会乱跳)
            ang = math.acos(max(-1.0, min(1.0, (float(np.trace(lR.T @ R)) - 1.0) / 2.0)))
            if np.linalg.norm(p[:2] - lp[:2]) > self.jump_m or ang > self.jump_rad:
                self.stats["invalidated_jump"] += 1        # 定位跳变:旧累积全作废,这一帧不出
                self._reset()
                self._last_pose, self._last_t = (p, R), t
                return None
        self._last_pose, self._last_t = (p, R), t
        q = np.asarray(pts, float)
        if q.size:
            q = q[np.isfinite(q).all(axis=1)]
            r = np.linalg.norm(q[:, :2], axis=1)
            q = q[(r > 0.3) & (r <= self.max_range)]
            w = q @ R.T + p
            w = w[w[:, 2] <= p[2] + self.ceiling_m]        # 头顶以上的不算
            ij = np.floor(w[:, :2] / self.res).astype(np.int64)
            order = np.lexsort((w[:, 2], ij[:, 1], ij[:, 0]))
            ij, z = ij[order], w[order, 2]
            if len(z):
                brk = np.r_[True, (ij[1:] != ij[:-1]).any(axis=1)]
                starts = np.flatnonzero(brk)
                ends = np.r_[starts[1:], len(z)]
                for s, e in zip(starts, ends, strict=True):
                    k = (int(ij[s, 0]), int(ij[s, 1]))
                    zmin, zmax, cnt = float(z[s]), float(z[e - 1]), e - s
                    c = self._cells.get(k)
                    if c is None or t - c[3] > self.window_s:
                        self._cells[k] = [zmax, zmin, cnt, t]
                    else:
                        c[0], c[1], c[2], c[3] = max(c[0], zmax), min(c[1], zmin), c[2] + cnt, t
        # 老格子出窗口
        old = [k for k, c in self._cells.items() if t - c[3] > self.window_s]
        for k in old:
            del self._cells[k]
        f = self._frame(t, p, loc_session, map_ref)
        ms = (time.process_time() - c0) * 1000
        self.stats["cpu_ms_max"] = round(max(self.stats["cpu_ms_max"], ms), 2)
        self.stats["out"] += 1
        return f

    def _frame(self, t: float, p: np.ndarray, loc_session: Any, map_ref: Any) -> GeomFrame:
        n = self.n
        ox = math.floor(p[0] / self.res) - n // 2
        oy = math.floor(p[1] / self.res) - n // 2
        state = np.full((n, n), UNOBSERVED, np.uint8)
        h = np.full((n, n), np.nan, np.float32)
        for (i, j), c in self._cells.items():
            a, b = i - ox, j - oy
            if 0 <= a < n and 0 <= b < n and c[2] >= self.min_pts:
                state[a, b] = OBSERVED
                h[a, b] = c[0]
        return GeomFrame(frame_id=self.frame_id, stamp_s=t, map_ref=map_ref,
                         loc_session=loc_session, res_m=self.res,
                         origin_xy=(ox * self.res, oy * self.res), state=state, height=h,
                         upper=np.full((n, n), np.nan, np.float32),
                         source=f"online:{VERSION}", proxy=True, ttl_s=self.ttl_s)


def judge(f: GeomFrame | None, x: float, y: float, profile: Profile | None) -> str:
    """能力判断:没有档案 → 一律 UNKNOWN(当前没有 D1 Max 能力档案,不给生产通行结论)。"""
    if f is None or profile is None:
        return UNKNOWN
    c = f.cell(x, y)
    if c is None or f.state[c] != OBSERVED:
        return UNKNOWN
    vals = (float(f.step_m[c]), float(f.slope_deg[c]), float(f.rough_m[c]))
    if any(math.isnan(v) for v in vals):
        return UNKNOWN
    st, sl, ro = vals
    if st >= profile.step_m or sl >= profile.slope_deg or ro >= profile.rough_m:
        return NON_TRAVERSABLE
    return TRAVERSABLE
