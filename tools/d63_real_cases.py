#!/usr/bin/env python3
"""D63 真实数据验收:用**代理里的** :class:`nexwar_agent.shadow3d.U3Provider` + ``Shadow3D`` 驱动
真 U3 计算进程,在冻结录包 / 地图上跑六种情况,原样写影子记录和一份汇总。

情况(每种的请求都按代理的做法给**里程报文头时间**,计算进程在录包里精确对上):

- ``success``:站定、对的图
- ``wrong_map``:站定、另一处的图(摘要按那张图算,对得上 —— 测「真跑但图不对」)
- ``unaligned``:报文头时间在录包里没有那一条 → 对不上(``unaligned``,不算)
- 「无种子」(三源都没候选):真数据上没找到自然样本,只有代码路径,见文档
- ``moving``:机器人在走的时刻
- ``timeout``:软截止 0.5 s(停在阶段边界)、另一条硬超时 2 s(杀进程组)
- ``map_change``:请求里的地图摘要是旧的(图换过了)、以及算的时候换会话(结果作废)

用法::

    PYTHONPATH=<wt>/packages/robot-agent/src python3 tools/d63_real_cases.py --out <dir>
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import os
import sys
import time
from pathlib import Path

from nexwar_agent import shadow3d as S

HERE = Path(__file__).resolve().parent
PY = os.environ.get("U3_PY", "/media/liang/E/navbench-wt/venv-p0/bin/python")
BAG = "/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512/lidar"
MAP = "/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3"
#: 另一处(广场,不是商场)的图;1120 那张建的也是商场,不算错图
WRONG = "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2"
#: ROUTE2 站定查询 q1 / q3(研究线 make_queries_static 选的)的录包时间
STILL_BAG_NS = (1793862334215000000, 1793862398415000000)


def header_at(bag_ns: int) -> int:
    """录包时间 → 那一刻最近一条里程的**报文头**时间(代理看到的就是它)。跟计算进程同一份索引。"""
    sys.path.insert(0, str(HERE))
    import importlib
    w = importlib.import_module("u3_worker")
    idx = w.odom_header_index(BAG)
    return min(idx, key=lambda hb: abs(hb[1] - bag_ns))[0]


def moving_bag_ns() -> int:
    """录包里找一段一直在走的时刻(1 s 里程位移 > 0.3 m)。"""
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    od = []
    with AnyReader([Path(BAG)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cs = [c for c in rd.connections if c.topic == "/odom/mc_odom"]
        for c, t, raw in rd.messages(connections=cs):
            p = rd.deserialize(raw, c.msgtype).pose.pose.position
            od.append((int(t), p.x, p.y))
    j = 0
    for i in range(len(od)):
        while od[i][0] - od[j][0] > 1_000_000_000:
            j += 1
        if od[i][0] - od[j][0] > 900_000_000 and \
                ((od[i][1] - od[j][1]) ** 2 + (od[i][2] - od[j][2]) ** 2) ** 0.5 > 0.3:
            return od[i][0]
    raise SystemExit("录包里没有在走的一段")


def q(qid: str, hdr: int, map_dir: str, digest: str, **kw) -> S.ShadowQuery:
    base = S.ShadowQuery(
        qid=qid, wall_ms=int(time.time() * 1000), mono_s=time.monotonic(), map_ref=("mall3", "1"),
        map_dir=map_dir, loc_session=1, src_epoch="replay", src_seq=None, candidate=None,
        candidate_gen=-1, prod_verify_ok=False, prod_verify_why="", prod_ambiguous=False,
        prod_detail_json="{}", prod_committed=False, prod_verify_s=0.0, icp_quality=None,
        stage="find", outcome="replay", attempt_id=qid, bag_id=BAG, capture_sensor_ns=hdr,
        align_err_s=0.0, map_digest=digest)
    return dataclasses.replace(base, **kw)


async def run(out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    d_ok, d_wrong = S.map_digest(MAP), S.map_digest(WRONG)
    h_still = [header_at(b) for b in STILL_BAG_NS]
    h_move = header_at(moving_bag_ns())
    cases = [
        ("success", h_still[0], MAP, d_ok, {}),
        ("success_q3", h_still[1], MAP, d_ok, {}),
        ("wrong_map", h_still[0], WRONG, d_wrong, {}),
        ("unaligned", h_still[0] + 500_000_000 + 1, MAP, d_ok, {}),
        ("moving", h_move, MAP, d_ok, {}),
        ("timeout_soft", h_still[0], MAP, d_ok, {"deadline_s": 0.5}),
        ("timeout_hard", h_still[0], MAP, d_ok, {"hard_timeout_s": 2.0}),
        ("map_change", h_still[0], MAP, "0" * 64, {}),
    ]
    summary = {"bag": BAG, "map": MAP, "wrong_map": WRONG, "map_digest": d_ok,
               "cases": {}, "worker": str(HERE / "u3_worker.py"), "py": PY}
    for name, hdr, mdir, dig, kw in cases:
        prov = S.U3Provider([PY, str(HERE / "u3_worker.py")],
                            deadline_s=kw.get("deadline_s", 45.0),
                            hard_timeout_s=kw.get("hard_timeout_s", 60.0),
                            )
        sh = S.Shadow3D(prov, out / name)
        t0 = time.monotonic()
        sh.offer(q(name, hdr, mdir, dig))
        while sh.stats["written"] < 1:
            await asyncio.sleep(0.2)
        await sh.close()
        rows = [json.loads(x) for x in (out / name / "shadow3d.0.jsonl").read_text().splitlines()]
        r = rows[-1]
        s = r["shadow"] or {}
        raw = s.get("raw") or {}
        summary["cases"][name] = {
            "decision": s.get("decision"), "void": s.get("void"), "discard": r["discard"],
            "note": s.get("note"), "pose": s.get("pose"),
            "inlier": (s.get("registration") or {}).get("inlier"),
            "amb": (s.get("registration") or {}).get("amb"),
            "capture": raw.get("capture"), "motion": raw.get("motion"),
            "timing": raw.get("timing"), "resources": raw.get("resources"),
            "wall_s": round(time.monotonic() - t0, 2), "provider_stats": prov.stats}
        print(name, json.dumps(summary["cases"][name], ensure_ascii=False)[:400], flush=True)
    # 算的时候换了会话:结果作废(不进对照)
    prov = S.U3Provider([PY, str(HERE / "u3_worker.py")])
    sh = S.Shadow3D(prov, out / "superseded")
    sh.offer(q("superseded", h_still[0], MAP, d_ok))
    await asyncio.sleep(0.5)
    sh._latest = (("mall3", "2"), 2)               # 换图 + 换会话(代理里由下一次 offer 带进来)
    while sh.stats["written"] < 1:
        await asyncio.sleep(0.2)
    await sh.close()
    r = json.loads((out / "superseded" / "shadow3d.0.jsonl").read_text().splitlines()[-1])
    summary["cases"]["map_change_superseded"] = {"decision": r["shadow"]["decision"],
                                                 "discard": r["discard"], "agree": r["agree"]}
    print("superseded", summary["cases"]["map_change_superseded"], flush=True)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    asyncio.run(run(a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
