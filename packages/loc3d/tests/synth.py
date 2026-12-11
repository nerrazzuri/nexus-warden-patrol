"""合成地图 / 扫描(构造真值,只给测试用)。

一间 30 × 20 m 的屋子,墙高 3 m,屋里有高低不同、位置不对称的柱子、箱子和一面隔墙(不加隔墙时
屋子中心对称,转 180° 的位置同样像 —— 引擎会如实报歧义);地面 z = 0。
另有一条 4 m 宽、60 m 长的走廊(只有两面平墙,沿向退化)。点按 0.1 m 采样。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

RES_FLOOR = 0.1


def _box(x0, y0, x1, y1, h, step=0.1):
    pts = []
    xs = np.arange(x0, x1 + 1e-9, step)
    ys = np.arange(y0, y1 + 1e-9, step)
    zs = np.arange(0.0, h + 1e-9, step)
    for x in xs:
        for z in zs:
            pts.append((x, y0, z))
            pts.append((x, y1, z))
    for y in ys:
        for z in zs:
            pts.append((x0, y, z))
            pts.append((x1, y, z))
    return pts


def room_world(kind: str = "room") -> tuple[np.ndarray, tuple[float, float, float, float],
                                            list[tuple[float, float, float, float]]]:
    """→ (点, 屋子外框, 实心障碍外框列表)。"""
    if kind == "corridor":
        W, H = 60.0, 4.0
        obst: list[tuple[float, float, float, float]] = []
    else:
        W, H = 30.0, 20.0
        obst = [(4.0, 3.0, 5.0, 4.0), (20.0, 14.0, 22.0, 15.0), (9.0, 12.0, 9.6, 16.5),
                (24.0, 4.0, 24.8, 4.8), (14.0, 7.0, 15.5, 7.5),
                (26.0, 0.0, 26.3, 8.0)]            # 隔墙:破掉屋子的中心对称
    pts: list[tuple[float, float, float]] = []
    for x in np.arange(0, W + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((x, 0.0, z))
            pts.append((x, H, z))
    for y in np.arange(0, H + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((0.0, y, z))
            pts.append((W, y, z))
    hs = [1.2, 2.5, 2.0, 0.8, 1.6, 3.0]
    for (x0, y0, x1, y1), h in zip(obst, hs, strict=False):
        pts += _box(x0, y0, x1, y1, h)
    for x in np.arange(0, W, 0.25):
        for y in np.arange(0, H, 0.25):
            pts.append((x, y, 0.0))
    return np.asarray(pts, float), (0.0, 0.0, W, H), obst


def write_map(d: Path, kind: str = "room") -> tuple[Path, np.ndarray]:
    from nexwar_localizer.frames import Frames
    from nexwar_localizer.slioloc import write_pcd
    d.mkdir(parents=True, exist_ok=True)
    P, (x0, y0, x1, y1), obst = room_world(kind)
    write_pcd(d / "superlio_map.pcd", P.astype(np.float32))
    Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
           sensor_height=0.5).save(d / "frames.json")
    ox, oy = x0 - 1.0, y0 - 1.0
    w = int(round((x1 - x0 + 2.0) / RES_FLOOR))
    h = int(round((y1 - y0 + 2.0) / RES_FLOOR))
    img = np.full((h, w), 205, np.uint8)          # 行 0 = 最上(y 最大)
    for r in range(h):
        y = oy + (h - 1 - r + 0.5) * RES_FLOOR
        for c in range(w):
            x = ox + (c + 0.5) * RES_FLOOR
            inside = x0 < x < x1 and y0 < y < y1
            wall = inside and (min(x - x0, x1 - x, y - y0, y1 - y) < 0.15)
            ob = any(a - 0.1 <= x <= b + 0.1 and c0 - 0.1 <= y <= d0 + 0.1
                     for a, c0, b, d0 in obst)
            if wall or ob:
                img[r, c] = 0
            elif inside:
                img[r, c] = 254
    (d / "floor.pgm").write_bytes(f"P5\n{w} {h}\n255\n".encode() + img.tobytes())
    (d / "floor.yaml").write_text(
        f"image: floor.pgm\nresolution: {RES_FLOOR}\norigin: [{ox}, {oy}, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n", encoding="utf-8")
    (d / "build.json").write_text(json.dumps({"synthetic": kind}), encoding="utf-8")
    return d, P


def scan_at(P: np.ndarray, x: float, y: float, yaw: float, *, rng: int = 0,
            radius: float = 30.0, keep: float = 0.6) -> np.ndarray:
    """从 (x, y, yaw 弧度) 看到的点,雷达系(= 机体系,传感器高 0.5 m),随机抽一部分 + 2 cm 噪声。"""
    g = np.random.default_rng(rng)
    d = P - [x, y, 0.5]
    near = np.hypot(d[:, 0], d[:, 1]) <= radius
    d = d[near]
    d = d[g.random(len(d)) < keep]
    c, s = math.cos(yaw), math.sin(yaw)
    out = np.c_[c * d[:, 0] + s * d[:, 1], -s * d[:, 0] + c * d[:, 1], d[:, 2]]
    return out + g.normal(0, 0.02, out.shape)
