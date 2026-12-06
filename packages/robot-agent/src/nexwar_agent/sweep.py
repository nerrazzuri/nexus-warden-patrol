"""D62(开发第 6 阶段):车体扫掠 + 制动余量几何验证(原型,LAB / PROVISIONAL)。

接在 D55 :class:`motion_auth.SweepValidator` 上,替掉一律不放行的 ``NoSweepValidator``(只在原型
分支)。每一拍要下发的速度 (vx, wz):

1. 先按这拍速度走 ``latency_s``(下发到执行的延迟);
2. 再按 ``decel`` / ``wz_decel`` 匀减速到停(制动);
3. 这一路上每隔 ``dt`` 取一个位姿,把**车体矩形**(机身 + 外伸 + 定位误差 + 余量)放上去,
   碰到 **占用或未知** 的格子(出图也算)→ 不放行,报第几秒、哪儿、哪种运动。

覆盖五种运动:前进跟路 / 控制器采样(vx>0)、倒车退路(vx<0)、原地转(vx=0, wz≠0)、
恢复(任意组合)。零速度放行(停车永远允许)。

**参数都是 PROVISIONAL**(仿真台架值 / 厂家标称的保守取整),不是 D1 Max 实测制动标定;
结论只到 LAB,不是安全闭合。未知空间按占用:不清障。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from nexwar_contract.footprint import BASE_MARGIN, BODY_LEN, BODY_WID

#: 全部 PROVISIONAL
PARAMS = {
    "latency_s": 0.15,     # 下发 → 执行(台架一拍 0.1 s + 余量)
    "decel": 0.6,          # 线减速度 m/s²(保守;D1 Max 未标定)
    "wz_decel": 1.5,       # 角减速度 rad/s²
    "loc_err_m": 0.05,     # 定位误差(台架真值;真机要按 D57 的标定换)
    "margin_m": 0.02,      # 额外余量
    "dt": 0.05,            # 扫掠采样间隔 s
}


@dataclass(frozen=True)
class Grid:
    """几何验证用的栅格(行 = y,列 = x):``occ`` 占用;``unknown`` 没看到过(按占用算)。"""
    occ: np.ndarray
    unknown: np.ndarray
    res: float
    origin: tuple[float, float]

    @classmethod
    def of(cls, occupied: np.ndarray, known: np.ndarray | None, res: float,
           origin: tuple[float, float]) -> Grid:
        occ = np.asarray(occupied, dtype=bool)
        unk = np.zeros_like(occ) if known is None else ~np.asarray(known, dtype=bool)
        return cls(occ, unk & ~occ, float(res), (float(origin[0]), float(origin[1])))

    def cells(self, xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return (np.floor((ys - self.origin[1]) / self.res).astype(int),
                np.floor((xs - self.origin[0]) / self.res).astype(int))

    def state(self, i: np.ndarray, j: np.ndarray) -> np.ndarray:
        """每个格:0 空、1 占用、2 未知、3 图外(图外按占用)。"""
        h, w = self.occ.shape
        out = (i < 0) | (j < 0) | (i >= h) | (j >= w)
        st = np.full(i.shape, 3, dtype=np.int8)
        ok = ~out
        st[ok] = np.where(self.occ[i[ok], j[ok]], 1, np.where(self.unknown[i[ok], j[ok]], 2, 0))
        return st


class Classified:
    """通用来源:``classify(xs, ys)`` 回 (状态 0 空 / 1 占用 / 2 未知 / 3 图外, 格号);
    ``res`` 采样格长。
    给运行时用:地图墙 ∪ 实时障碍记忆(看不见的照未知)。"""

    def __init__(self, classify, res: float) -> None:
        self._f = classify
        self.res = float(res)

    def lookup(self, xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return self._f(xs, ys)


def _grid_lookup(g: Grid, xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    i, j = g.cells(xs, ys)
    return g.state(i, j), i.astype(np.int64) * 1_000_003 + j


def _body_points(half_l: float, half_w: float, step: float) -> np.ndarray:
    """车体矩形(含膨胀)的采样点(车体系),间距 ≤ step,边界一定在里面。"""
    nx = max(2, int(math.ceil(2 * half_l / step)) + 1)
    ny = max(2, int(math.ceil(2 * half_w / step)) + 1)
    u, v = np.meshgrid(np.linspace(-half_l, half_l, nx), np.linspace(-half_w, half_w, ny))
    return np.stack([u.ravel(), v.ravel()], axis=1)


def _perimeter_points(half_l: float, half_w: float, step: float) -> np.ndarray:
    """车体矩形**边上**的采样点(车体系),间距 ≤ step。车体连续移动时,外面的格子要进到车体里面,
    一定先压到边;所以扫掠只查边(起步时已经在里面的,按 :meth:`check` 的「此刻已碰到」处理)。"""
    nx = max(2, int(math.ceil(2 * half_l / step)) + 1)
    ny = max(2, int(math.ceil(2 * half_w / step)) + 1)
    us = np.linspace(-half_l, half_l, nx)
    vs = np.linspace(-half_w, half_w, ny)
    pts = [(u, -half_w) for u in us] + [(u, half_w) for u in us]
    pts += [(-half_l, v) for v in vs[1:-1]] + [(half_l, v) for v in vs[1:-1]]
    return np.asarray(pts, dtype=float)


def trajectory(pose: tuple[float, float, float], vx: float, wz: float,
               p: dict[str, float] = PARAMS, max_step: float | None = None,
               reach: float = 0.6) -> list[tuple[float, float, float, float]]:
    """按「延迟 + 匀减速到停」积分出的 (t, x, y, yaw);第一项是此刻。

    ``max_step``:车体上任一点(离中心不超过 ``reach``)两次采样之间最多挪多远 —— 采样间隔按它
    收紧,快的时候不会从一个格子上跳过去。"""
    x, y, th = pose
    out = [(0.0, x, y, th)]
    dt, t = p["dt"], 0.0
    if max_step is not None:
        rate = abs(vx) + abs(wz) * reach
        if rate > 0:
            dt = min(dt, max_step / rate)
    v, w = vx, wz
    t_lat = p["latency_s"]
    t_stop = max(abs(vx) / p["decel"], abs(wz) / p["wz_decel"])
    total = t_lat + t_stop
    while t < total - 1e-9:
        h = min(dt, total - t)
        if t >= t_lat:                     # 制动段:两路按同一比例减到零(不改弧线的曲率)
            frac = max(0.0, 1.0 - (t + h - t_lat) / t_stop) if t_stop > 0 else 0.0
            v, w = vx * frac, wz * frac
        x += v * math.cos(th) * h
        y += v * math.sin(th) * h
        th += w * h
        t += h
        out.append((t, x, y, th))
    return out


@dataclass
class GridSweepValidator:
    """实现 D55 ``SweepValidator``;``grid()`` 每拍给此刻的栅格(地图墙 ∪ 实时障碍,未知算占用)。"""
    grid: object                     # Callable[[], Grid | None]
    params: dict[str, float] | None = None
    #: 未知格怎么算:``front`` = 行进方向前方算挡(单元测试 / 对拍用);``guard`` = 不在这里拦,
    #: 全归原守卫的盲带规则(D62 台架:传感器视场外的斜前方也是未知,``front`` 下一步都走不了)
    unknown: str = "front"

    def __post_init__(self) -> None:
        self.p = dict(PARAMS, **(self.params or {}))
        infl = self.p["loc_err_m"] + self.p["margin_m"]
        self.half_l = BODY_LEN / 2 + BASE_MARGIN + infl
        self.half_w = BODY_WID / 2 + BASE_MARGIN + infl
        self._pts: dict[object, np.ndarray] = {}

    def _exact(self, res: float) -> np.ndarray:
        k = ("exact", res)
        if k not in self._pts:
            self._pts[k] = _body_points(self.half_l, self.half_w, res / 4)
        return self._pts[k]

    def body(self, res: float) -> np.ndarray:
        """扫掠采样点:矩形各边再加半格的**边**(保守:跟矩形只擦到一条细边的格子也采得到)。"""
        if res not in self._pts:
            self._pts[res] = _perimeter_points(self.half_l + res / 2, self.half_w + res / 2,
                                               res / 2)
        return self._pts[res]

    def check(self, pose: tuple[float, float, float], vx: float, wz: float,
              kind: str = "follow_path") -> tuple[bool, str]:
        """放宽(写明,不是清障):
        - 未知格只在行进方向前方(此刻机身前沿以外;倒车 = 后沿以外)算挡;侧面盲带 / 原地转
          扫到的未知不在这里拦,归原守卫的盲带规则。占用、地图墙、图外一律拦。
        - 此刻(膨胀后)已经碰到的格不再算 —— 贴墙站着也能离开;往里多碰一格就拦。"""
        if vx == 0 and wz == 0:
            return True, "零速度"
        g = self.grid() if callable(self.grid) else None
        if g is None:
            return False, "没有可用的栅格(地图 / 障碍数据缺):不放行"
        look = g.lookup if isinstance(g, Classified) else (lambda xs, ys: _grid_lookup(g, xs, ys))
        pts = self.body(g.res)
        x0, y0, th0 = pose
        c0, s0 = math.cos(th0), math.sin(th0)
        # 「此刻已碰到」只按**不加半格**的矩形算(只会比真重叠少 —— 保守)
        p0 = self._exact(g.res)
        st0, k0 = look(x0 + c0 * p0[:, 0] - s0 * p0[:, 1], y0 + s0 * p0[:, 0] + c0 * p0[:, 1])
        already = set(k0[st0 != 0].tolist())
        hl = BODY_LEN / 2
        reach = math.hypot(self.half_l, self.half_w)
        traj = trajectory(pose, vx, wz, self.p, max_step=g.res / 2, reach=reach)[1:]
        if not traj:
            return True, ""
        T = np.asarray(traj, dtype=float)                       # (n, 4): t, x, y, th
        c, s = np.cos(T[:, 3])[:, None], np.sin(T[:, 3])[:, None]
        xs = (T[:, 1:2] + c * pts[:, 0] - s * pts[:, 1]).ravel()   # 一次查完(每拍只调一次来源)
        ys = (T[:, 2:3] + s * pts[:, 0] + c * pts[:, 1]).ravel()
        st, keys = look(xs, ys)
        bad = st != 0
        if bad.any():
            # 未知只在**行进方向前方**(此刻机身前沿 / 后沿以外)算挡;侧面盲带、原地转扫到的未知
            # 归原守卫的盲带规则(先看清再转,D61 沿用)—— 不然侧面盲带让机器人一步都走不了
            if self.unknown == "guard":
                bad &= st != 2
            else:
                u = c0 * (xs - x0) + s0 * (ys - y0)
                front = (u > hl) if vx > 0 else (u < -hl) if vx < 0 else np.zeros_like(u,
                                                                                    dtype=bool)
                bad &= ~((st == 2) & ~front)
            for k in np.flatnonzero(bad):                       # 按时间先后(行优先)
                if int(keys[k]) in already:
                    continue
                t = T[k // len(pts), 0]
                what = {1: "占用", 2: "未知", 3: "图外"}[int(st[k])]
                return False, (f"{kind}:{t:.2f} s 后车体扫到{what}处 ({xs[k]:.2f}, {ys[k]:.2f})"
                               f"(含延迟 {self.p['latency_s']:g} s、制动 {self.p['decel']:g} m/s²)")
        return True, ""

    # D55 SweepValidator 协议
    def validate(self, q):                       # q: motion_auth.SweepQuery
        from nexwar_agent.motion_auth import Verdict
        ok, why = self.check(q.pose, q.vel.vx, q.vel.wz, q.vel.kind)
        return Verdict(ok, why)
