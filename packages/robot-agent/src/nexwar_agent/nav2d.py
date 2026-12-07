"""D79(第 7A 阶段):M10 二维定位后端 —— **公共接口 + 离线适配原型**(不选型、不接真雷达、没接线)。

R79 没有固定证据之前不定算法胜者(现有 2D Matcher / SLAM Toolbox / AMCL …都可以接在同一接口后面)。
这里只给:

- :class:`LocBackend`:两种后端同一套接口(起、给先验、每拍交证据、健康、能力声明);
- :class:`Scan2D` / :class:`Grid2D`:真实 ``LaserScan`` / 占用栅格的数据契约(字段跟 ROS 一致);
- :class:`KnownPoseCheck2D`:**已知位姿核对**的离线参考实现 —— 扫描端点落在墙上的比例 + 先验附近
  搜索有没有**别的**同样好的位姿(歧义 → 拒)。不是生产算法,只用来让「已知位姿 → 核对 → 状态机」
  的正负例能离线跑通;
- :class:`Offline2DBackend`:把上面包成 ``nav2d`` 后端,证据交给 D71 选择器。

二维的边界(写进能力声明,不当完整体积):只看扫描平面那一层;玻璃、悬空 / 低矮障碍、落差、
扫描平面受俯仰 / 遮挡影响都**看不到** → ``height_m`` 永远 ``None``;ODD 限平整结构化室内已验证路线。
3D 投影或合成扫描只能当代理,不冒充 M10 实测。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from nexwar_agent.backend_select import BackendEvidence, MapInfo

CAPS_2D = {
    "kind": "2d", "height_evidence": False, "observes": "scan_plane_only",
    "blind": ("glass", "overhang", "low_obstacle", "drop", "plane_tilt", "occlusion"),
    "odd": "flat_structured_indoor_verified_routes",
}


@dataclass(frozen=True)
class Scan2D:
    """``sensor_msgs/LaserScan`` 的离线等价物(只取核对要用的字段)。"""
    stamp: float
    frame_id: str
    angle_min: float
    angle_increment: float
    range_min: float
    range_max: float
    ranges: tuple[float, ...]
    seq: int
    identity: str = "unknown"                 # native / derived / unknown(D72 协议)


@dataclass(frozen=True)
class Grid2D:
    """占用栅格(``nav_msgs/OccupancyGrid`` 语义):``occ`` 行 = y,列 = x。"""
    occ: np.ndarray                           # bool
    res: float
    origin: tuple[float, float]

    def dist_field(self, cap_m: float = 1.0) -> np.ndarray:
        """到最近占用格的距离(m,截到 ``cap_m``)。两遍倒角距离,够核对用。"""
        h, w = self.occ.shape
        big = cap_m / self.res + 1
        d = np.where(self.occ, 0.0, big)
        r2 = math.sqrt(2)
        for i in range(h):
            for j in range(w):
                if d[i, j]:
                    for di, dj, c in ((-1, 0, 1), (0, -1, 1), (-1, -1, r2), (-1, 1, r2)):
                        a, b = i + di, j + dj
                        if 0 <= a < h and 0 <= b < w and d[a, b] + c < d[i, j]:
                            d[i, j] = d[a, b] + c
        for i in range(h - 1, -1, -1):
            for j in range(w - 1, -1, -1):
                for di, dj, c in ((1, 0, 1), (0, 1, 1), (1, 1, r2), (1, -1, r2)):
                    a, b = i + di, j + dj
                    if 0 <= a < h and 0 <= b < w and d[a, b] + c < d[i, j]:
                        d[i, j] = d[a, b] + c
        return np.minimum(d * self.res, cap_m)


def endpoints(scan: Scan2D, pose: tuple[float, float, float],
              mount: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> np.ndarray:
    r = np.asarray(scan.ranges, dtype=float)
    a = scan.angle_min + scan.angle_increment * np.arange(r.size)
    ok = np.isfinite(r) & (r >= scan.range_min) & (r <= scan.range_max)
    r, a = r[ok], a[ok]
    mx, my, myaw = mount
    lx, ly = mx + r * np.cos(a + myaw), my + r * np.sin(a + myaw)
    x, y, th = pose
    c, s = math.cos(th), math.sin(th)
    return np.stack([x + c * lx - s * ly, y + s * lx + c * ly], axis=1)


@dataclass
class KnownPoseCheck2D:
    grid: Grid2D
    hit_m: float = 0.10            # PROVISIONAL
    min_hit: float = 0.80          # PROVISIONAL
    min_points: int = 60
    win_xy: float = 0.5            # 先验附近搜索窗(不是全局重定位)
    win_yaw: float = math.radians(15)
    step_xy: float = 0.05
    step_yaw: float = math.radians(2.5)
    ambig_gap: float = 0.03        # 别的位姿分数差不到这么多 = 歧义
    distinct_xy: float = 0.3
    distinct_yaw: float = math.radians(10)

    def __post_init__(self) -> None:
        self._df = self.grid.dist_field()

    def score(self, scan: Scan2D, pose: tuple[float, float, float]) -> tuple[float, int]:
        p = endpoints(scan, pose)
        if not len(p):
            return 0.0, 0
        ox, oy = self.grid.origin
        j = np.floor((p[:, 0] - ox) / self.grid.res).astype(int)
        i = np.floor((p[:, 1] - oy) / self.grid.res).astype(int)
        h, w = self._df.shape
        inside = (i >= 0) & (j >= 0) & (i < h) & (j < w)
        hit = np.zeros(len(p), dtype=bool)
        hit[inside] = self._df[i[inside], j[inside]] <= self.hit_m
        return float(hit.mean()), len(p)

    def check(self, scan: Scan2D, prior: tuple[float, float, float]
              ) -> tuple[bool, str, tuple[float, float, float] | None]:
        """先验附近核对:最好的位姿够好、离先验不出窗、且没有**别的**差不多好的位姿。"""
        best: list[tuple[float, tuple[float, float, float]]] = []
        n_xy = int(round(self.win_xy / self.step_xy))
        n_th = int(round(self.win_yaw / self.step_yaw))
        npts = 0
        for a in range(-n_xy, n_xy + 1):
            for b in range(-n_xy, n_xy + 1):
                for k in range(-n_th, n_th + 1):
                    q = (prior[0] + a * self.step_xy, prior[1] + b * self.step_xy,
                         prior[2] + k * self.step_yaw)
                    s, npts = self.score(scan, q)
                    best.append((s, q))
        if npts < self.min_points:
            return False, f"有效扫描点太少({npts})", None
        best.sort(key=lambda t: -t[0])
        s0, q0 = best[0]
        if s0 < self.min_hit:
            return False, f"扫描跟地图对不上(命中 {s0:.2f} < {self.min_hit})", None
        for s, q in best[1:]:
            if s0 - s > self.ambig_gap:
                break
            if (math.hypot(q[0] - q0[0], q[1] - q0[1]) > self.distinct_xy
                    or abs(math.remainder(q[2] - q0[2], math.tau)) > self.distinct_yaw):
                return False, (f"歧义:({q[0]:.2f}, {q[1]:.2f}) 跟最好的 ({q0[0]:.2f}, {q0[1]:.2f}) "
                               f"分数差 {s0 - s:.3f}"), None
        return True, "", q0


class LocBackend(Protocol):
    name: str

    def capabilities(self) -> dict: ...
    def start(self, m: MapInfo, gen: int) -> None: ...
    def seed(self, prior: tuple[float, float, float]) -> None: ...
    def on_scan(self, scan: Scan2D, now: float) -> BackendEvidence | None: ...


@dataclass
class Offline2DBackend:
    """``nav2d`` 后端的离线原型:先验 → 核对 → 交证据给 D71 选择器。不是选型结果。"""
    check: KnownPoseCheck2D
    name: str = "nav2d"
    gen: int = 0
    map: MapInfo | None = None
    prior: tuple[float, float, float] | None = None
    pose: tuple[float, float, float] | None = None
    last_seq: int = 0
    session: int = 0
    why: str = ""

    def capabilities(self) -> dict:
        return dict(CAPS_2D)

    def start(self, m: MapInfo, gen: int) -> None:
        self.map, self.gen, self.pose, self.prior = m, gen, None, None
        self.session += 1

    def seed(self, prior: tuple[float, float, float]) -> None:
        """人工 / 外部位姿**只当先验**:清掉旧位姿,重新核对才算数。"""
        self.prior, self.pose = prior, None

    def on_scan(self, scan: Scan2D, now: float) -> BackendEvidence | None:
        if self.map is None or self.prior is None:
            self.why = "没有地图 / 先验"
            return None
        if scan.seq <= self.last_seq:
            self.why = "扫描序号没前进(旧帧 / 重复)"
            return None
        self.last_seq = scan.seq
        ok, why, q = self.check.check(scan, self.prior)
        self.why = why
        if not ok or q is None:
            return None
        self.pose = q
        return BackendEvidence(
            backend=self.name, gen=self.gen, map_id=self.map.map_id,
            map_version=self.map.version, loc_session=f"2d-{self.session}",
            xy_sigma_m=self.check.step_xy, yaw_sigma_rad=self.check.step_yaw,
            height_m=None, input_identity=scan.identity, observed_at=scan.stamp, healthy=True)
