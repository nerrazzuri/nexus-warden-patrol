"""三维核验用的地图模型:只读现有 Super-LIO 地图目录,**不重建、不改写**旧图。

移植自研究线冻结实现(``research/navbench/b02/reloc_bench.py`` 的 ``Map`` + ``p0/common.py``,研究分支
``6e456d62``),只保留 U3(T1 + T3 + T5 → small_gicp)用得到的部分:

- 放平矩阵(``frames.json`` 的 ``level_matrix``)把 ``superlio_map.pcd`` 转到放平地图系;
- 0.3 m 地面高度栅格 ``G``(每格最低点、5 × 5 隔一取最小、空格补中位数)—— T3 高程、候选位姿的 z 用;
- ``floor.pgm`` 可通行栅格(``floor_free``)—— T3 只在可通行格上出候选;
- 0.2 m 体素整图 ``P3`` + KD 树 + small_gicp 目标 —— 三维精配和内点率。

研究版里给 T2(多层 BEV)和 T6(Scan Context)用的部分没搬:U3 不用,省内存。

地图身份 = 清单摘要(:func:`manifest_digest`,与代理 ``shadow3d.map_digest`` 同一算法,有测试核对)。
派生的东西(高程索引、BBS 体素)都按摘要缓存,摘要变了就是另一张图,不会静默沿用。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

#: 与 ``nexwar_agent.shadow3d.MANIFEST_FILES`` 同一份
MANIFEST_FILES = ("superlio_map.pcd", "floor.pgm", "floor.yaml", "frames.json", "build.json")
#: 研究线常量(冻结,不是生产阈值):放平后传感器离地高度、地面栅格分辨率
HS = 0.5
RES = 0.3
VOXEL3 = 0.2


def manifest_digest(map_dir: str | Path) -> str:
    """清单摘要:各文件 (名, sha256, 字节) 按名排序 → JSON → sha256;不在的记 missing。"""
    rows: list[list[Any]] = []
    for name in sorted(MANIFEST_FILES):
        p = Path(map_dir) / name
        try:
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            rows.append([name, h, p.stat().st_size])
        except OSError:
            rows.append([name, "missing", 0])
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def wrap_deg(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


def voxel(p: np.ndarray, v: float) -> np.ndarray:
    """每个体素留第一个点(按原顺序)。与研究版逐位一致。"""
    k = np.floor(p / v).astype(np.int64)
    _, i = np.unique(k, axis=0, return_index=True)
    return p[np.sort(i)]


def pose_T(x: float, y: float, z: float, yaw_deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    T = np.eye(4)
    T[:2, :2] = [[c, -s], [s, c]]
    T[:3, 3] = [x, y, z]
    return T


def T_xyyaw(T: np.ndarray) -> tuple[float, float, float]:
    return float(T[0, 3]), float(T[1, 3]), math.degrees(math.atan2(T[1, 0], T[0, 0]))


def pose_err(Ta: np.ndarray, Tb: np.ndarray) -> tuple[float, float]:
    """平面距离(m)、航向差绝对值(度)。"""
    xa, ya, wa = T_xyyaw(Ta)
    xb, yb, wb = T_xyyaw(Tb)
    return math.hypot(xa - xb, ya - yb), abs(wrap_deg(wa - wb))


def apply(T: np.ndarray, P: np.ndarray) -> np.ndarray:
    return P @ T[:3, :3].T + T[:3, 3]


class MapModel:
    """一张地图的只读模型。``gicp=False`` 时不建 small_gicp 目标(测试 / 只要高程时用)。"""

    def __init__(self, map_dir: str | Path, *, gicp: bool = True) -> None:
        from nexwar_localizer.frames import Frames
        from nexwar_localizer.slioloc import read_pcd
        from scipy.spatial import cKDTree

        from nexwar_contract.planning.costmap import load_floor

        d = Path(map_dir)
        self.dir = d
        self.digest = manifest_digest(d)
        fr = Frames.load(d / "frames.json")
        self.level = np.array(fr.level_matrix(), dtype=float)
        raw = np.asarray(read_pcd(d / "superlio_map.pcd"), dtype=np.float64)
        raw = raw[np.isfinite(raw).all(1)]
        P = raw @ self.level.T
        self.n_raw = int(len(P))
        lo, hi = P[:, :2].min(0) - 2, P[:, :2].max(0) + 2
        self.origin = lo
        self.shape = tuple(int(v) for v in np.ceil((hi - lo) / RES).astype(int))
        ij = np.floor((P[:, :2] - lo) / RES).astype(int)
        G = np.full(self.shape, np.inf)
        np.minimum.at(G, (ij[:, 0], ij[:, 1]), P[:, 2])
        k = 5
        Gp = np.pad(G, k, constant_values=np.inf)
        G = np.min([Gp[k + a:k + a + self.shape[0], k + b:k + b + self.shape[1]]
                    for a in range(-k, k + 1, 2) for b in range(-k, k + 1, 2)], axis=0)
        G[~np.isfinite(G)] = np.median(P[:, 2])
        self.G = G
        free, fres, forg = load_floor(d)
        self.free, self.fres, self.forg = np.asarray(free, bool), float(fres), forg
        self.gx = lo[0] + (np.arange(self.shape[0]) + 0.5) * RES
        self.gy = lo[1] + (np.arange(self.shape[1]) + 0.5) * RES
        Pv = voxel(P, VOXEL3)
        self.P3 = Pv
        self.kd3 = cKDTree(Pv)
        self.bbox = (float(Pv[:, 0].min()), float(Pv[:, 1].min()),
                     float(Pv[:, 0].max()), float(Pv[:, 1].max()))
        self.target = self.target_tree = None
        if gicp:
            import small_gicp
            self.target, self.target_tree = small_gicp.preprocess_points(
                Pv, downsampling_resolution=VOXEL3)

    # ---------------------------------------------------------------- 查询
    def floor_free(self, x: float, y: float) -> bool:
        c, r = int((x - self.forg[0]) / self.fres), int((y - self.forg[1]) / self.fres)
        return 0 <= r < self.free.shape[0] and 0 <= c < self.free.shape[1] and bool(self.free[r, c])

    def ground(self, x: float, y: float) -> float:
        i = int(np.clip((x - self.origin[0]) / RES, 0, self.shape[0] - 1))
        j = int(np.clip((y - self.origin[1]) / RES, 0, self.shape[1] - 1))
        return float(self.G[i, j])

    def T_of(self, x: float, y: float, yaw_deg: float) -> np.ndarray:
        """平面候选 → 放平地图系 4 × 4(z = 该处地面 + 传感器高)。"""
        return pose_T(x, y, self.ground(x, y) + HS, yaw_deg)

    def inlier(self, src: np.ndarray, T: np.ndarray, r: float = 0.2) -> float:
        d, _ = self.kd3.query(apply(T, src), distance_upper_bound=r)
        return float(np.mean(np.isfinite(d)))

    def refine(self, src: np.ndarray, T0: np.ndarray, final_mc: float = 0.3
               ) -> tuple[np.ndarray, float, Any]:
        """small_gicp GICP 1.0 → 0.3 m(与研究版相同)。→ (位姿, 内点率 @0.2 m, 最后一次结果)。"""
        import small_gicp
        s, _ = small_gicp.preprocess_points(src, downsampling_resolution=VOXEL3)
        T, r = T0, None
        for mc in (1.0, final_mc):
            r = small_gicp.align(self.target, s, self.target_tree, init_T_target_source=T,
                                 registration_type="GICP", max_correspondence_distance=mc)
            T = r.T_target_source
        return T, self.inlier(src, T), r

    def coverage(self, x: float, y: float, radius: float = 10.0) -> dict[str, Any]:
        """候选位姿周围的地图覆盖(只描述,不判定):半径内地图点数、八个方向里有点的方向数。"""
        idx = self.kd3.query_ball_point([x, y, self.ground(x, y) + HS], radius)
        n = len(idx)
        sectors = 0
        if n:
            Q = self.P3[idx]
            ang = np.degrees(np.arctan2(Q[:, 1] - y, Q[:, 0] - x)) + 180.0
            sectors = int(len(np.unique(np.floor(ang / 45.0).astype(int) % 8)))
        inside = self.bbox[0] <= x <= self.bbox[2] and self.bbox[1] <= y <= self.bbox[3]
        return {"radius_m": radius, "map_pts": int(n), "sectors8": sectors,
                "inside_bbox": bool(inside), "floor_free": self.floor_free(x, y)}
