"""同一套三维核对(每个源的候选分别 small_gicp 精配)→ U3 合并 → 分项质量。

精配和合并逐行移植研究线(``p0/run_methods.verify3d``、``p0/evaluate.pool``)。质量**分项**报告,
不合成一个新的可信度:

- 全局歧义:合并解里离最好解 > 2 m / 20° 的对手内点率 / 最好内点率(研究 ``amb``);
- 方向退化:GICP Hessian 平移 x-y 块的特征值 / 内点数(研究 ``degen.py`` 的 ``hmin``,冻结后才加的
  探索指标,只报告)+ 最弱方向(走廊沿向);
- 航向歧义:与最好解同一位置(≤ 1 m)但航向差 > 20° 的解;
- 候选一致性:几个源**各自**的最好解收敛到同一处(≤ 0.5 m / 5°)。多个算法共用一台雷达,
  **不是独立传感器证据**,这里明确标 ``same_sensor``;
- 覆盖:候选周围的地图点数和方向数(地图 / 场景覆盖)。

研究门(内点率 ≥ 0.7、歧义比 ≤ 0.9)只为复现冻结基线,结果单独放在 ``research_gate``,标
``research_only``;不是生产阈值、不签发任何东西。
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from nexwar_loc3d.candidates import SourceRun
from nexwar_loc3d.mapmodel import MapModel, T_xyyaw, pose_err, wrap_deg

RESEARCH_TAU = 0.7
RESEARCH_AMB = 0.9
POOL = ("T1", "T3", "T5")


def verify3d(m: MapModel, Q: np.ndarray, cands: list[np.ndarray]) -> dict[str, Any] | None:
    """候选 4 × 4 初值 → 每个精配 → 按内点率排;最好解、歧义比(研究 verify3d)。"""
    sols = []
    for T0 in cands:
        T, inl, _r = m.refine(Q, T0)
        sols.append((inl, T))
    sols.sort(key=lambda s: -s[0])
    if not sols:
        return None
    b = sols[0]
    alt = [s for s in sols[1:] if pose_err(s[1], b[1])[0] > 2.0 or pose_err(s[1], b[1])[1] > 20.0]
    amb = alt[0][0] / b[0] if alt and b[0] > 0 else None
    return {"inlier": round(b[0], 3), "amb": None if amb is None else round(amb, 3), "T": b[1],
            "best": [round(v, 3) for v in T_xyyaw(b[1])], "n": len(sols),
            "sols": [[round(s[0], 3), *[round(v, 2) for v in T_xyyaw(s[1])]] for s in sols[:12]]}


def pool(rows: dict[str, dict[str, Any]], members: tuple[str, ...] = POOL
         ) -> dict[str, Any] | None:
    """研究 ``evaluate.pool``:各源精配解合在一起,最好 = 内点率最高;歧义比在合并解上算。"""
    ms = [(k, rows[k]) for k in members if k in rows and rows[k].get("best") is not None]
    if not ms:
        return None
    sols = sorted([s for _k, r in ms for s in r.get("sols", [])], key=lambda s: -s[0])
    b = sols[0]
    alt = [s for s in sols[1:]
           if math.hypot(s[1] - b[1], s[2] - b[2]) > 2.0 or abs(wrap_deg(s[3] - b[3])) > 20.0]
    owner = max(ms, key=lambda kr: kr[1]["inlier"])
    return {"sols": sols[:36], "best": b[1:], "inlier": b[0], "owner": owner[0],
            "amb": round(alt[0][0] / b[0], 3) if alt and b[0] > 0 else None,
            "alt": alt[:6]}


def degeneracy(m: MapModel, Q: np.ndarray, T: np.ndarray) -> dict[str, Any]:
    """研究 ``degen.py`` 的 ``hmin`` + 最弱平移方向(只报告;门槛未定)。"""
    import small_gicp
    T2, inl, _r = m.refine(Q, T)
    s, _ = small_gicp.preprocess_points(Q, downsampling_resolution=0.2)
    res = small_gicp.align(m.target, s, m.target_tree, init_T_target_source=T2,
                           registration_type="GICP", max_correspondence_distance=0.3)
    H = np.asarray(res.H)
    n = max(int(res.num_inliers), 1)
    w, V = np.linalg.eigh(H[3:5, 3:5])
    weak = V[:, 0]
    yaw_info = float(H[2, 2]) / n
    return {"hmin": round(float(w[0]) / n, 4), "hmax": round(float(w[1]) / n, 4),
            "weak_dir_deg": round(math.degrees(math.atan2(weak[1], weak[0])) % 180.0, 1),
            "yaw_info": round(yaw_info, 4), "num_inliers": int(res.num_inliers),
            "metric": "small_gicp H[tx,ty] eig / num_inliers @0.3 m",
            "threshold": None, "note": "研究冻结后加的探索指标;门槛未在新 CAL 上定,只报告"}


def heading_rivals(sols: list[list[float]], best: list[float]) -> list[list[float]]:
    """同一位置(≤ 1 m)、航向差 > 20° 的解(航向歧义)。"""
    return [s for s in sols
            if math.hypot(s[1] - best[0], s[2] - best[1]) <= 1.0
            and abs(wrap_deg(s[3] - best[2])) > 20.0]


def consistency(rows: dict[str, dict[str, Any]], best: list[float]) -> dict[str, Any]:
    """各源**自己的**最好解是否收敛到合并最好解(≤ 0.5 m / 5°)。"""
    agree, per = [], {}
    for k, r in rows.items():
        b = r.get("best")
        if b is None:
            per[k] = None
            continue
        d = math.hypot(b[0] - best[0], b[1] - best[1])
        a = abs(wrap_deg(b[2] - best[2]))
        per[k] = {"d_m": round(d, 3), "dyaw_deg": round(a, 2), "inlier": r.get("inlier")}
        if d <= 0.5 and a <= 5.0:
            agree.append(k)
    return {"agreeing_sources": agree, "n_agree": len(agree), "per_source": per,
            "same_sensor": True,
            "note": "几个候选算法共用同一台雷达:一致只说明算法之间一致,不是独立传感器证据"}


def research_gate(inl: float, amb: float | None) -> dict[str, Any]:
    if inl >= RESEARCH_TAU and (amb is None or amb <= RESEARCH_AMB):
        d = "accept"
    elif inl >= RESEARCH_TAU:
        d = "ambiguous"
    else:
        d = "reject"
    return {"decision": d, "tau": RESEARCH_TAU, "amb_max": RESEARCH_AMB, "research_only": True,
            "note": "研究冻结门(ROUTE2 上选、已冻结),只为复现基线;不是生产阈值,不签发运动许可"}


def per_source_rows(m: MapModel, Q: np.ndarray, runs: dict[str, SourceRun]
                    ) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for k, r in runs.items():
        if not r.cands:
            continue
        v = verify3d(m, Q, r.cands)
        if v is None:
            continue
        v.pop("T")
        v["cands"] = [[round(c, 2) for c in T_xyyaw(T)] for T in r.cands[:12]]
        rows[k] = v
    return rows


# ---------------------------------------------------------------- 工程模式(第 3 轮)
def in_window(x: float, y: float, yaw_deg: float, window: Any) -> bool:
    """精配后的位姿是否还在窗口里(位置圆 + 朝向区间,**两样都要**)。"""
    return (math.hypot(x - window.x, y - window.y) <= window.radius_m
            and abs(wrap_deg(yaw_deg - window.yaw_deg)) <= window.yaw_half_deg)


def per_source_rows_eng(m: MapModel, Q: np.ndarray, runs: dict[str, SourceRun], budget: Any,
                        window: Any = None) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """每源精配(每个候选前查截止);局部时精配结果**出了窗口就丢**(记数,不进合并)。

    → (行, 窗口核对统计)。行的格式同 :func:`per_source_rows`(``sols`` 只含窗口内的解)。"""
    rows: dict[str, dict[str, Any]] = {}
    stats: dict[str, Any] = {}
    for k, r in runs.items():
        if not r.cands:
            continue
        sols, out = [], 0
        for T0 in r.cands:
            budget.check(f"精配/{k}")
            T, inl, _r = m.refine(Q, T0)
            x, y, yw = T_xyyaw(T)
            if window is not None and not in_window(x, y, yw, window):
                out += 1
                continue
            sols.append((inl, T))
        stats[k] = {"refined": len(r.cands), "out_of_window": out, "kept": len(sols)}
        if not sols:
            continue
        sols.sort(key=lambda s: -s[0])
        b = sols[0]
        alt = [s for s in sols[1:]
               if pose_err(s[1], b[1])[0] > 2.0 or pose_err(s[1], b[1])[1] > 20.0]
        rows[k] = {"inlier": round(b[0], 3),
                   "amb": round(alt[0][0] / b[0], 3) if alt and b[0] > 0 else None,
                   "best": [round(v, 3) for v in T_xyyaw(b[1])], "n": len(sols),
                   "sols": [[round(s[0], 3), *[round(v, 2) for v in T_xyyaw(s[1])]]
                            for s in sols[:12]],
                   "cands": [[round(c, 2) for c in T_xyyaw(T)] for T in r.cands[:12]]}
    return rows, stats


def prior_seeded(m: MapModel, Q: np.ndarray, window: Any, budget: Any) -> dict[str, Any]:
    """从窗口中心(预测的可信先验)直接精配:**只作诊断**,标来源与依赖,不进合并、不出种子、
    不能拿来证明自己(P3D-B4)。"""
    budget.check("先验精配")
    T, inl, _r = m.refine(Q, m.T_of(window.x, window.y, window.yaw_deg))
    x, y, yw = T_xyyaw(T)
    return {"best": [round(x, 3), round(y, 3), round(yw, 2)], "inlier": round(inl, 3),
            "in_window": in_window(x, y, yw, window), "source": "prior_seeded",
            "depends_on": "window_center(predicted trusted prior)", "used_in_pool": False,
            "evidence": False,
            "note": "从先验出发的精配:和先验不独立,不进合并、不作位置证据、不出种子"}
