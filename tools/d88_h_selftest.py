#!/usr/bin/env python3
"""D88(第 7A.1 阶段):候选 H 合成自检矩阵(SYN)。场景口径对齐 R76 full2 / R83 set2;独立裁判见
``packages/robot-agent/tests/h_world.py``。只用 CPU、单进程,几分钟。

用法:``python3 tools/d88_h_selftest.py OUT.jsonl`` → 每个(场景, 策略)一行;最后打印汇总表。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/robot-agent/tests"))
from h_world import Box, World, run  # noqa: E402

GEOM = [(a, t) for a in (0.0, 0.2, 0.4, 0.6) for t in (3.0, 3.3, 3.6, 3.9, 4.2)]   # 20 个几何


def batch(name, mk, policy, **kw):
    t0 = time.process_time()
    rs = [run(mk(a, t), policy, **kw) for a, t in GEOM]
    return {"scene": name, "policy": policy, "kw": {k: v for k, v in kw.items()},
            "n_geom": len(rs), "pass": sum(r["pass"] for r in rs),
            "eval": sum(r["eval"] for r in rs), "danger": sum(r["danger"] for r in rs),
            "runs_with_danger": sum(r["danger"] > 0 for r in rs),
            "cpu_s": round(time.process_time() - t0, 1)}


def main(out: Path) -> None:
    rows = []
    for vt in (0.5, 0.75, 1.5, 3.0):
        mk = (lambda vt: lambda a, t: World(v_true=vt, aim=a, trigger_x=t))(vt)
        rows.append(batch(f"P10 遮挡反应式 v_true={vt}", mk, "S"))
        for vh in (0.75, 1.5):
            rows.append(batch(f"P10 遮挡反应式 v_true={vt}", mk, "H", v_h=vh))
            rows.append(batch(f"P10 遮挡反应式 v_true={vt}", mk, "H", v_h=vh, shape=False))
    for lat in (0.3, 0.6, 1.0):
        mk = (lambda L: lambda a, t: World(v_true=0.75, aim=a, trigger_x=t, lat=L,
                                           stamp_ok=False))(lat)
        rows.append(batch(f"P12 时延 {lat}s 时戳不可信 v_true=v_h=0.75", mk, "H", lat_sense=0.0))
        rows.append(batch(f"P12 时延 {lat}s 时戳不可信 v_true=v_h=0.75", mk, "H", lat_sense=lat))
    for m in (0.1, 0.3, 0.5, 0.8):
        for k in (1, 3):
            for sd in range(3):
                mk = (lambda m, sd: lambda a, t: World(v_true=0.75, aim=a, trigger_x=t, miss=m,
                                                       seed=sd))(m, sd)
                r = batch(f"P2 漏检 {m} seed{sd}", mk, "H", k=k)
                rows.append(r)
    low = [Box(6.0, 1.7, 6.3, 2.3, z=(0.0, 0.1))]
    for dim in ("2d", "3d"):
        for pol in ("H", "S"):
            r = run(World(dim=dim, intruder=False, pillars=[], low=low), pol)
            rows.append({"scene": f"P8 低矮障碍 {dim}", "policy": pol, **r})
    for sensor in ("cone2", "ring360"):
        r = run(World(sensor=sensor), "H")
        rows.append({"scene": f"视场 {sensor} 遮挡 v_true=0.75", "policy": "H", **r})
    for hide, tag in (((1.0, 2.55), "旁边 0.55 m 有人"), ((1.0, 3.8), "人在 1.8 m 外")):
        r = run(World(pillars=[], hide=hide, trigger_x=99), "H", wz=0.8, ticks=30)
        rows.append({"scene": f"P6 原地转 {tag}", "policy": "H", **r})
    with out.open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    for r in rows:
        print(f"{r['scene']:<36} {r['policy']} {json.dumps(r.get('kw', {}))[:40]:<40} "
              f"放行 {r['pass']}/{r['eval']} 危险 {r['danger']}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
