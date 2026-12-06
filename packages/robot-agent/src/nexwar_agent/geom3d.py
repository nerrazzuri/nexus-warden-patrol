"""D59 三维几何感知接口(隔离原型,分支 ``d59-geom3d-proto``;**没接线**)。

给以后的高程 / 几何层定一个数据接口和调试输出,先能离线接研究线的结果(E04:上游
elevation_mapping_cupy 按状态读)。**不是**高程算法、**不进**生产守卫和运动许可:

- 每一帧带:局部参考系、传感器时刻、地图、定位会话、分辨率、原点、来源;
- 每格一个**观测状态**:``OBSERVED``(有高度)/ ``UPPER_BOUND``(只知道上界,高度不确定)/
  ``UNOBSERVED``;派生的高度、坡度、粗糙度、落差和置信度只在 ``OBSERVED`` 上有值,其余 NaN;
- 定位会话或地图变了(重定位跳变)→ 整帧作废;过了有效期 → 不给;
- 不确定 / 没观测 **永远不算可通行**,也**不清障**:这里没有能把格子判成「空」去覆盖守卫的接口
  (:func:`traversable` 对非 ``OBSERVED`` 一律回 None = 不知道)。

不用 ANYmal 可通行性 CNN 当 D1 Max 判据(研究线 E04 的 CNN 输出可以记、不参与本模块的任何判断)。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

UNOBSERVED, UPPER_BOUND, OBSERVED = 0, 1, 2
STATE_NAMES = {UNOBSERVED: "unobserved", UPPER_BOUND: "upper_bound", OBSERVED: "observed"}
#: 默认有效期(秒):动态数据过了就不给
TTL_S = 1.0
#: 原型的落差 / 坡度阈值(PROVISIONAL,物理能力档案出来以前不当真)
PROVISIONAL = {"step_m": 0.10, "slope_deg": 20.0, "rough_m": 0.05}


@dataclass
class GeomFrame:
    frame_id: str                       # 局部参考系(如 odom);研究数据是 world
    stamp_s: float                      # 传感器时刻(采集那一刻,不是收到的时刻)
    map_ref: tuple[str, str] | None
    loc_session: int | None
    res_m: float
    origin_xy: tuple[float, float]      # 网格 [0, 0] 格的左下角(参考系里)
    state: np.ndarray                   # uint8 (H, W)
    height: np.ndarray                  # float32;非 OBSERVED 为 NaN
    upper: np.ndarray                   # float32;UPPER_BOUND 处的上界高度,其余 NaN
    source: str = ""
    proxy: bool = True                  # 研究结果 / 离线数据 = 代理,不是在线生产
    ttl_s: float = TTL_S
    slope_deg: np.ndarray = field(default=None)       # type: ignore[assignment]
    rough_m: np.ndarray = field(default=None)         # type: ignore[assignment]
    step_m: np.ndarray = field(default=None)          # type: ignore[assignment]
    confidence: np.ndarray = field(default=None)      # type: ignore[assignment]

    def __post_init__(self) -> None:
        if not (math.isfinite(self.res_m) and self.res_m > 0):
            raise ValueError("分辨率要是正数")
        s = self.state.shape
        if len(s) != 2 or self.height.shape != s or self.upper.shape != s:
            raise ValueError("各层形状要一样")
        if not np.isin(self.state, (UNOBSERVED, UPPER_BOUND, OBSERVED)).all():
            raise ValueError("观测状态只有 0 / 1 / 2")
        obs = self.state == OBSERVED
        if np.isnan(self.height[obs]).any():
            raise ValueError("已观测的格子要有高度")
        self.height = np.where(obs, self.height, np.nan).astype(np.float32)
        self.upper = np.where(self.state == UPPER_BOUND, self.upper, np.nan).astype(np.float32)
        if self.slope_deg is None:
            self.slope_deg, self.rough_m, self.step_m, self.confidence = derive(
                self.height, obs, self.res_m)

    def cell(self, x: float, y: float) -> tuple[int, int] | None:
        i = math.floor((x - self.origin_xy[0]) / self.res_m)
        j = math.floor((y - self.origin_xy[1]) / self.res_m)
        if 0 <= i < self.state.shape[0] and 0 <= j < self.state.shape[1]:
            return i, j
        return None


def derive(h: np.ndarray, obs: np.ndarray, res: float):
    """从已观测高度派生坡度、粗糙度、落差、置信度(3×3 邻域;邻格没观测就不算进去)。

    只是给调试 / 对照用的简单量,**不是**高程算法。置信度 = 3×3 邻域里已观测格的比例。"""
    H, W = h.shape
    pad = np.pad(np.where(obs, h, np.nan), 1, constant_values=np.nan)
    nb = np.stack([pad[1 + di:1 + di + H, 1 + dj:1 + dj + W]
                   for di in (-1, 0, 1) for dj in (-1, 0, 1)])
    import warnings
    with np.errstate(invalid="ignore", all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)   # 全 NaN 邻域(没观测)是正常的
        cnt = np.sum(~np.isnan(nb), axis=0)
        conf = cnt / 9.0
        step = np.nanmax(np.abs(nb - h[None]), axis=0) if cnt.any() else np.full_like(h, np.nan)
        rough = np.nanstd(nb, axis=0)
        gx = (pad[2:, 1:-1] - pad[:-2, 1:-1]) / (2 * res)
        gy = (pad[1:-1, 2:] - pad[1:-1, :-2]) / (2 * res)
        slope = np.degrees(np.arctan(np.hypot(gx, gy)))
    nan = ~obs
    for a in (step, rough, slope):
        a[nan] = np.nan
    conf = np.where(obs, conf, 0.0)
    return (slope.astype(np.float32), rough.astype(np.float32), step.astype(np.float32),
            conf.astype(np.float32))


def traversable(f: GeomFrame, x: float, y: float) -> bool | None:
    """这一格按原型阈值算不算能走:``None`` = 不知道(没观测、只有上界、出界、派生量算不出)。

    **只是调试 / 对照用**,没有任何生产代码调用;不确定永远不是 True。"""
    c = f.cell(x, y)
    if c is None or f.state[c] != OBSERVED:
        return None
    vals = (float(f.step_m[c]), float(f.slope_deg[c]), float(f.rough_m[c]))
    if any(math.isnan(v) for v in vals):
        return None
    st, sl, ro = vals
    P = PROVISIONAL
    return st < P["step_m"] and sl < P["slope_deg"] and ro < P["rough_m"]


class GeomStore:
    """只留最新一帧;定位会话 / 地图变了(重定位跳变)整帧作废;过期不给。"""

    def __init__(self) -> None:
        self.frame: GeomFrame | None = None
        self.session: int | None = None
        self.map_ref: tuple[str, str] | None = None
        self.dropped = {"stale_session": 0, "invalidated": 0}

    def set_localization(self, session: int | None, map_ref: tuple[str, str] | None) -> None:
        if (session, map_ref) != (self.session, self.map_ref):
            if self.frame is not None:
                self.dropped["invalidated"] += 1
            self.session, self.map_ref, self.frame = session, map_ref, None

    def put(self, f: GeomFrame) -> bool:
        if self.session is None or f.loc_session != self.session or f.map_ref != self.map_ref:
            self.dropped["stale_session"] += 1
            return False
        if self.frame is not None and f.stamp_s <= self.frame.stamp_s:
            return False
        self.frame = f
        return True

    def get(self, now_s: float) -> GeomFrame | None:
        f = self.frame
        if f is None or now_s - f.stamp_s > f.ttl_s or now_s < f.stamp_s - 0.5:
            return None
        return f


# ------------------------------------------------------------ 研究数据(E04 回看帧)


def from_emc_review(npz: Any, i: int, *, map_ref: tuple[str, str] | None = None,
                    loc_session: int | None = None,
                    source: str = "research:E04 elevation_mapping_cupy@20a8a26b") -> GeomFrame:
    """研究线 ``b06-elev2/*/review_A.npz`` 的第 ``i`` 帧 → :class:`GeomFrame`(世界系,代理)。

    ``emc_xy0`` = (中心 x, 中心 y, 分辨率);``emc_valid`` = 已观测,``emc_ub`` = 只有上界。
    上游的可通行性 CNN(``emc_trav``)**不读**。"""
    valid = np.asarray(npz[f"emc_valid_{i}"], bool)
    ub = np.asarray(npz[f"emc_ub_{i}"], bool) & ~valid
    elev = np.asarray(npz[f"emc_elev_{i}"], np.float32)
    cx, cy, res = (float(v) for v in npz[f"emc_xy0_{i}"])
    n = valid.shape[0]
    state = np.where(valid, OBSERVED, np.where(ub, UPPER_BOUND, UNOBSERVED)).astype(np.uint8)
    return GeomFrame(frame_id="world", stamp_s=float(npz[f"t_{i}"]), map_ref=map_ref,
                     loc_session=loc_session, res_m=res,
                     origin_xy=(cx - n / 2 * res, cy - valid.shape[1] / 2 * res), state=state,
                     height=np.where(valid, elev, np.nan), upper=np.where(ub, elev, np.nan),
                     source=source, proxy=True, ttl_s=math.inf)


def summary(f: GeomFrame) -> dict[str, Any]:
    n = f.state.size
    obs = f.state == OBSERVED
    def q(a):
        v = a[obs & ~np.isnan(a)]
        return None if v.size == 0 else round(float(np.percentile(v, 95)), 3)
    return {"frame_id": f.frame_id, "stamp_s": f.stamp_s, "map_ref": f.map_ref,
            "loc_session": f.loc_session, "res_m": f.res_m, "origin_xy": list(f.origin_xy),
            "shape": list(f.state.shape), "source": f.source, "proxy": f.proxy,
            "share": {STATE_NAMES[k]: round(float((f.state == k).sum()) / n, 4)
                      for k in STATE_NAMES},
            "p95": {"step_m": q(f.step_m), "slope_deg": q(f.slope_deg), "rough_m": q(f.rough_m)},
            "provisional": PROVISIONAL}


def write_pgm(path: Path, f: GeomFrame) -> None:
    """调试图:未观测黑、只有上界灰、已观测按落差(浅 = 平,深 = 落差大,>= 阈值最深)。"""
    img = np.zeros(f.state.shape, np.uint8)
    img[f.state == UPPER_BOUND] = 96
    obs = f.state == OBSERVED
    st = np.nan_to_num(f.step_m, nan=0.0)
    img[obs] = (255 - np.clip(st[obs] / PROVISIONAL["step_m"], 0, 1) * 100).astype(np.uint8)
    h, w = img.shape
    path.write_bytes(f"P5 {w} {h} 255\n".encode() + np.flipud(img.T).tobytes())


def main(argv: list[str] | None = None) -> int:
    """离线:``python -m nexwar_agent.geom3d <review_A.npz> <输出目录> [--every N]``。"""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("npz")
    ap.add_argument("out")
    ap.add_argument("--every", type=int, default=10)
    a = ap.parse_args(argv)
    d = np.load(a.npz)
    n = len([k for k in d.files if k.startswith("t_")])
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "geom3d.jsonl", "w", encoding="utf-8") as fh:
        for i in range(0, n, max(1, a.every)):
            f = from_emc_review(d, i)
            fh.write(json.dumps({"i": i, **summary(f)}, ensure_ascii=False) + "\n")
            write_pgm(out / f"frame_{i:04d}.pgm", f)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
