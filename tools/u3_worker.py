#!/usr/bin/env python3
"""D63 真 U3 影子提供者的计算进程(离线回放机上跑;研究用,不进生产判定)。

**不另发明算法**:原样 import 研究线冻结导出(``U3_FROZEN``,默认
``/media/liang/E/navbench-wt/d63-frozen-6e456d62``,研究分支 ``6e456d62`` 的 ``git archive``)里的
``research/navbench/p0``:候选源 T1(生产二维 Matcher)、T3(2.5D 高程,研究代理)、T5(3D-BBS);每个
源的候选都过同一套 small_gicp 精配(``run_methods.verify3d``),再按 ``evaluate.pool`` 合成 U3,
按研究冻结门(内点率 ≥ ``evaluate.FROZEN_TAU`` 0.7、歧义比 ≤ ``evaluate.AMB`` 0.9)给研究结论。
另外把 U3 最好的那个位姿过一遍研究副本里的生产二维核对(``Prod2D.verify``),原样记下。

查询 = 录包里 ``[t - local_s, t]`` 的 ``/front_lidar``(站定 1–3 s 局部图;站定由**同一窗口里的里程**
证明,里程缺 / 有断档 / 动了 → 作废,不算)。不动的时候不做运动补偿(单位变换),跟研究线
``make_queries_static`` 的「L」同一做法(那边用 KISS 里程补偿)。

协议:stdin 每行一个 JSON 请求,stdout 每行一个 JSON 结果(只写结果行;诊断写 stderr)。一个进程
一次只算一个;取消 / 硬超时由调用方杀进程组。请求字段见 :func:`handle`。

运行:``U3_FROZEN=... /media/liang/E/navbench-wt/venv-p0/bin/python tools/u3_worker.py``
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import resource
import sys
import time
from pathlib import Path

FROZEN = Path(os.environ.get("U3_FROZEN", "/media/liang/E/navbench-wt/d63-frozen-6e456d62"))
P0 = FROZEN / "research" / "navbench" / "p0"
sys.path.insert(0, str(P0))

import numpy as np  # noqa: E402

SCHEMA = "u3-shadow/1"
#: 跟 nexwar_agent.shadow3d.MANIFEST_FILES 同一份(测试核对两边一致)
MANIFEST_FILES = ("superlio_map.pcd", "floor.pgm", "floor.yaml", "frames.json", "build.json")
CACHE = Path(os.environ.get("U3_CACHE", "/media/liang/E/navbench-wt/d63-cache"))
POOL = ("T1", "T3", "T5")
ODOM_TOPIC = "/odom/mc_odom"


def manifest_digest(map_dir: str) -> str:
    """清单摘要:各文件 (名, sha256, 字节) 按名排序 → JSON → sha256;不在的记 missing。"""
    rows = []
    for name in sorted(MANIFEST_FILES):
        p = Path(map_dir) / name
        try:
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            rows.append([name, h, p.stat().st_size])
        except OSError:
            rows.append([name, "missing", 0])
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def frozen_identity() -> dict:
    def rd(n: str) -> str:
        try:
            return (FROZEN / n).read_text().strip()
        except OSError:
            return "?"
    libs = {}
    for name in ("numpy", "scipy", "small_gicp", "rosbags"):
        m = sys.modules.get(name)
        if m is not None:
            libs[name] = [getattr(m, "__version__", "?"), str(getattr(m, "__file__", ""))]
    return {"commit": rd("FROZEN.commit"), "py_sha": rd("FROZEN.sha"), "dir": str(FROZEN),
            "python": sys.executable, "libs": libs,
            "threads": {k: os.environ.get(k) for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS")}}


class _Maps:
    """按 (目录, 摘要) 缓存:研究地图、生产二维、高程、BBS 地图文件。"""

    def __init__(self) -> None:
        self.key = None
        self.val = None

    def get(self, map_dir: str, digest: str):
        if self.key == (map_dir, digest):
            return self.val
        import common as C
        import run_methods as RM
        from prod2d import Prod2D
        t0 = time.time()
        m = C.Map(Path(map_dir))
        p2 = Prod2D(Path(map_dir))
        el = RM.Elev(m)
        out = CACHE / digest[:16]
        out.mkdir(parents=True, exist_ok=True)
        self.key, self.val = (map_dir, digest), (m, p2, el, out, round(time.time() - t0, 2))
        return self.val


MAPS = _Maps()


def _odom(bag: str, t0: int, t1: int) -> list[tuple[int, float, float, float]]:
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    out = []
    with AnyReader([Path(bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cs = [c for c in rd.connections if c.topic == ODOM_TOPIC]
        for c, t, raw in rd.messages(connections=cs, start=t0, stop=t1 + 1):
            m = rd.deserialize(raw, c.msgtype)
            p, q = m.pose.pose.position, m.pose.pose.orientation
            yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
            out.append((int(t), float(p.x), float(p.y), yaw))
    return out


_HDR: dict[str, list[tuple[int, int]]] = {}


def odom_header_index(bag: str) -> list[tuple[int, int]]:
    """录包里每条里程的 (报文头时间, 录包时间),按报文头排序;每个录包算一次。"""
    if bag not in _HDR:
        from rosbags.highlevel import AnyReader
        from rosbags.typesys import Stores, get_typestore
        out = []
        with AnyReader([Path(bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
            cs = [c for c in rd.connections if c.topic == ODOM_TOPIC]
            for c, t, raw in rd.messages(connections=cs):
                h = rd.deserialize(raw, c.msgtype).header.stamp
                out.append((h.sec * 10**9 + h.nanosec, int(t)))
        out.sort()
        _HDR[bag] = out
    return _HDR[bag]


def align_header(bag: str, hdr_ns: int, tol_ns: int = 2_000_000) -> tuple[int | None, str]:
    """代理报的是里程**报文头**时间(机器人自己的钟,可能跟录包钟差几个月):在录包里找报文头
    = 它的那一条,回它的录包时间。找不到 / 不唯一 → (None, 原因):不能精确关联。"""
    import bisect
    idx = odom_header_index(bag)
    i = bisect.bisect_left(idx, (hdr_ns - tol_ns, -1))
    hits = []
    while i < len(idx) and idx[i][0] <= hdr_ns + tol_ns:
        hits.append(idx[i])
        i += 1
    if not hits:
        return None, "录包里没有这个报文头时间的里程"
    if len({h for h, _ in hits}) > 1:
        return None, "这个时间附近有几条里程,对不准是哪一条"
    return hits[-1][1], ""


def motion_check(od, t0: int, t1: int, max_move: float, max_rot_deg: float, max_gap_s: float):
    """站定证明:窗口两头都有里程、中间没有大断档、位移 / 转角都在门限里。→ (ok, 原因, 细节)。"""
    det = {"n_odom": len(od), "topic": ODOM_TOPIC}
    if len(od) < 2:
        return False, "motion_unknown", det
    ts = [o[0] for o in od]
    gaps = [(b - a) / 1e9 for a, b in zip([t0, *ts], [*ts, t1], strict=True)]
    det["max_gap_s"] = round(max(gaps), 3)
    x0, y0, w0 = od[0][1:]
    mv = max(math.hypot(o[1] - x0, o[2] - y0) for o in od)
    rot = max(abs(math.degrees(math.remainder(o[3] - w0, 2 * math.pi))) for o in od)
    det.update(max_move_m=round(mv, 4), max_rot_deg=round(rot, 3))
    if max(gaps) > max_gap_s:
        return False, "motion_unknown", det
    if mv > max_move or rot > max_rot_deg:
        return False, "moving", det
    return True, "", det


def handle(req: dict) -> dict:
    """请求字段:``req_id``、``attempt_id``、``query_id``、``bag``、``t_ns``(采集时刻,录包时间)、
    ``local_s``(1–3)、``map_dir``、``map_digest``(调用方算的清单摘要)、``deadline_s``(本次的
    软截止,超过就停在下一个阶段边界)、可选 ``max_move_m`` 0.05、``max_rot_deg`` 2.0、
    ``max_gap_s`` 0.25、``bbs_tmo_ms`` 20000、``topk`` 6。"""
    t_start, ru0 = time.time(), resource.getrusage(resource.RUSAGE_SELF)
    ruc0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    out = {"schema": SCHEMA, "provider": "u3-frozen", "proxy": False, "frozen": {},
           "req_id": req.get("req_id"), "attempt_id": req.get("attempt_id"),
           "query_id": req.get("query_id"), "decision": "no_result", "void": "", "reason": "",
           "reference": "无(研究线参考不是独立真值;这里不比参考)",
           "gate": {"tau": None, "amb_max": None, "research_only": True},
           "pose": None, "topk": {}, "coverage": {}, "registration": {}, "rivals": [],
           "degeneracy": {}, "prod2d_on_best": None, "capture": {}, "motion": {}, "timing": {}}
    deadline = t_start + float(req.get("deadline_s", 60.0))

    def late(stage: str) -> bool:
        if time.time() > deadline:
            out.update(decision="no_result", void="timeout", reason=f"超过截止,停在 {stage} 之前")
            return True
        return False

    def finish() -> dict:
        ru = resource.getrusage(resource.RUSAGE_SELF)
        ruc = resource.getrusage(resource.RUSAGE_CHILDREN)
        out["timing"]["wall_s"] = round(time.time() - t_start, 3)
        out["frozen"] = frozen_identity()
        out["resources"] = {
            "cpu_s": round((ru.ru_utime + ru.ru_stime) - (ru0.ru_utime + ru0.ru_stime), 3),
            "child_cpu_s": round((ruc.ru_utime + ruc.ru_stime)
                                 - (ruc0.ru_utime + ruc0.ru_stime), 3),
            "max_rss_mb": round(ru.ru_maxrss / 1024, 1)}
        return out

    try:
        import common as C
        import evaluate as E
        import run_methods as RM
        from prod2d import wall_points
        out["gate"].update(tau=E.FROZEN_TAU, amb_max=E.AMB)
        map_dir, bag = str(req["map_dir"]), str(req["bag"])
        # ---- 地图身份:按调用方给的摘要核,不对 = 换图 / 错图,不算
        dig = manifest_digest(map_dir)
        out["capture"]["map_digest"] = dig
        if dig != req.get("map_digest"):
            out.update(void="map_mismatch", reason="地图清单摘要跟请求里的不一样(换图 / 错图)")
            return finish()
        # ---- 站定证明
        t_ns, local_s = int(req["t_ns"]), float(req.get("local_s", 1.0))
        if req.get("t_kind", "bag") == "odom_header":
            bt, why = align_header(bag, t_ns)
            out["capture"].update(t_kind="odom_header", hdr_ns=t_ns, bag_ns=bt)
            if bt is None:
                out.update(void="unaligned", reason=why)
                return finish()
            t_ns = bt
        if not 1.0 <= local_s <= 3.0:
            out.update(void="bad_request", reason="local_s 要在 1–3 s")
            return finish()
        t0 = t_ns - int(local_s * 1e9)
        od = _odom(bag, t0, t_ns)
        ok, why, det = motion_check(od, t0, t_ns, float(req.get("max_move_m", 0.05)),
                                    float(req.get("max_rot_deg", 2.0)),
                                    float(req.get("max_gap_s", 0.25)))
        out["motion"] = det
        if not ok:
            out.update(void=why, reason="窗口里机器人在动" if why == "moving"
                       else "窗口里没有新鲜、连续的里程:站定无法证明")
            return finish()
        if late("地图"):
            return finish()
        t1 = time.time()
        m, p2, el, cache, setup_s = MAPS.get(map_dir, dig)
        out["timing"]["map_setup_s"] = setup_s if time.time() - t1 > 0.05 else 0.0
        # ---- 局部图(站定:不补偿)
        mount = C.mount_of(Path(map_dir))
        scans = [(t, pb) for t, pb in C.lidar_scans(Path(bag), mount, t0=t0, t1=t_ns + 1)]
        out["capture"].update(t_ns=t_ns, local_s=local_s, n_scans=len(scans))
        if not scans:
            out.update(void="no_scan", reason="窗口里没有 /front_lidar")
            return finish()
        last_t, last = scans[-1]
        out["capture"]["align_err_s"] = round((t_ns - last_t) / 1e9, 4)
        out["capture"]["scan_t0_ns"], out["capture"]["scan_t1_ns"] = int(scans[0][0]), int(last_t)
        Slev, Lm = C.level_scan(last, seed=0)
        if Slev is None:
            out.update(void="no_scan", reason="找不到地面(没法放平)")
            return finish()
        Lb = C.voxel(np.vstack([C.voxel(pb[np.linalg.norm(pb, axis=1) <= 60.0], 0.2)
                                for _, pb in scans]), 0.2)
        Q = C.apply(Lm, Lb).astype(float)
        pts = wall_points(Q)
        out["degeneracy"] = {"n_pts": int(len(Q)), "wall_pts": len(pts)}
        # ---- 候选源
        H, tops = {}, {}
        if late("T1"):
            return finish()
        t1 = time.time()
        p2._memo.clear()
        cands, best2, why2 = p2.search(pts)
        out["coverage"]["T1"] = {"n": len(cands), "t_s": round(time.time() - t1, 3),
                                 "native_accept": best2 is not None, "why": why2[:80]}
        H["T1"] = [RM.T_of(c.x, c.y, math.degrees(c.yaw), m) for c in cands]
        tops["T1"] = [[round(c.x, 2), round(c.y, 2), round(math.degrees(c.yaw), 1), round(c.fit, 3)]
                      for c in cands[: int(req.get("topk", 6))]]
        if late("T3"):
            return finish()
        t1 = time.time()
        h3 = el.search(Q)
        out["coverage"]["T3"] = {"n": len(h3), "t_s": round(time.time() - t1, 3), "proxy": True}
        H["T3"] = [RM.T_of(x, y, yw, m) for (x, y, yw, *_r) in h3]
        tops["T3"] = [[round(x, 2), round(y, 2), yw, round(s, 3)]
                      for (x, y, yw, s) in h3[: int(req.get("topk", 6))]]
        if late("T5"):
            return finish()
        rows, wall = RM.bbs_run(m, [Q], f"{req.get('req_id', 'q')}", cache,
                                tmo_ms=int(req.get("bbs_tmo_ms", 20000)))
        b = rows[0] if rows else None
        out["coverage"]["T5"] = {"t_s": round(wall, 3), "ok": bool(b and b["ok"]),
                                 "timeout": bool(b and b.get("timeout")),
                                 "score_pct": b.get("score_pct") if b else None,
                                 "failed": b is None}
        H["T5"] = [np.array(b["T"]).reshape(4, 4)] if b and b["ok"] else []
        if b and b["ok"]:
            tops["T5"] = [[round(v, 2) for v in C.T_xyyaw(H["T5"][0])] + [b.get("score_pct")]]
        out["topk"] = tops
        # ---- 同一套三维核对(每个源分别精配),再合成 U3
        row = {}
        for k, cs in H.items():
            if late(f"精配 {k}"):
                return finish()
            t1 = time.time()
            v = RM.verify3d(m, Q, cs)
            r = {"cands": [[round(c, 2) for c in C.T_xyyaw(T)] for T in cs[:12]]}
            if v is not None:
                T = v.pop("T")
                r.update(v)
                x, y, yw = C.T_xyyaw(T)
                r["prod2d"] = p2.verify(pts, (x, y, math.radians(yw)))
            out["coverage"][k]["t_verify_s"] = round(time.time() - t1, 3)
            row[k] = r
        pl = E.pool(row, POOL)
        if pl is None:
            out.update(decision="reject", reason="三个源都没有候选(无种子)")
            return finish()
        inl, amb = float(pl["inlier"]), pl["amb"]
        out["registration"] = {"inlier": round(inl, 3), "amb": amb, "n_sols": len(pl["sols"]),
                               "per_source": {k: {"inlier": r.get("inlier"), "amb": r.get("amb")}
                                              for k, r in row.items()}}
        out["pose"] = [round(float(v), 3) for v in pl["best"]]           # x, y, yaw(度)
        out["rivals"] = [s for s in pl["sols"][1:6]]
        out["prod2d_on_best"] = pl.get("prod2d")
        if inl >= E.FROZEN_TAU and (amb is None or amb <= E.AMB):
            out.update(decision="accept", reason="研究门:内点率、歧义比都过")
        elif inl >= E.FROZEN_TAU:
            out.update(decision="ambiguous", reason=f"内点率过了,但另一处也像(歧义比 {amb})")
        else:
            out.update(decision="reject", reason=f"内点率 {inl:.2f} < {E.FROZEN_TAU}")
        return finish()
    except Exception as exc:  # noqa: BLE001 - 这一条算不了:如实回,进程不死
        out.update(decision="no_result", void="error", reason=f"{type(exc).__name__}: {exc}"[:300])
        return finish()


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        res = handle(req)
        sys.stdout.write(json.dumps(res, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
