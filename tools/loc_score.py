#!/usr/bin/env python3
"""实验 A(详细设计 V0.2.1 §11;评审 ``docs/定位回放基线报告-v2-评审意见.md`` §4):
固定位姿打分,最小工具。

同一份地图、同一窗口的扫描、同一外参,**不做配准**,直接调生产代码打分:

- 三维:``slioloc.MapFit.score``(雷达在地图里的位姿;点不够回 None = **不适用**,不是 0 分);
- 二维:生产的墙体切片 ``obstacles.wall_cells``(离地高度用生产的 ``fit_ground`` 估)→ 线上那条
  ``obsbridge.Wall`` 报文的解码 → ``globalloc.Matcher.fit``(只按给的位姿打分,不优化位姿);再按
  runtime 的 ``GlobalLoc.check`` 同样的规则(``TRUST_FIT`` / ``judge``)记下线上核对会怎么判;
- A02 全局候选 Recall@K:``Matcher.search`` 的候选里真实位置排第几(独立于 A01 的分数)。

位姿扰动在地图平面系里做:绕狗身中心转 yaw、平移 x/y、z 只动三维(二维没有高度维,记不适用)。
三维、二维用的是同一个刚体扰动(工具自测:扰动后的雷达位姿换回平面,等于扰动后的平面位姿)。

只记原始数:分数、有效点数、适用性、位姿、真值来源。**不判通过**:没有独立真值时只是敏感性分析,
不做 FAR / FRR;已知错的初值不自动当「最终错位姿」。

命令(录包抽帧要 ROS 环境;打分不要)::

    tools/loc_score.py extract --bag BAG --at T --window 1.0 --out DIR
    tools/loc_score.py measure --prior DIR --scan a.npy b.npy --pose2d x,y,yaw
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

GRID = {"xy_m": [0.5, 1.0, 3.0], "yaw_deg": [2.0, 5.0, 10.0, 30.0], "z_m": [0.2, 0.5]}
KS = (1, 3, 5)


def _rz(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def perturb(fr: Any, p: Sequence[float], q: Sequence[float], dx: float, dy: float,
            dyaw: float, dz: float = 0.0) -> tuple[list[float], tuple[float, ...],
                                                  tuple[float, float, float]]:
    """雷达位姿 ``(p, q)``(地图三维系)做一个地图平面里的刚体扰动
    → (新 p, 新 q, 新的狗身平面位姿)。"""
    from nexwar_localizer.frames import mat_to_quat, quat_to_mat
    x, y, yaw = fr.to_map2d(p, q)
    L = np.array(fr.level_matrix(), dtype=float)
    c = np.array([x, y, 0.0])
    pl = L @ np.asarray(p, dtype=float)
    pl2 = _rz(dyaw) @ (pl - c) + c + np.array([dx, dy, dz])
    R2 = L.T @ _rz(dyaw) @ L @ np.array(quat_to_mat(q), dtype=float)
    q2 = mat_to_quat(tuple(tuple(float(v) for v in row) for row in R2))
    return [float(v) for v in L.T @ pl2], tuple(q2), (x + dx, y + dy, _wrap(yaw + dyaw))


def ground_height(fr: Any, scans: Sequence[np.ndarray]) -> float | None:
    """生产的地面拟合(``obstacles.fit_ground``)逐帧估雷达离地高度,取中位数。"""
    from nexwar_localizer.obstacles import Mount, fit_ground
    m = Mount.from_frames(fr)
    hs = [g[1] for g in (fit_ground(m.to_base(s)) for s in scans) if g is not None]
    return statistics.median(hs) if hs else None


def wall_points(fr: Any, scans: Sequence[np.ndarray], height: float) -> list[tuple[float, float]]:
    """生产的墙体切片,攒一个窗口(线上 1 s 一条),经线上那条报文的编码 / 解码 → 狗身系的点。"""
    from nexwar_localizer.obstacles import WALL_RES, WALL_SIZE, Mount, wall_cells

    from nexwar_contract.obsbridge import Wall
    m = Mount.from_frames(fr)
    cells = None
    for s in scans:
        c = wall_cells(m.to_base(s), height)
        cells = c if cells is None else cells | c
    assert cells is not None
    bits = base64.b64encode(np.packbits(cells).tobytes()).decode("ascii")
    return Wall(seq=1, res=WALL_RES, size=WALL_SIZE, bits=bits, frames=len(scans)).points()


def valid_3d(scan: np.ndarray, q: Sequence[float]) -> int:
    """按 ``MapFit.score`` 的筛法(量程、去地面)复算有效点数,只用于记录;分数本身直接调生产函数。"""
    from nexwar_localizer import slioloc as L
    from nexwar_localizer import superlio as S
    from nexwar_localizer.frames import quat_to_mat
    a = np.asarray(scan, dtype=np.float64).reshape(-1, 3)
    a = a[np.isfinite(a).all(axis=1)]
    r2 = (a * a).sum(axis=1)
    a = a[(r2 >= S.RANGE_MIN_M ** 2) & (r2 <= S.RANGE_MAX_M ** 2)]
    rot = np.array(quat_to_mat(q), dtype=np.float64)
    z = a @ rot[2]
    return int((z > -L.FIT_FLOOR_BELOW_M).sum())


def _offsets(grid: dict[str, Sequence[float]]) -> list[tuple[str, float, float, float, float]]:
    out = [("truth", 0.0, 0.0, 0.0, 0.0)]
    for d in grid.get("xy_m", []):
        for name, dx, dy in (("x", d, 0.0), ("x", -d, 0.0), ("y", 0.0, d), ("y", 0.0, -d)):
            out.append((name, dx, dy, 0.0, 0.0))
    for d in grid.get("yaw_deg", []):
        out += [("yaw", 0.0, 0.0, math.radians(s * d), 0.0) for s in (1, -1)]
    for d in grid.get("z_m", []):
        out += [("z", 0.0, 0.0, 0.0, s * d) for s in (1, -1)]
    return out


def measure(prior: Path, scans: Sequence[np.ndarray], *, map2d: Path | None = None,
            pose_lidar: tuple[Sequence[float], Sequence[float]] | None = None,
            pose2d: Sequence[float] | None = None, lidar_height_m: float | None = None,
            similar: Sequence[Sequence[float]] = (), grid: dict[str, Any] | None = None,
            recall: bool = True) -> dict[str, Any]:
    """一个样本:``scans`` 是同一窗口里前雷达的几帧(雷达系 ``(N, 3)``),三维用最后一帧(线上每次打分
    也是一帧),二维用整个窗口。``pose_lidar`` 优先;只给 ``pose2d`` 时
    按建图高度、站正了换算(记下来)。"""
    from nexwar_localizer import slioloc as L
    from nexwar_localizer.backend import FRAMES_FILE
    from nexwar_localizer.frames import Frames

    from nexwar_agent import globalloc as G

    fr = Frames.load(prior / FRAMES_FILE)
    fit3 = L.MapFit(L.read_pcd(prior / L.MAP_FILE))
    matcher = G.Matcher.from_dir(map2d or prior)
    if pose_lidar is not None:
        p, q = list(pose_lidar[0]), tuple(pose_lidar[1])
        pose_from = "pose_lidar"
    elif pose2d is not None:
        p, q = fr.to_mola(*pose2d)
        pose_from = "pose2d(按建图平均高度、站正换算三维)"
    else:
        raise ValueError("要给 pose_lidar 或 pose2d")
    h = ground_height(fr, scans)
    h_from = "fit_ground"
    if h is None and lidar_height_m is not None:
        h, h_from = float(lidar_height_m), "清单给的 lidar_height_m"
    pts = wall_points(fr, scans, h) if h is not None else []
    n2 = len(matcher._clean(pts)) if pts else 0
    ok2 = h is not None and n2 >= G.MIN_POINTS
    why2 = "" if ok2 else ("估不出雷达离地高度" if h is None else f"墙体点 {n2} < {G.MIN_POINTS}")
    cands: list[Any] | None = None
    cand_err = ""
    if ok2:
        try:
            cands = matcher.search(pts)
        except G.GlobalLocError as e:
            cand_err = str(e)
    scan3 = scans[-1]
    base = fr.to_map2d(p, q)
    rows = []
    poses = [(k, *perturb(fr, p, q, dx, dy, dw, dz), (dx, dy, dw, dz))
             for k, dx, dy, dw, dz in _offsets(grid or GRID)]
    for i, s in enumerate(similar):                          # 相似结构:给的是狗身平面位姿
        sp, sq = fr.to_mola(*s)
        poses.append((f"similar-{i + 1}", list(sp), tuple(sq), tuple(s), None))
    for kind, p2, q2, b2, d in poses:
        s3 = fit3.score(scan3, p2, q2)
        s2 = verdict = None
        if ok2 and kind != "z":
            s2 = matcher.fit(pts, b2)
            if s2 >= G.TRUST_FIT:
                verdict = {"ok": True, "reason": ""}
            elif cands is not None:
                v = G.judge(s2, b2, cands)
                verdict = {"ok": v.ok, "reason": v.reason,
                           "reloc": None if v.reloc is None else v.reloc.to_wire()}
        rows.append({"kind": kind, "delta": d, "pose2d": list(b2), "pose_lidar": [p2, list(q2)],
                     "score3d": s3, "applicable3d": s3 is not None,
                     "valid3d": valid_3d(scan3, q2), "score2d": s2,
                     "applicable2d": s2 is not None,
                     "why_not2d": "" if s2 is not None else ("二维没有高度维" if kind == "z"
                                                             else why2),
                     "runtime_2d_verdict": verdict})
    out: dict[str, Any] = {
        "pose_from": pose_from, "truth_pose2d": list(base), "lidar_height_m": h,
        "lidar_height_from": h_from if h is not None else None, "wall_points": n2,
        "scan_frames": len(scans), "scan_points_3d": int(len(scan3)),
        "constants": {"TRUST_FIT": G.TRUST_FIT, "REFINE_FIT": G.REFINE_FIT,
                      "SOFT_FIT": G.SOFT_FIT, "MIN_FIT": G.MIN_FIT, "MIN_POINTS": G.MIN_POINTS,
                      "FIT_MIN_POINTS": L.FIT_MIN_POINTS},
        "rows": rows}
    if recall:
        out["recall"] = recall_at_k(cands, base, why2 or cand_err)
    return out


def recall_at_k(cands: Sequence[Any] | None, truth: Sequence[float], why: str = ""
                ) -> dict[str, Any]:
    """真实位置在候选里排第几(离真值 ≤ ``NMS_M`` 且朝向差 ≤ ``NMS_DEG`` 算找到)。"""
    from nexwar_agent import globalloc as G
    if cands is None:
        return {"applicable": False, "why": why, "rank": None}
    rank = None
    for i, c in enumerate(cands):
        if math.hypot(c.x - truth[0], c.y - truth[1]) <= G.NMS_M \
                and abs(_wrap(c.yaw - truth[2])) <= math.radians(G.NMS_DEG):
            rank = i + 1
            break
    return {"applicable": True, "rank": rank, "candidates": [c.to_wire() for c in cands],
            **{f"hit@{k}": rank is not None and rank <= k for k in KS}}


# ------------------------------------------------------------ 命令行

def extract(argv: Sequence[str]) -> int:
    """录包里 ``[at, at + window]`` 的前雷达帧存成 ``.npy``(雷达系 xyz),打印 sha256 给清单用。"""
    import hashlib

    from nexwar_localizer import superlio as S
    from nexwar_localizer.backend import cloud_xyz
    a = argparse.ArgumentParser(prog="loc_score extract")
    a.add_argument("--bag", type=Path, required=True)
    a.add_argument("--at", type=float, required=True, help="录包时刻(报文头,秒)")
    a.add_argument("--window", type=float, default=1.0)
    a.add_argument("--topic", default=S.LIDAR_TOPIC)
    a.add_argument("--out", type=Path, required=True)
    o = a.parse_args(argv)
    o.out.mkdir(parents=True, exist_ok=False)
    got = []
    for t, msg in S.bag_clouds(o.bag, o.topic):
        if t < o.at:
            continue
        if t > o.at + o.window:
            break
        f = o.out / f"{t:.3f}.npy"
        np.save(f, np.asarray(cloud_xyz(msg), dtype=np.float32))
        got.append({"file": f.name, "t": t,
                    "sha256": hashlib.sha256(f.read_bytes()).hexdigest()})
    print(json.dumps({"bag": str(o.bag), "frames": got}, ensure_ascii=False, indent=1))
    return 0 if got else 1


def _cli_measure(argv: Sequence[str]) -> int:
    a = argparse.ArgumentParser(prog="loc_score measure")
    a.add_argument("--prior", type=Path, required=True)
    a.add_argument("--map2d", type=Path, default=None)
    a.add_argument("--scan", type=Path, nargs="+", required=True)
    a.add_argument("--pose2d", default=None, help="x,y,yaw(地图平面,狗身中心)")
    a.add_argument("--lidar-height", type=float, default=None)
    o = a.parse_args(argv)
    pose2d = [float(v) for v in o.pose2d.split(",")] if o.pose2d else None
    res = measure(o.prior, [np.load(f) for f in o.scan], map2d=o.map2d, pose2d=pose2d,
                  lidar_height_m=o.lidar_height)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmds = {"extract": extract, "measure": _cli_measure}
    if not argv or argv[0] not in cmds:
        print(__doc__)
        return 2
    return cmds[argv[0]](argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
