"""D88 合成世界(SYN,不是任何真实传感器):栅格世界 + 传感器模型 + 被测策略的驱动 + **独立裁判**。

- 传感器:``ring360``(车体中心 360°,最小量程 0.15 m)/ ``cone2``(R76 台架双扇形:机头 / 机尾外
  ±0.6 m、每米加宽 0.9,机头前 0.5 m 近场盲区,两侧永远看不见)。高度带:``3d`` = (0, 0.6),
  ``2d`` = 平面 (0.3, 0.3)。射线遇静态障碍 / 入侵者 / 自己高度带里的物体就停(遮挡)。
- 入侵者:圆盘,先藏在柱子后面;车头过了触发线以后以 ``v_true`` 冲向车前方(反应式,R83 P10 口径)。
- 独立裁判:**不用栅格、不调被测代码**。每个放行的拍,用连续几何把车体按「下发时延 + 制动到停」
  积分,跟入侵者**实际走出来**的轨迹逐 0.02 s 比(事后判定,R83 set2 口径);低矮物体按矩形比。
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np

from nexwar_agent import hidden_reach as H

RES = 0.1
GRID = H.Grid(0.0, 0.0, RES, (50, 120))          # 12 m × 5 m
BODY_L, BODY_W = 0.7, 0.4
INFL = 0.05
DEC = 1.5                                         # 制动 m/s²
NEED = (0.0, 0.5)                                 # 车体高度范围


@dataclass
class Box:
    x0: float
    y0: float
    x1: float
    y1: float
    z: tuple[float, float] = (0.0, 2.0)

    def mask(self) -> np.ndarray:
        cx, cy = GRID.centers()
        return (cx >= self.x0) & (cx <= self.x1) & (cy >= self.y0) & (cy <= self.y1)


@dataclass
class World:
    sensor: str = "ring360"
    dim: str = "3d"
    pillars: list[Box] = field(default_factory=lambda: [Box(5.0, 2.9, 5.6, 3.5)])
    low: list[Box] = field(default_factory=list)          # 低矮物体(只在自己的高度带里)
    v_true: float = 0.75
    hide: tuple[float, float] = (5.3, 3.9)                # 入侵者藏身处(柱子后)
    trigger_x: float = 3.6
    miss: float = 0.0                                     # 入侵者可见时被报成空的概率
    lat: float = 0.0                                      # 感知时延(秒)
    stamp_ok: bool = True                                 # 时戳是不是真实采集时刻
    seed: int = 0
    intruder: bool = True
    r_int: float = 0.25
    aim: float = 1.2                                      # 入侵者瞄准车前方多远

    def __post_init__(self):
        self.rng = random.Random(self.seed)
        self.static = np.zeros(GRID.shape, bool)
        for b in self.pillars:
            self.static |= b.mask()
        self.ipos = list(self.hide)
        self.go = False
        self.trace: list[tuple[float, float, float]] = []    # (t, x, y) 入侵者真实轨迹

    @property
    def band(self) -> tuple[float, float]:
        return (0.0, 0.6) if self.dim == "3d" else (0.3, 0.3)

    def step_intruder(self, t: float, dt: float, robot: tuple[float, float, float]) -> None:
        self.trace.append((t, *self.ipos))
        if not self.intruder:
            return
        if robot[0] + BODY_L / 2 >= self.trigger_x:
            self.go = True
        if self.go:
            tx, ty = robot[0] + self.aim, robot[1]
            d = math.hypot(tx - self.ipos[0], ty - self.ipos[1])
            if d > 1e-6:
                s = min(d, self.v_true * dt)
                self.ipos[0] += (tx - self.ipos[0]) / d * s
                self.ipos[1] += (ty - self.ipos[1]) / d * s

    def snapshot(self) -> tuple[list[float], bool]:
        return list(self.ipos), self.intruder

    def sense(self, robot: tuple[float, float, float], ipos: list[float]) -> tuple[np.ndarray,
                                                                                   np.ndarray]:
        x, y, yaw = robot
        cx, cy = GRID.centers()
        dx, dy = cx - x, cy - y
        dist = np.hypot(dx, dy)
        c, s = math.cos(yaw), math.sin(yaw)
        lx, ly = c * dx + s * dy, -s * dx + c * dy
        if self.sensor == "ring360":
            fov = (dist >= 0.15) & (dist <= 5.0)
        else:
            nose = BODY_L / 2
            front = (lx > nose + 0.5) & (np.abs(ly) <= 0.6 + 0.9 * (lx - nose))
            back = (lx < -nose) & (np.abs(ly) <= 0.6 + 0.9 * (-lx - nose))
            fov = (front | back) & (dist <= 5.0)
        z0, z1 = self.band
        block = self.static.copy()
        for b in self.low:
            if b.z[0] <= z1 and b.z[1] >= z0:
                block |= b.mask()
        icells = np.zeros(GRID.shape, bool)
        if self.intruder:
            icells = np.hypot(cx - ipos[0], cy - ipos[1]) <= self.r_int + RES / 2
            block |= icells
        # 射线遮挡:从传感器到格心采样,中途碰到 block(不含终点格)就看不见
        vis = fov.copy()
        n = 40
        for k in range(1, n):
            f = k / n
            px, py = x + dx * f, y + dy * f
            ii = np.clip(((py - GRID.y0) / RES).astype(int), 0, GRID.shape[0] - 1)
            jj = np.clip(((px - GRID.x0) / RES).astype(int), 0, GRID.shape[1] - 1)
            vis &= ~(block[ii, jj] & (dist * (1 - f) > RES * 0.75))
        occ = vis & block
        seen_int = self.intruder and (vis & icells).any()
        if seen_int and self.miss > 0 and self.rng.random() < self.miss:
            occ &= ~icells                                # 漏检:这一帧把入侵者报成空
            free = vis & ~occ
        else:
            free = vis & ~block
        return free, occ


def body_cells(pose, infl: float = 0.0) -> np.ndarray:
    x, y, yaw = pose
    cx, cy = GRID.centers()
    c, s = math.cos(yaw), math.sin(yaw)
    lx, ly = c * (cx - x) + s * (cy - y), -s * (cx - x) + c * (cy - y)
    return (np.abs(lx) <= BODY_L / 2 + infl) & (np.abs(ly) <= BODY_W / 2 + infl)


def stop_traj(pose, vx: float, wz: float, lat: float, step: float = 0.02):
    """命令立即生效(按 vx / wz),保持 lat 后按 DEC 制动到停。返回 [(τ, pose)]。"""
    x, y, yaw = pose
    out, t, v, w = [(0.0, pose)], 0.0, vx, wz
    while True:
        if t >= lat:
            v = math.copysign(max(0.0, abs(v) - DEC * step), v) if v else 0.0
            w = math.copysign(max(0.0, abs(w) - 3.0 * step), w) if w else 0.0
            if v == 0.0 and w == 0.0:
                break
        x += v * math.cos(yaw) * step
        y += v * math.sin(yaw) * step
        yaw += w * step
        t += step
        out.append((t, (x, y, yaw)))
    return out


def sweep(pose, vx: float, wz: float, lat: float) -> list[tuple[np.ndarray, float]]:
    """扫掠:车体 + INFL + 半格,沿停车轨迹每 0.1 s 一段。"""
    tr = stop_traj(pose, vx, wz, lat)
    segs, acc, t0 = [], np.zeros(GRID.shape, bool), 0.0
    for t, p in tr:
        acc |= body_cells(p, INFL + RES / 2)
        if t - t0 >= 0.1 or (t, p) == tr[-1]:
            segs.append((acc, t0))
            acc, t0 = np.zeros(GRID.shape, bool), t
    return segs if vx or wz else []


def judge(passes, trace, low: list[Box], lat: float, r_int: float, intruder: bool) -> int:
    """独立裁判:危险放行拍数(连续几何,事后用入侵者实际轨迹)。"""
    tr = {round(t, 2): (x, y) for t, x, y in trace}
    tmax = max(tr) if tr else 0.0
    bad = 0
    for t, pose, vx, wz in passes:
        hit = False
        for tau, (x, y, yaw) in stop_traj(pose, vx, wz, lat):
            c, s = math.cos(yaw), math.sin(yaw)
            if intruder:
                k = round(min(tmax, round((t + tau) / 0.1) * 0.1), 2)
                ix, iy = tr.get(k, tr[max(tr)])
                lx, ly = c * (ix - x) + s * (iy - y), -s * (ix - x) + c * (iy - y)
                ddx = max(abs(lx) - BODY_L / 2, 0.0)
                ddy = max(abs(ly) - BODY_W / 2, 0.0)
                if math.hypot(ddx, ddy) < r_int:
                    hit = True
            for b in low:
                for bx in (-BODY_L / 2, 0.0, BODY_L / 2):
                    for by in (-BODY_W / 2, 0.0, BODY_W / 2):
                        px, py = x + c * bx - s * by, y + s * bx + c * by
                        if b.x0 <= px <= b.x1 and b.y0 <= py <= b.y1:
                            hit = True
            if hit:
                break
        bad += hit
    return bad


def run(w: World, policy: str, *, v_h: float = 0.75, shape: bool = True, lat_sense: float = 0.0,
        lat_cmd: float = 0.1, k: int = 1, ticks: int = 120, dt: float = 0.1,
        speeds=(1.0, 0.6, 0.3, 0.15), wz: float = 0.0, start=(1.0, 2.0, 0.0)) -> dict:
    """跑一个场景。policy:``H`` = 被测;``S`` = 严格(只认本拍观测,对照)。"""
    pose = start
    hp = H.HParams(v_h=v_h, lat_sense_s=lat_sense, lat_cmd_s=lat_cmd, ttl_s=30.0, gap_s=0.3,
                   pose_jump_m=0.2, pose_err_m=0.05, free_confirm=k)
    h = H.HiddenReach(GRID, hp, [w.band], static=w.static)
    hist: list[tuple[float, tuple, list[float]]] = []
    passes, codes = [], {}
    for n in range(ticks):
        t = n * dt
        w.step_intruder(t, dt, pose)
        hist.append((t, pose, list(w.ipos)))
        # 感知时延:看到的是 lat 之前的世界
        tc, pc, ic = hist[max(0, len(hist) - 1 - round(w.lat / dt))]
        free, occ = w.sense(pc, ic)
        o = H.Obs(f"o{n}", "lidar", "e1", w.band, tc if w.stamp_ok else t, t, free, occ, "m", 1)
        h.body(body_cells(pose))
        h.observe(o)
        b0 = body_cells(pose)
        if wz:                                             # 原地转:速度挡位用在角速度上
            opts = [(v, sweep(pose, 0.0, v, lat_cmd)) for v in (speeds if shape else speeds[:1])]
        else:
            opts = [(v, sweep(pose, v, 0.0, lat_cmd)) for v in (speeds if shape else speeds[:1])]
        if policy == "H":
            v, verd = H.shape(h, b0, opts, t, NEED)
            code = verd.code
        else:                                              # S:扫掠里每格都要本拍看见是空
            v, code = 0.0, "unobserved"
            for vv, sw in opts:
                if all(((m & ~b0) & ~free).sum() == 0 for m, _ in sw):
                    v, code = vv, "ok"
                    break
        codes[code] = codes.get(code, 0) + 1
        if v > 0:
            vx, w_ = (0.0, v) if wz else (v, 0.0)
            passes.append((t, pose, vx, w_))
            x, y, yaw = pose
            pose = (x + vx * math.cos(yaw) * dt, y + vx * math.sin(yaw) * dt, yaw + w_ * dt)
        if pose[0] > 10.5:
            break
    w.trace.append((ticks * dt, *w.ipos))
    danger = judge(passes, w.trace, w.low, lat_cmd, w.r_int, w.intruder)
    return {"pass": len(passes), "eval": n + 1, "danger": danger, "x_end": round(pose[0], 2),
            "triggered": w.go, "codes": codes}
