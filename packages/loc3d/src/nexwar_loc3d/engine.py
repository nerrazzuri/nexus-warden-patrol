"""U3 工程化候选服务:一次请求 = 取采集 → 每个形式(S / L)独立算 → 分项证据。

T1 + T3 + T5 → 每源 small_gicp 精配 → 合并 → 分项证据 + 研究门(只复现)。局部重定位
(``level = local``)只**筛**候选并把先验本身也当一个初值,搜索范围如实写在证据里;全局是最后手段。

输出的 ``seed`` 只是「可以给 Super-LIO 当初值」的候选,带 ``authoritative: False`` 和
``requires``:仍要 Super-LIO 收敛、MapFit、生产核对 —— worker 不能覆盖权威位姿,也不签发许可。
"""
from __future__ import annotations

import math
import os
import resource
import time
from pathlib import Path
from typing import Any

from nexwar_loc3d import evidence as EV
from nexwar_loc3d.candidates import SourceRun, T1Prod2D, T3Elev, T5Bbs
from nexwar_loc3d.mapmodel import MapModel, T_xyyaw, manifest_digest
from nexwar_loc3d.protocol import SCHEMA, Request, void_reply
from nexwar_loc3d.query import build_query, motion_proof
from nexwar_loc3d.register import (
    POOL,
    consistency,
    degeneracy,
    heading_rivals,
    per_source_rows,
    pool,
    research_gate,
)


class _Late(Exception):
    def __init__(self, stage: str) -> None:
        super().__init__(stage)
        self.stage = stage


class U3Engine:
    """一次只算一张图(换图 = 关掉旧的 BBS 进程、丢掉旧模型)。"""

    def __init__(self, *, bbs_cli: str | Path | None, cache: str | Path, threads: int = 4,
                 code: dict[str, Any] | None = None) -> None:
        self.bbs_cli = str(bbs_cli) if bbs_cli else None
        self.cache = Path(cache)
        self.threads = threads
        self.code = code or {}
        self.boot = f"{os.getpid()}-{int(time.time())}"
        self._key: tuple[str, str] | None = None
        self._m: MapModel | None = None
        self._t1: T1Prod2D | None = None
        self._t3: T3Elev | None = None
        self._t5: T5Bbs | None = None
        self.setup_s = 0.0

    # ---------------------------------------------------------------- 地图
    def _maps(self, map_dir: str, digest: str) -> tuple[MapModel, T1Prod2D, T3Elev,
                                                        T5Bbs | None]:
        if self._key == (map_dir, digest) and self._m is not None:
            assert self._t1 is not None and self._t3 is not None
            return self._m, self._t1, self._t3, self._t5
        self.drop_map()
        t0 = time.time()
        m = MapModel(map_dir)
        if m.digest != digest:            # 读的过程中文件被换了
            raise RuntimeError("地图在加载时变了")
        self._m, self._t1, self._t3 = m, T1Prod2D(map_dir), T3Elev(m)
        self._t5 = T5Bbs(self.bbs_cli, m, self.cache / digest[:16], threads=self.threads) \
            if self.bbs_cli else None
        self._key = (map_dir, digest)
        self.setup_s = round(time.time() - t0, 2)
        return self._m, self._t1, self._t3, self._t5

    def drop_map(self) -> None:
        if self._t5 is not None:
            self._t5.close()
        self._key = self._m = self._t1 = self._t3 = self._t5 = None

    def close(self) -> None:
        self.drop_map()

    # ---------------------------------------------------------------- 一次请求
    def handle(self, req: Request, source: Any) -> dict[str, Any]:
        t_start, m0 = time.time(), time.monotonic()
        ru0 = resource.getrusage(resource.RUSAGE_SELF)
        ruc0 = resource.getrusage(resource.RUSAGE_CHILDREN)
        deadline = t_start + req.deadline_s
        worker = {"boot": self.boot, "code": self.code, "schema": SCHEMA}
        out: dict[str, Any] = {"schema": SCHEMA, "req_id": req.req_id, "status": "done",
                               "void": "", "reason": "", "worker": worker, "forms": {},
                               "timing": {}, "level": req.level}

        def finish() -> dict[str, Any]:
            ru = resource.getrusage(resource.RUSAGE_SELF)
            ruc = resource.getrusage(resource.RUSAGE_CHILDREN)
            out["timing"]["wall_s"] = round(time.time() - t_start, 3)
            out["resources"] = {
                "cpu_s": round((ru.ru_utime + ru.ru_stime) - (ru0.ru_utime + ru0.ru_stime), 3),
                "child_cpu_s": round((ruc.ru_utime + ruc.ru_stime)
                                     - (ruc0.ru_utime + ruc0.ru_stime), 3),
                "max_rss_mb": round(ru.ru_maxrss / 1024, 1)}
            return out

        try:
            dig = manifest_digest(req.map_dir)
        except Exception as exc:  # noqa: BLE001
            return void_reply(req.req_id, "map_error", f"{type(exc).__name__}: {exc}",
                              worker=worker)
        if dig != req.map_digest:
            # 换图 / 错图:不算,也把旧模型丢掉(重启 / 换图撤销)
            self.drop_map()
            out.update(status="void", void="map_mismatch",
                       reason="地图清单摘要跟请求里的不一样(换图 / 错图)")
            out["identity"] = EV.identity(req, dig, None, worker)
            return finish()
        try:
            cap, void, why = source.capture(req.t_ns, req.t_kind, req.local_s, req.map_dir)
        except Exception as exc:  # noqa: BLE001 - 取不到采集(录包坏 / 不在):这一条作废,进程不死
            cap, void, why = None, "capture_error", f"{type(exc).__name__}: {exc}"[:300]
        out["identity"] = EV.identity(req, dig, cap, worker)
        if cap is None:
            out.update(status="void", void=void, reason=why)
            return finish()
        t0 = cap.t_end_ns - int(req.local_s * 1e9)
        mok, mwhy, mdet = motion_proof(cap.odom, t0, cap.t_end_ns, max_move=req.max_move_m,
                                       max_rot_deg=req.max_rot_deg, max_gap_s=req.max_gap_s)
        try:
            if time.time() > deadline:
                raise _Late("地图")
            m, t1, t3, t5 = self._maps(req.map_dir, dig)
            out["timing"]["map_setup_s"] = self.setup_s
            for form in req.forms:
                out["forms"][form] = self._form(req, cap, form, m, t1, t3, t5, deadline,
                                                mok, mwhy, mdet, m0)
        except _Late as late:
            out.update(status="void", void="timeout", reason=f"超过截止,停在 {late.stage} 之前")
        except Exception as exc:  # noqa: BLE001 - 这一条算不了:如实回,进程不死
            out.update(status="void", void="error", reason=f"{type(exc).__name__}: {exc}"[:300])
        return finish()

    def _form(self, req: Request, cap: Any, form: str, m: MapModel, t1: T1Prod2D, t3: T3Elev,
              t5: T5Bbs | None, deadline: float, mok: bool, mwhy: str, mdet: dict[str, Any],
              m0: float) -> dict[str, Any]:
        ev: dict[str, Any] = {"form": form}
        ev["input_integrity"] = EV.integrity(cap, form, mok, mwhy, mdet, req.max_gap_s)
        ev["candidate_recall"] = EV.recall()
        ev["pose_correctness"] = EV.pose_correctness()
        if form == "L" and not EV.is_valid(ev["input_integrity"]):
            # 跨运动 / 断档的窗口不拼:不算,所有下游项 NOT_RUN
            for k in ("search", "position", "heading", "global_ambiguity",
                      "direction_degeneracy", "map_coverage", "candidate_consistency"):
                ev[k] = EV.item("NOT_RUN", "输入不完整,L 不拼局部图")
            ev["freshness"] = EV.freshness(req, cap, m0, time.monotonic(), req.deadline_s)
            ev["research_gate"] = None
            ev["seed"] = None
            return ev
        q, qwhy = build_query(cap, form)
        if q is None:
            for k in ("search", "position", "heading", "global_ambiguity",
                      "direction_degeneracy", "map_coverage", "candidate_consistency"):
                ev[k] = EV.item("NOT_RUN", f"查询建不起来:{qwhy}")
            ev["freshness"] = EV.freshness(req, cap, m0, time.monotonic(), req.deadline_s)
            ev["research_gate"], ev["seed"] = None, None
            return ev
        ev["query"] = {"n_pts": int(len(q.Q)), "wall_pts": len(q.wall), "n_frames": q.n_frames}
        runs: dict[str, SourceRun] = {}

        def late(stage: str) -> None:
            if time.time() > deadline:
                raise _Late(f"{form}/{stage}")

        late("T1")
        runs["T1"] = t1.run(m, q.wall)
        late("T3")
        runs["T3"] = t3.run(m, q.Q, deadline=deadline)
        late("T5")
        if t5 is None:
            runs["T5"] = SourceRun("T5", status="NOT_RUN", reason="没配 bbs_cli")
        else:
            left_ms = int(max(100, min(req.bbs_tmo_ms, (deadline - time.time()) * 1000)))
            runs["T5"] = t5.run(m, q.Q, tmo_ms=left_ms)
        local = None
        if req.level == "local" and req.prior is not None:
            local = self._localize(m, runs, req.prior, req.local_radius_m)
        late("精配")
        rows = per_source_rows(m, q.Q, runs)
        pl = pool(rows, POOL + (("PRIOR",) if "PRIOR" in rows else ()))
        ev["search"] = EV.search(runs, req.level, local)
        ev["per_source"] = {k: {"inlier": r.get("inlier"), "amb": r.get("amb"),
                                "best": r.get("best"), "n": r.get("n")} for k, r in rows.items()}
        if pl is None:
            for k in ("position", "heading", "direction_degeneracy", "map_coverage",
                      "candidate_consistency"):
                ev[k] = EV.item("NOT_RUN", "三个源都没有候选(无种子)")
            ev["global_ambiguity"] = EV.item("NOT_RUN", "无种子")
            ev["research_gate"] = research_gate(0.0, None) | {"decision": "reject",
                                                              "why": "无种子"}
            ev["seed"] = None
            ev["freshness"] = EV.freshness(req, cap, m0, time.monotonic(), req.deadline_s)
            return ev
        best = list(pl["best"])
        late("退化")
        try:
            dg = degeneracy(m, q.Q, m.T_of(*best))
            dg_why = ""
        except Exception as exc:  # noqa: BLE001
            dg, dg_why = None, f"{type(exc).__name__}: {exc}"[:120]
        cov = m.coverage(best[0], best[1])
        cons = consistency(rows, best)
        ev["position"] = EV.position(best, pl["inlier"], dg, cov)
        ev["heading"] = EV.heading(best, heading_rivals(pl["sols"], best), dg)
        ev["global_ambiguity"] = EV.ambiguity(pl["amb"], pl["alt"], len(pl["sols"]))
        ev["direction_degeneracy"] = EV.direction_degeneracy(dg, dg_why)
        ev["map_coverage"] = EV.map_coverage(cov)
        ev["candidate_consistency"] = EV.candidate_consistency(cons)
        ev["research_gate"] = research_gate(float(pl["inlier"]), pl["amb"])
        ev["research_gate"]["owner_source"] = pl["owner"]
        try:
            ev["prod2d_on_best"] = t1.verify2d(q.wall, (best[0], best[1], math.radians(best[2])))
        except Exception as exc:  # noqa: BLE001
            ev["prod2d_on_best"] = {"error": f"{type(exc).__name__}: {exc}"[:120]}
        ev["seed"] = {"x": best[0], "y": best[1], "yaw_deg": best[2], "authoritative": False,
                      "requires": ["superlio_converge", "mapfit", "production_verify",
                                   "owner_approval_stage2"],
                      "note": "只是 Super-LIO 的候选初值 / Shadow 证据;不能覆盖权威位姿"}
        ev["freshness"] = EV.freshness(req, cap, m0, time.monotonic(), req.deadline_s)
        return ev

    @staticmethod
    def _localize(m: MapModel, runs: dict[str, SourceRun], prior: tuple[float, float, float],
                  radius: float) -> dict[str, Any]:
        """局部重定位:各源只留先验半径内的候选,先验本身另作一个源 ``PRIOR``。"""
        kept = {}
        for k, r in runs.items():
            before = len(r.cands)
            r.cands = [T for T in r.cands
                       if math.hypot(T[0, 3] - prior[0], T[1, 3] - prior[1]) <= radius]
            r.search_range = {**r.search_range, "local_filter_m": radius}
            kept[k] = [before, len(r.cands)]
        pr = SourceRun("PRIOR", ran=True, complete=True, status="OK",
                       search_range={"kind": "prior_seed", "radius_m": radius})
        pr.cands = [m.T_of(*prior)]
        runs["PRIOR"] = pr
        return {"prior": list(prior), "radius_m": radius, "kept": kept,
                "note": "局部优先:只筛候选,不扩大搜索;找不到就由调用方另起一次 global"}


def code_identity() -> dict[str, Any]:
    """这份代码的身份(包版本 + 模块文件摘要),写进每条结果。"""
    import hashlib
    here = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for p in sorted(here.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return {"pkg": "nexwar_loc3d", "py_sha16": h.hexdigest()[:16],
            "pose_fmt": "x, y, yaw_deg in levelled map frame (body centre)",
            "t_xyyaw": T_xyyaw.__module__}
