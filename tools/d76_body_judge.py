#!/usr/bin/env python3
"""D76 独立车体裁判:在 D61 任务裁判(``sf10_task_judge.py``,只取它的任务骨架 ``legal_segments``)
之上,把「中心点」换成**整个车体矩形**(0.93×0.48 m,PROVISIONAL;不加误差 / 余量 = 真值几何),
报告两种口径 × 有 / 无起步区豁免的「出走廊最远距离」;``body_after_start`` =
中心第一次离开起步圆以后的车体最远出界(把起步动作单独分开)。只读台架记录,不 import 被测代码。

用法:d76_body_judge.py --judge <sf10_task_judge.py> <cl.json>...
"""
from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import math
from pathlib import Path

L, W = 0.93, 0.48
CORR, START = 0.75, 1.5


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge", required=True)
    ap.add_argument("cl", nargs="+")
    a = ap.parse_args(argv)
    spec = importlib.util.spec_from_file_location("sf10j", a.judge)
    J = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(J)
    body = [(-L / 2 + i * L / 18, -W / 2 + j * W / 8) for i in range(19) for j in range(9)]
    rows = []
    for cl in map(Path, a.cl):
        sc = json.loads(cl.with_suffix(".scenarios.json").read_text())
        scs = {s["name"]: s for s in (sc if isinstance(sc, list) else sc.get("scenarios", []))}
        ticks = json.load(gzip.open(cl.with_suffix(".ticks.json.gz")))
        for r in json.loads(cl.read_text())["results"]:
            task = scs[r["scenario"]]
            segs = J.legal_segments(task)
            if segs is None or r.get("outcome") == "refused":
                continue
            sx, sy = task["start"][:2]
            track = [t["p"] for t in ticks.get(f"{r['scenario']}#{r['seed']}", []) if t.get("p")]

            def out(x, y, zone):
                if zone and math.hypot(x - sx, y - sy) <= START:
                    return 0.0
                return min(J._seg((x, y), p, q)[0] for p, q in segs) - CORR
            m = {"center_zone": 0.0, "center_nozone": 0.0, "body_zone": 0.0, "body_nozone": 0.0,
                 "body_after_start": 0.0}
            k0 = next((i for i, (x, y, _) in enumerate(track)
                       if math.hypot(x - sx, y - sy) > START), len(track))
            for i, (x, y, th) in enumerate(track):
                if i >= k0:
                    c, s = math.cos(th), math.sin(th)
                    m["body_after_start"] = max(m["body_after_start"], max(
                        out(x + c * bx - s * by, y + s * bx + c * by, False) for bx, by in body))
                for z in (True, False):
                    k = "zone" if z else "nozone"
                    m["center_" + k] = max(m["center_" + k], out(x, y, z))
                    c, s = math.cos(th), math.sin(th)
                    m["body_" + k] = max(m["body_" + k], max(
                        out(x + c * bx - s * by, y + s * bx + c * by, z) for bx, by in body))
            row = {"run": str(cl.parent.name) + ":" + r["scenario"] + "#" + str(r["seed"]),
                   "outcome": r["outcome"], **{k: round(max(0.0, v), 3) for k, v in m.items()}}
            rows.append(row)
            print(json.dumps(row, ensure_ascii=False))
    return rows


if __name__ == "__main__":
    main()
