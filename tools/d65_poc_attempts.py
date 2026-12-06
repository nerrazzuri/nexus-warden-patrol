#!/usr/bin/env python3
"""D65:12-03 POC 每一次定位尝试在真录包上回放 —— 现场生产结论 vs 同一时刻的真 U3 影子(D63)。

输入(都是只读):
- 站点库导出(``site-copy.db``)里 POC 时段的 ``relocalize`` / ``map_activate`` 命令和回执
  (现场生产结论、当时用的图);
- POC 录包(``/front_lidar``、``/odom/mc_odom``)、当天两张图。

每一次尝试:按命令时刻(站点墙钟 = 录包接收钟,差的是站点与机器人的钟差,记下)在录包里找最近一条
里程,取它的**报文头时间**(代理会报的那个),交给**代理里的** ``Shadow3D`` + ``U3Provider``
(D63 分支的提供者,经 ``--d63`` 指定),stage = ``find`` / ``reloc``,outcome = 现场回执。

输出:``attempts.jsonl``(每次尝试:现场结论、U3 结论、T1 原生结论、站定证明、对齐)+ 汇总表。

**限制(如实)**:T1 是研究冻结副本里的生产二维 Matcher(不是 build 39 那一份),输入是激光算的墙层,
现场用的是感知障碍桥的墙层;两者不同,所以 T1 跟现场「贴合度」数字不会一样,只比结论方向。
"""
from __future__ import annotations

import argparse
import asyncio
import bisect
import datetime
import json
import sqlite3
import sys
import time
from pathlib import Path

BAG = Path("/media/liang/E/navbench-wt/bagviews/nav-20261203-145355")
SITE_DB = Path("/home/liang/nexwar-bags/2026-12-03/field-diag/site-export/site-copy.db")
MAPS = Path("/home/liang/nexwar-bags/2026-12-03/field-diag/maps")
PY = "/media/liang/E/navbench-wt/venv-p0/bin/python"


def attempts(db: Path, t0: datetime.datetime, t1: datetime.datetime) -> list[dict]:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    lo, hi = t0.timestamp() * 1000, t1.timestamp() * 1000
    out, cur_map = [], None
    for cid, at, kind, payload, res, why in c.execute(
            "SELECT command_id, issued_at, kind, payload, ack_result, ack_reason FROM commands"
            " WHERE issued_at BETWEEN ? AND ? AND kind IN ('relocalize', 'map_activate')"
            " ORDER BY issued_at", (lo, hi)):
        p = json.loads(payload)
        if kind == "map_activate":
            cur_map = p.get("version")
            out.append({"cid": cid, "at_ms": at, "kind": "map_activate", "map": cur_map,
                        "field": res})
            continue
        out.append({"cid": cid, "at_ms": at, "kind": "find" if p.get("global") else "manual",
                    "map": p.get("map_version"), "field": res, "field_why": (why or "")[:200],
                    "given": [p.get("x"), p.get("y"), p.get("yaw")] if not p.get("global")
                    else None})
    return out


def odom_index(bag: Path) -> list[tuple[int, int]]:
    """(录包接收时间, 报文头时间 ns),按接收时间。直接读 sqlite 的前 12 字节。"""
    db = sorted(bag.glob("*.db3"))[0]
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}["/odom/mc_odom"]
    import struct
    out = []
    for t, raw in con.execute("SELECT timestamp, substr(data, 1, 12) FROM messages"
                              " WHERE topic_id=? ORDER BY timestamp", (tid,)):
        sec, ns = struct.unpack_from("<iI", bytes(raw), 4)
        out.append((int(t), sec * 10**9 + ns))
    return out


async def run(a) -> dict:
    sys.path.insert(0, str(a.d63 / "packages/robot-agent/src"))
    from nexwar_agent import shadow3d as S
    att = attempts(SITE_DB, datetime.datetime(2026, 12, 3, 14, 50),
                   datetime.datetime(2026, 12, 3, 15, 25))
    idx = odom_index(BAG)
    ts = [t for t, _ in idx]
    worker = str(a.d63 / "tools/u3_worker.py")
    rows = []
    for i, x in enumerate(att):
        if x["kind"] == "map_activate":
            rows.append(x)
            continue
        mdir = MAPS / x["map"]
        t_bag = int(x["at_ms"] * 1_000_000)
        k = bisect.bisect_left(ts, t_bag)
        k = min(max(k, 0), len(ts) - 1)
        if k > 0 and abs(ts[k - 1] - t_bag) < abs(ts[k] - t_bag):
            k -= 1
        hdr, gap = idx[k][1], (ts[k] - t_bag) / 1e9
        prov = S.U3Provider([PY, worker], local_s=a.local_s, deadline_s=90.0,
                            hard_timeout_s=120.0)
        sh = S.Shadow3D(prov, a.out / "shadow")
        q = S.ShadowQuery(
            qid=f"poc-{i:02d}", wall_ms=int(x["at_ms"]), mono_s=time.monotonic(),
            map_ref=("main", x["map"]), map_dir=str(mdir), loc_session=None, src_epoch=None,
            src_seq=None, candidate=None, candidate_gen=-1,
            prod_verify_ok=x["field"] == "accepted", prod_verify_why=x.get("field_why", ""),
            prod_ambiguous="两处" in x.get("field_why", ""),
            prod_detail_json="{}", prod_committed=x["field"] == "accepted", prod_verify_s=0.0,
            icp_quality=None, stage="find" if x["kind"] == "find" else "reloc",
            outcome=x["field"] if not x.get("field_why") else x["field_why"][:120],
            attempt_id=x["cid"], bag_id=str(BAG), capture_sensor_ns=hdr, align_err_s=abs(gap),
            map_digest=S.map_digest(str(mdir)))
        t0 = time.monotonic()
        sh.offer(q)
        while sh.stats["written"] < 1 and time.monotonic() - t0 < 180:
            await asyncio.sleep(0.2)
        await sh.close()
        r = json.loads((a.out / "shadow" / "shadow3d.0.jsonl").read_text().splitlines()[-1])
        s = r["shadow"] or {}
        raw = s.get("raw") or {}
        t1 = (raw.get("coverage") or {}).get("T1") or {}
        at = datetime.datetime.fromtimestamp(x["at_ms"] / 1000).strftime("%H:%M:%S")
        row = {**x, "at": at,
               "odom_gap_s": round(gap, 3), "u3": s.get("decision"), "void": s.get("void"),
               "discard": r.get("discard"), "u3_pose": raw.get("pose"),
               "u3_inlier": (raw.get("registration") or {}).get("inlier"),
               "u3_amb": (raw.get("registration") or {}).get("amb"),
               "t1_native_accept": t1.get("native_accept"), "t1_why": t1.get("why"),
               "t1_top": ((raw.get("topk") or {}).get("T1") or [None])[0],
               "prod2d_on_u3": raw.get("prod2d_on_best"), "motion": raw.get("motion"),
               "wall_s": round(time.monotonic() - t0, 1),
               "res": raw.get("resources"), "note": s.get("note")}
        rows.append(row)
        print(json.dumps({k: row.get(k) for k in ("at", "kind", "map", "field", "u3", "void",
                                                  "u3_pose", "u3_inlier", "u3_amb",
                                                  "t1_native_accept", "t1_top", "wall_s")},
                         ensure_ascii=False), flush=True)
    with (a.out / "attempts.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    return {"n": len(rows)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--d63", type=Path, default=Path("/home/liang/Projects/D1_Max/wt-d63"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--local-s", type=float, default=1.0)
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)
    asyncio.run(run(a))
    return 0


if __name__ == "__main__":
    sys.exit(main())
