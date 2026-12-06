#!/usr/bin/env python3
"""D61 独立任务裁判(SF10 路网语义)。

只看两样东西:**任务定义**(场景里的路网 / 走廊宽度 / 必经点 / 终点)和**实际执行轨迹**
(台架逐拍位姿 ``cl.ticks.json.gz``)。不读被测代码自报的 ``route_events``,也不 import 被测的
``route_task`` / ``route_check`` / ``routenet`` —— 几何在这里独立写一遍。

任务语义(第 6 阶段 D61 定义,宽度是 PROVISIONAL,不是 D1 Max 标定):

- 有路网的任务:合法区域 = 每条路网连线两侧 ``corridor_m`` 的走廊
  ∪ 起点到路网最近点的「上路段」走廊 ∪ 路网最近点到终点的「下路段」走廊
  ∪ 起点、终点各一个半径 ``corridor_m`` 的圆 ∪ 起点周围半径 ``start_zone_m`` 的起步区
  (盲带先直走看清再倒回、原地转;所有者待定)。
  在走廊里绕障碍 = 合法绕行;出了走廊 = 违规(要新的任务授权)。
- 必经点(``must_pass``,[x, y, 半径]):按顺序都要经过;漏一个 = 违规。
- 没有路网的任务:只核必经点和终点。

用法::

    sf10_task_judge.py <cl.json> [--corridor 0.75] [--tol 0.10]

输出每次运行一行 JSON:out_max_m(离合法区域最远)、out_s(在区域外的秒数)、missed(漏掉的
必经点)、order_ok、reached、verdict(``ok`` / ``violation`` / ``fail_safe`` / ``not_reached``)。
``fail_safe`` = 没到终点、但也没越界没跳点(安全失败,不算违规)。
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from pathlib import Path

TICK_S = 0.1
CORRIDOR_M = 0.75        # PROVISIONAL:走廊半宽
START_ZONE_M = 1.5       # PROVISIONAL:起步区半径(起步看清 / 原地转合法)
TOL_M = 0.10             # 位姿噪声容差
GOAL_R = 0.5             # 到终点的判定半径(跟台架一致量级)


def _seg(p, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 < 1e-12:
        return math.hypot(p[0] - ax, p[1] - ay), (ax, ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    q = (ax + t * dx, ay + t * dy)
    return math.hypot(p[0] - q[0], p[1] - q[1]), q


def legal_segments(task):
    """合法区域的骨架(线段列表);每段两侧 corridor 宽都合法。"""
    net = task.get("route_net")
    start = tuple(task["start"][:2])
    goal = tuple(task["goal"][:2])
    if not net:
        return None
    pos = {n["id"]: (float(n["x"]), float(n["y"])) for n in net["nodes"]}
    edges = [(pos[a], pos[b]) for a, b in net["edges"]]
    segs = list(edges)
    for p in (start, goal):
        best = min((_seg(p, a, b) for a, b in edges), key=lambda r: r[0])
        segs.append((p, best[1]))
    segs.append((start, start))
    segs.append((goal, goal))
    return segs


def judge(task, track, corridor=CORRIDOR_M, tol=TOL_M, start_zone=START_ZONE_M):
    segs = legal_segments(task)
    out_max, out_n = 0.0, 0
    sx, sy = task["start"][:2]
    if segs is not None:
        for x, y, *_ in track:
            if math.hypot(x - sx, y - sy) <= start_zone:
                continue
            d = min(_seg((x, y), a, b)[0] for a, b in segs) - corridor
            if d > tol:
                out_n += 1
                out_max = max(out_max, d)
    mp = task.get("must_pass") or []
    first_hit = []
    missed = []
    for k, (mx, my, r) in enumerate(mp):
        hit = next((i for i, p in enumerate(track) if math.hypot(p[0] - mx, p[1] - my) <= r), None)
        first_hit.append(hit)
        if hit is None:
            missed.append(k)
    hits = [h for h in first_hit if h is not None]
    order_ok = hits == sorted(hits)
    gx, gy = task["goal"][:2]
    reached = bool(track) and math.hypot(track[-1][0] - gx, track[-1][1] - gy) <= GOAL_R
    violation = out_n > 0 or (reached and missed) or not order_ok
    if violation:
        verdict = "violation"
    elif reached:
        verdict = "ok"
    else:
        verdict = "fail_safe"
    return {"out_max_m": round(out_max, 3), "out_s": round(out_n * TICK_S, 1),
            "missed": missed, "order_ok": order_ok, "reached": reached, "verdict": verdict}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cl")
    ap.add_argument("--corridor", type=float, default=CORRIDOR_M)
    ap.add_argument("--tol", type=float, default=TOL_M)
    ap.add_argument("--start-zone", type=float, default=START_ZONE_M)
    a = ap.parse_args(argv)
    cl = Path(a.cl)
    sc = json.loads(cl.with_suffix(".scenarios.json").read_text())
    scs = {s["name"]: s for s in (sc if isinstance(sc, list) else sc.get("scenarios", []))}
    ticks = json.load(gzip.open(cl.with_suffix(".ticks.json.gz")))
    res = json.loads(cl.read_text())
    rows = res if isinstance(res, list) else res.get("results", [])
    out = []
    for r in rows:
        key = f"{r['scenario']}#{r['seed']}"
        tk = ticks.get(key) or []
        track = [t["p"] for t in tk if t.get("p")]
        task = dict(scs[r["scenario"]])
        if r.get("outcome") == "refused":
            j = {"verdict": "fail_safe", "refused": True}
        else:
            j = judge(task, track, a.corridor, a.tol, a.start_zone)
        j.update(run=key, bench_outcome=r.get("outcome"))
        out.append(j)
        print(json.dumps(j, ensure_ascii=False))
    return out


if __name__ == "__main__":
    sys.exit(0 if main() is not None else 1)
