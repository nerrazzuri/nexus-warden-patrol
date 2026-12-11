"""U3 工程化候选服务:一次请求 = 取采集 → 每个形式(S / L)独立算 → 分项证据。

两种模式**分开的代码路径**(第 3 轮,P3D-D1):

- ``research_repro``:第 1 轮冻结行为(全图 T1 + T3 + T5、冻结 ``bbs_cli``、墙钟相对截止、D63
  清单摘要、研究门)。只给固定样本复现用,不接代理。唯一改动:超时作废时 ``forms`` 清空
  (作废结果不带任何位姿)。
- ``engineered``:
  - 单调钟**绝对截止**(请求带 ``boot_id``):取采集、每个源、每个航向档、每个候选的精配、
    收尾核验、发结果前都查;过了截止 → 整条 ``void: timeout``,``forms`` 清空(无位姿 / 种子 / 结论),
    中间状态只进 ``partial_diag``(``not_evidence``);
  - 地图 = D81 身份 → 已核过的不可变快照;**地图不在请求里加载**(``op = warm`` 预热;没热好的请求
    立即 ``map_not_ready``);
  - 局部:T3 / T5 **候选生成本身**只在窗口里(T1 不重复全图搜,生产已有的二维结果只记);精配后
    出了位置圆 / 朝向区间就丢;先验精配只作诊断(不进合并、不作证据);局部没找到按明确条件给
    ``escalate``(超时 / 不完整不是「没找到」);
  - known / tracking 只做轻量核验(``op = check``:在给定位姿上精配一次),不做候选搜索。

输出的 ``seed`` 只是「可以给 Super-LIO 当初值」的候选,``authoritative: False``;
worker 不覆盖权威位姿,
也不签发许可。

第 4 轮(B4–B6、E):
- **工程结论和研究门分开**:每个形式多一项 ``engineering``(``role``、``usable``、``blockers``);研究门
  ``research_gate`` 原样保留,只是研究口径。``seed`` 只在 ``engineering.usable`` 时给。
- **L 是主输入,S 只当候选 / 诊断**:S 的 ``engineering.usable`` 永远是假、不给种子;L 不可用时
  不拿 S 顶上。
- 不给可自动使用的种子:身份证据不完整、物理采集 / 新鲜度 UNKNOWN、搜索没搜完、有歧义(全局要
  歧义项有效且不过线;局部只在核过的窗口里判)、要升级全局。
- **局部配置 ``local_eng/v2``**:T3 有界搜索 + 精配。T5 在严格窗口搜索充分性没证明之前**不跑、不进
  局部完整性分母**(RES 9513ffdd:窗口模式实际搜超集、只回一个解,21 次局部里 0 次在窗内留下候选);
  旧配置 ``local_eng/v1``(T3 + T5)的结果保留在 RES 报告里,新配置单独登记(``search.config``)。
"""
from __future__ import annotations

import math
import os
import resource
import threading
import time
from pathlib import Path
from typing import Any

from nexwar_loc3d import evidence as EV
from nexwar_loc3d.budget import Budget, Late, boot_id
from nexwar_loc3d.candidates import SourceRun, T1Prod2D, T3Elev, T5Bbs, T5BbsWin
from nexwar_loc3d.mapmodel import MapModel, T_xyyaw, manifest_digest
from nexwar_loc3d.protocol import SCHEMA, MapIdentity, Request, echo, void_reply
from nexwar_loc3d.query import build_query, motion_proof
from nexwar_loc3d.register import (
    POOL,
    consistency,
    degeneracy,
    heading_rivals,
    per_source_rows,
    per_source_rows_eng,
    pool,
    prior_seeded,
    research_gate,
)

#: 局部「没找到 → 升级全局」的影子参数(**没在 CAL 上标定**,只决定影子下一步问什么;不是生产阈值)
ESC_MIN_INLIER = 0.7
ESC_MAX_AMB = 0.9
#: 第 4 轮 E:局部配置登记(旧配置结果不改,新配置单独登记;分母写明)
LOCAL_CONFIG = "local_eng/v2"
LOCAL_CONFIG_PREV = {"config": "local_eng/v1", "applicable": ["T3", "T5"],
                     "finding": "RES 9513ffdd R-V2-05: T5 window mode searched a superset and "
                                "returned 1 pose; 0/21 local runs kept an in-window T5 candidate"}
#: 第 4 轮 B5:工程结论的影子参数(**未标定**;跟研究门数值相同但分开记,不是生产阈值)
ENG_PARAMS = {"min_inlier": 0.7, "max_amb": 0.9, "calibrated": False}
ESCALATE_POLICY = {"min_inlier": ESC_MIN_INLIER, "max_amb": ESC_MAX_AMB, "calibrated": False,
                   "note": "影子参数(照研究冻结工作点取值,未在 CAL 上标定);只决定是否另起全局查询"}

_Late = Late                      # 旧名


class _Bundle:
    """一张图(一个 D81 身份)的只读模型和三个源。"""

    def __init__(self, key: tuple[str, str], snap: Any, m: MapModel, t1: T1Prod2D, t3: T3Elev,
                 t5: T5BbsWin | None, setup_s: float) -> None:
        self.key, self.snap, self.m, self.t1, self.t3, self.t5 = key, snap, m, t1, t3, t5
        self.setup_s = setup_s

    def close(self) -> None:
        if self.t5 is not None:
            self.t5.close()


class U3Engine:
    """一次只留一张图(换图 = 关掉旧的 BBS 进程、丢掉旧模型)。"""

    def __init__(self, *, bbs_cli: str | Path | None, cache: str | Path, threads: int = 4,
                 code: dict[str, Any] | None = None, bbs_cli2: str | Path | None = None
                 ) -> None:
        self.bbs_cli = str(bbs_cli) if bbs_cli else None
        self.bbs_cli2 = str(bbs_cli2) if bbs_cli2 else None
        self.cache = Path(cache)
        self.threads = threads
        self.code = code or {}
        self.boot = f"{os.getpid()}-{int(time.time())}"
        # 复现模式
        self._key: tuple[str, str] | None = None
        self._m: MapModel | None = None
        self._t1: T1Prod2D | None = None
        self._t3: T3Elev | None = None
        self._t5: T5Bbs | None = None
        self.setup_s = 0.0
        # 工程模式
        self._lk = threading.Lock()
        self._bundle: _Bundle | None = None
        self._want: tuple[str, str] | None = None
        self._warming: threading.Thread | None = None
        self._warm_err: dict[tuple[str, str], tuple[str, str]] = {}

    # ================================================================ 复现模式(冻结)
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
        with self._lk:
            self._want = None
            b, self._bundle = self._bundle, None
        if b is not None:
            b.close()

    def handle(self, req: Request, source: Any) -> dict[str, Any]:
        if req.mode == "engineered":
            return self._handle_eng(req, source)
        return self._handle_repro(req, source)

    def _handle_repro(self, req: Request, source: Any) -> dict[str, Any]:
        t_start, m0 = time.time(), time.monotonic()
        ru0 = resource.getrusage(resource.RUSAGE_SELF)
        ruc0 = resource.getrusage(resource.RUSAGE_CHILDREN)
        deadline = t_start + req.deadline_s
        worker = {"boot": self.boot, "code": self.code, "schema": SCHEMA}
        out: dict[str, Any] = {"schema": SCHEMA, "req_id": req.req_id, "status": "done",
                               "void": "", "reason": "", "worker": worker, "forms": {},
                               "timing": {}, "level": req.level, **echo(req)}

        def finish() -> dict[str, Any]:
            out["timing"]["wall_s"] = round(time.time() - t_start, 3)
            out["resources"] = _usage(ru0, ruc0)
            return out

        try:
            dig = manifest_digest(req.map_dir)
        except Exception as exc:  # noqa: BLE001
            return void_reply(req.req_id, "map_error", f"{type(exc).__name__}: {exc}", req,
                              worker=worker)
        if dig != req.map_digest:
            self.drop_map()
            out.update(status="void", void="map_mismatch",
                       reason="地图清单摘要跟请求里的不一样(换图 / 错图)")
            out["identity"] = EV.identity(req, dig, None, worker)
            return finish()
        try:
            cap, void, why = source.capture(req.t_ns, req.t_kind, req.local_s, req.map_dir)
        except Exception as exc:  # noqa: BLE001 - 取不到采集:这一条作废,进程不死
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
                raise Late("地图")
            m, t1, t3, t5 = self._maps(req.map_dir, dig)
            out["timing"]["map_setup_s"] = self.setup_s
            for form in req.forms:
                out["forms"][form] = self._form_repro(req, cap, form, m, t1, t3, t5, deadline,
                                                      mok, mwhy, mdet, m0)
        except Late as late:
            out.update(status="void", void="timeout", reason=f"超过截止,停在 {late.stage} 之前",
                       forms={})
        except Exception as exc:  # noqa: BLE001
            out.update(status="void", void="error", reason=f"{type(exc).__name__}: {exc}"[:300],
                       forms={})
        return finish()

    def _form_repro(self, req: Request, cap: Any, form: str, m: MapModel, t1: T1Prod2D,
                    t3: T3Elev, t5: T5Bbs | None, deadline: float, mok: bool, mwhy: str,
                    mdet: dict[str, Any], m0: float) -> dict[str, Any]:
        ev: dict[str, Any] = {"form": form}
        ev["input_integrity"] = EV.integrity(cap, form, mok, mwhy, mdet, req.max_gap_s,
                                             check_content=False)
        ev["candidate_recall"] = EV.recall()
        ev["pose_correctness"] = EV.pose_correctness()

        def fresh() -> dict[str, Any]:
            return EV.freshness(req, cap, m0, time.monotonic(), req.deadline_s)

        if form == "L" and not EV.is_valid(ev["input_integrity"]):
            _not_run(ev, "输入不完整,L 不拼局部图")
            ev["freshness"] = fresh()
            return ev
        q, qwhy = build_query(cap, form)
        if q is None:
            _not_run(ev, f"查询建不起来:{qwhy}")
            ev["freshness"] = fresh()
            return ev
        ev["query"] = {"n_pts": int(len(q.Q)), "wall_pts": len(q.wall), "n_frames": q.n_frames}
        runs: dict[str, SourceRun] = {}

        def late(stage: str) -> None:
            if time.time() > deadline:
                raise Late(f"{form}/{stage}")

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
        late("精配")
        rows = per_source_rows(m, q.Q, runs)
        pl = pool(rows, POOL)
        ev["search"] = EV.search(runs, req.level, None)
        ev["per_source"] = _per(rows)
        if pl is None:
            _no_seed(ev)
            ev["freshness"] = fresh()
            return ev
        best = list(pl["best"])
        late("退化")
        _quality(ev, m, q, best, pl, rows)
        try:
            ev["prod2d_on_best"] = t1.verify2d(q.wall, (best[0], best[1], math.radians(best[2])))
        except Exception as exc:  # noqa: BLE001
            ev["prod2d_on_best"] = {"error": f"{type(exc).__name__}: {exc}"[:120]}
        ev["seed"] = _seed(best)
        ev["freshness"] = fresh()
        return ev

    # ================================================================ 工程模式
    def warm_status(self, ident: MapIdentity) -> tuple[str, str]:
        key = (ident.digest_alg, ident.digest)
        with self._lk:
            if self._bundle is not None and self._bundle.key == key:
                return "ready", ""
            if key in self._warm_err:
                return self._warm_err[key]
            return "warming", "地图还没预热好(预热不挂在请求截止上)"

    def warm(self, ident: MapIdentity, map_dir: str, *, wait_s: float = 0.0) -> str:
        """开始(或确认)预热这张图 → ``ready`` / ``warming`` / 作废原因。换了图:旧模型丢掉,
        正在预热的旧图作废(它算完也不用)。"""
        key = (ident.digest_alg, ident.digest)
        with self._lk:
            if self._bundle is not None and self._bundle.key == key:
                return "ready"
            if key in self._warm_err:
                return self._warm_err[key][0]
            if self._want != key:
                self._want = key
                old, self._bundle = self._bundle, None
                if old is not None:
                    old.close()
                th = threading.Thread(target=self._build, args=(key, ident, map_dir),
                                      daemon=True, name="loc3d-warm")
                self._warming = th
                th.start()
            th2 = self._warming
        if wait_s > 0 and th2 is not None:
            th2.join(wait_s)
        return self.warm_status(ident)[0]

    def _build(self, key: tuple[str, str], ident: MapIdentity, map_dir: str) -> None:
        from nexwar_loc3d.mapident import MapIdentityError, snapshot

        def stale() -> bool:
            return self._want != key
        t0 = time.monotonic()
        try:
            snap = snapshot(map_dir, ident, self.cache, expired=stale)
            if stale():
                return
            m = MapModel(snap.path)
            if stale():
                return
            t1, t3 = T1Prod2D(snap.path), T3Elev(m)
            t5 = T5BbsWin(self.bbs_cli2, m, self.cache / "bbs2" / ident.digest[:32],
                          threads=self.threads) if self.bbs_cli2 else None
            b = _Bundle(key, snap, m, t1, t3, t5, round(time.monotonic() - t0, 2))
        except MapIdentityError as e:
            with self._lk:
                if e.void != "cancelled":
                    self._warm_err[key] = (e.void, e.reason)
            return
        except Exception as exc:  # noqa: BLE001 - 预热失败:记下,请求时作废
            with self._lk:
                self._warm_err[key] = ("map_error", f"{type(exc).__name__}: {exc}"[:300])
            return
        with self._lk:
            if self._want == key:
                self._bundle = b
                return
        b.close()                                        # 预热期间换了图:不用

    def _handle_eng(self, req: Request, source: Any) -> dict[str, Any]:
        ru0 = resource.getrusage(resource.RUSAGE_SELF)
        ruc0 = resource.getrusage(resource.RUSAGE_CHILDREN)
        worker = {"boot": self.boot, "code": self.code, "schema": SCHEMA, "host_boot": boot_id()}
        if req.boot_id != boot_id():
            return void_reply(req.req_id, "bad_clock",
                              "请求的单调钟不是本机这一次启动的(boot_id 不同):截止不可比", req,
                              worker=worker)
        assert req.deadline_mono_ns is not None and req.map_identity is not None
        budget = Budget(req.deadline_mono_ns)
        if req.op != "warm" and budget.expired():
            return void_reply(req.req_id, "timeout", "排队时就过了截止", req, worker=worker)
        if req.op == "warm":
            st = self.warm(req.map_identity, req.map_dir)
            return {"schema": SCHEMA, "req_id": req.req_id, "status": "warm", "void": "",
                    "warm": st, "forms": {}, "worker": worker, **echo(req)}
        # 第 4 轮(RES warm_switch_and_same_name):查询**不切图** —— 只认当前槽位。切图只走 warm;
        # 一条旧身份的迟到查询不许把已经预热好的当前图挤掉(单槽位)
        v, why = self.warm_status(req.map_identity)
        if v != "ready":
            with self._lk:
                cur = self._want != (req.map_identity.digest_alg, req.map_identity.digest)
            if cur and v == "warming":
                why = "不是当前预热的图(查询不切图;切图只走 warm)"
            return void_reply(req.req_id, "map_not_ready" if v == "warming" else v, why, req,
                              worker=worker)
        with self._lk:
            B = self._bundle
        if B is None or B.key != (req.map_identity.digest_alg, req.map_identity.digest):
            return void_reply(req.req_id, "map_not_ready", "刚被换掉", req, worker=worker)
        out: dict[str, Any] = {"schema": SCHEMA, "req_id": req.req_id, "status": "done",
                               "void": "", "reason": "", "worker": worker, "forms": {},
                               "timing": {"map_setup_s": B.setup_s}, "level": req.level,
                               **echo(req)}
        out["identity"] = _ident_eng(req, B)
        partial: dict[str, Any] = {}
        try:
            budget.check("取采集")
            try:
                cap, void, why = source.capture(req.t_ns, req.t_kind, req.local_s,
                                                str(B.snap.path))
            except Exception as exc:  # noqa: BLE001
                cap, void, why = None, "capture_error", f"{type(exc).__name__}: {exc}"[:300]
            budget.check("采集后")
            if cap is None:
                out.update(status="void", void=void, reason=why)
            else:
                out["identity"]["capture"] = {"source": cap.source, "t_end_ns": cap.t_end_ns}
                t0 = cap.t_end_ns - int(req.local_s * 1e9)
                mot = motion_proof(cap.odom, t0, cap.t_end_ns, max_move=req.max_move_m,
                                   max_rot_deg=req.max_rot_deg, max_gap_s=req.max_gap_s)
                for form in req.forms:
                    if req.op == "check":
                        ev = self._check(req, cap, form, B, budget, mot)
                    else:
                        ev = self._form_eng(req, cap, form, B, budget, mot, partial)
                    out["forms"][form] = ev
            budget.check("发结果")
        except Late as late:
            out.update(status="void", void="timeout",
                       reason=f"过了截止(停在 {late.stage}):不留任何位姿 / 种子 / 结论",
                       forms={}, partial_diag={"not_evidence": True, "stage": late.stage,
                                               **partial})
        except Exception as exc:  # noqa: BLE001
            out.update(status="void", void="error", reason=f"{type(exc).__name__}: {exc}"[:300],
                       forms={})
        out["timing"]["wall_s"] = round(budget.elapsed_s(), 3)
        out["timing"]["deadline_left_s"] = round(budget.left_s(), 3)
        out["resources"] = _usage(ru0, ruc0)
        out["escalate"] = _escalate_all(out["forms"]) if (
            out["status"] == "done" and req.level == "local" and req.op == "query") else None
        if out["status"] == "done" and req.op == "query":
            for form, ev in out["forms"].items():
                _engineering(ev, form, out.get("identity"), req)
        return out

    def _base_eng(self, req: Request, cap: Any, form: str, budget: Budget,
                  mot: tuple[bool, str, dict[str, Any]]) -> tuple[dict[str, Any], Any]:
        ev: dict[str, Any] = {"form": form}
        ev["input_integrity"] = EV.integrity(cap, form, mot[0], mot[1], mot[2], req.max_gap_s)
        ev["capture_physical"] = EV.capture_physical(cap)
        ev["candidate_recall"] = EV.recall()
        ev["pose_correctness"] = EV.pose_correctness()
        ev["freshness"] = EV.freshness_eng(req, cap, budget)
        if form == "L" and not EV.is_valid(ev["input_integrity"]):
            _not_run(ev, "输入不完整,L 不拼局部图")
            return ev, None
        q, qwhy = build_query(cap, form)
        if q is None:
            _not_run(ev, f"查询建不起来:{qwhy}")
            return ev, None
        ev["query"] = {"n_pts": int(len(q.Q)), "wall_pts": len(q.wall), "n_frames": q.n_frames}
        return ev, q

    def _check(self, req: Request, cap: Any, form: str, B: _Bundle, budget: Budget,
               mot: tuple[bool, str, dict[str, Any]]) -> dict[str, Any]:
        """known / tracking 的轻量三维质量核验:在给定位姿上精配一次,不搜候选。"""
        ev, q = self._base_eng(req, cap, form, budget, mot)
        if q is None:
            return ev
        assert req.pose is not None
        budget.check(f"{form}/轻量核验")
        T, inl, _r = B.m.refine(q.Q, B.m.T_of(*req.pose))
        x, y, yw = T_xyyaw(T)
        budget.check(f"{form}/核验后")
        ev["light_check"] = EV.item(
            "VALID", pose_in=list(req.pose), refined=[round(x, 3), round(y, 3), round(yw, 2)],
            shift_m=round(math.hypot(x - req.pose[0], y - req.pose[1]), 3),
            dyaw_deg=round(abs((yw - req.pose[2] + 180) % 360 - 180), 2), inlier=round(inl, 3),
            coverage=B.m.coverage(x, y), threshold=None,
            note="轻量核验:只描述当前位姿处的三维吻合,不搜候选、不出种子、不改生产位姿")
        ev["search"] = EV.item("NOT_APPLICABLE", "轻量核验不搜候选")
        ev["seed"] = None
        return ev

    def _form_eng(self, req: Request, cap: Any, form: str, B: _Bundle, budget: Budget,
                  mot: tuple[bool, str, dict[str, Any]], partial: dict[str, Any]
                  ) -> dict[str, Any]:
        ev, q = self._base_eng(req, cap, form, budget, mot)
        win = req.window if req.level == "local" else None
        if q is None:
            ev["escalate"] = None if win is None else {
                "to": None, "why": "input_incomplete_not_a_miss"}
            return ev
        runs: dict[str, SourceRun] = {}
        if win is None:
            applicable: tuple[str, ...] = ("T1", "T3", "T5")
            budget.check(f"{form}/T1")
            runs["T1"] = B.t1.run(B.m, q.wall)
        else:
            applicable = ("T3",)                   # 第 4 轮 E:local_eng/v2 = T3 有界 + 精配
            runs["T1"] = SourceRun("T1", status="SKIPPED", search_range={
                "kind": "not_repeated", "prod2d_hint": req.prod2d_hint},
                reason="局部:不重复生产二维全图搜索(生产这一步已有的二维结果只记)")
        budget.check(f"{form}/T3")
        runs["T3"] = B.t3.run_eng(B.m, q.Q, budget, win)
        budget.check(f"{form}/T5")
        if win is not None:
            runs["T5"] = SourceRun("T5", status="SKIPPED", search_range={
                "kind": "window_sufficiency_unproven", "config": LOCAL_CONFIG},
                reason="局部:T5 严格窗口搜索的充分性没证明,不跑、不计入局部完整性")
        elif B.t5 is None:
            runs["T5"] = SourceRun("T5", status="NOT_RUN", reason="没配 bbs_cli2(工程模式)")
        else:
            runs["T5"] = B.t5.run(B.m, q.Q, budget, win, cap_ms=req.bbs_tmo_ms)
        partial[form] = {"search": {k: r.status for k, r in runs.items()}}
        budget.check(f"{form}/精配")
        rows, wstats = per_source_rows_eng(B.m, q.Q, runs, budget, win)
        pl = pool(rows, applicable)
        ev["search"] = EV.search_eng(runs, req.level, applicable, win, wstats)
        if win is not None:
            ev["search"]["config"] = LOCAL_CONFIG
            ev["search"]["config_prev"] = LOCAL_CONFIG_PREV
        ev["per_source"] = _per(rows)
        if win is not None:
            ev["prior_seeded"] = prior_seeded(B.m, q.Q, win, budget)
        if pl is None:
            _no_seed(ev)
            ev["escalate"] = _escalate(ev, None, win)
            return ev
        best = list(pl["best"])
        budget.check(f"{form}/质量")
        _quality(ev, B.m, q, best, pl, rows)
        budget.check(f"{form}/生产二维核对")
        try:
            ev["prod2d_on_best"] = B.t1.verify2d(q.wall,
                                                 (best[0], best[1], math.radians(best[2])))
        except Exception as exc:  # noqa: BLE001
            ev["prod2d_on_best"] = {"error": f"{type(exc).__name__}: {exc}"[:120]}
        budget.check(f"{form}/核对后")
        if win is not None:
            ev["position"]["window_scoped"] = True
            if not win.verified:
                # 窗口中心不是核过的位姿:窗口里的解不能自证位置(P3D-B1 / B3)
                ev["position"].update(status="UNKNOWN", prior_unverified=True,
                                      why="窗口中心不是核过的可信位姿:窗口内的解只作描述")
        ev["escalate"] = _escalate(ev, pl, win)
        complete = ev["search"]["status"] == "VALID"
        ok = complete and not (ev["escalate"] or {}).get("to") and \
            ev["position"]["status"] == "VALID"
        ev["seed"] = _seed(best) if ok else None
        if not complete:
            ev["seed_withheld"] = "搜索没搜完(超时 / 没跑 / 出错):不给种子"
        elif not ok:
            ev["seed_withheld"] = "位置没记有效 / 要升级全局:不给种子"
        return ev


# ==================================================================== 第 4 轮:工程结论
def _engineering(ev: dict[str, Any], form: str, ident: dict[str, Any] | None, req: Request
                 ) -> None:
    """工程结论(跟研究门分开):能不能当「可自动使用的种子」。不能就把种子拿掉、写明卡在哪。"""
    blk: list[str] = []
    if form != "L":
        blk.append("S_candidate_diagnostic_only")
    if (ident or {}).get("status") != "VALID":
        blk.append(f"identity_{str((ident or {}).get('status')).lower()}")
    want = {"input_integrity": ("VALID",), "capture_physical": ("VALID",),
            "freshness": ("VALID", "NOT_APPLICABLE"), "search": ("VALID",),
            "position": ("VALID",), "heading": ("VALID",)}
    for k, ok in want.items():
        st = (ev.get(k) or {}).get("status")
        if st not in ok:
            blk.append(f"{k}_{str(st).lower()}")
    win = req.window if req.level == "local" else None
    amb = ev.get("global_ambiguity") or {}
    ar = amb.get("amb_ratio")
    if win is None:
        if amb.get("status") != "VALID":
            blk.append(f"ambiguity_{str(amb.get('status')).lower()}")
        elif ar is not None and float(ar) > ENG_PARAMS["max_amb"]:
            blk.append("ambiguous")
    elif ar is not None and float(ar) > ENG_PARAMS["max_amb"]:
        blk.append("ambiguous_in_window")
    elif win is not None and not win.verified:
        blk.append("window_not_verified")
    inl = (ev.get("position") or {}).get("inlier")
    if isinstance(inl, (int, float)) and float(inl) < ENG_PARAMS["min_inlier"]:
        blk.append("fit_low")
    if (ev.get("escalate") or {}).get("to"):
        blk.append("escalate_global")
    ev["engineering"] = {
        "role": "primary" if form == "L" else "candidate_diagnostic", "usable": not blk,
        "blockers": blk, "params": ENG_PARAMS,
        "ambiguity_scope": "window" if win is not None else "whole_map",
        # 第 4 轮 B3:局部结果的唯一性只在窗口里成立 —— 前提是窗口(历史锚点 + 里程)本身对;
        # 锚点若来自生产的误接受,窗口里照样「找得到」那个错位置。这一条交给使用方,不冒充全图唯一
        "uniqueness": "window_only" if win is not None else "whole_map",
        "note": "工程结论(影子参数未标定);research_gate 只是研究口径,不决定种子"}
    if blk and ev.get("seed") is not None:
        ev["seed"] = None
        ev["seed_withheld"] = "; ".join(blk)
    elif blk and not ev.get("seed_withheld"):
        ev["seed_withheld"] = "; ".join(blk)


# ==================================================================== 小工具
def _ident_eng(req: Request, B: _Bundle) -> dict[str, Any]:
    mi = req.map_identity
    assert mi is not None
    ids = {"req_id": req.req_id, **req.ident,
           "map": {"identity": {"map_id": mi.map_id, "version": mi.version,
                                "digest_alg": mi.digest_alg, "digest": mi.digest},
                   "snapshot_verified": True, "snapshot_full_verify": B.snap.verified_full,
                   "digest_d63": B.snap.digest_d63,
                   "note": "D81 身份是权威;D63 摘要只是派生记录"}}
    if not isinstance(req.ident.get("loc_session"), int) or req.ident.get("backend_epoch") is None:
        return EV.item("INCOMPLETE", "缺定位会话或后端代次:不能把结果绑到哪一次定位", **ids)
    return EV.item("VALID", **ids)


def _usage(ru0: Any, ruc0: Any) -> dict[str, Any]:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    ruc = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {"cpu_s": round((ru.ru_utime + ru.ru_stime) - (ru0.ru_utime + ru0.ru_stime), 3),
            "child_cpu_s": round((ruc.ru_utime + ruc.ru_stime)
                                 - (ruc0.ru_utime + ruc0.ru_stime), 3),
            "max_rss_mb": round(ru.ru_maxrss / 1024, 1),
            "note": "worker 自己 + 已结束的子进程;常驻 bbs 子进程的 CPU 由代理按进程树采"}


def _not_run(ev: dict[str, Any], why: str) -> None:
    for k in ("search", "position", "heading", "global_ambiguity", "direction_degeneracy",
              "map_coverage", "candidate_consistency"):
        ev[k] = EV.item("NOT_RUN", why)
    ev["research_gate"], ev["seed"] = None, None


def _no_seed(ev: dict[str, Any]) -> None:
    for k in ("position", "heading", "direction_degeneracy", "map_coverage",
              "candidate_consistency"):
        ev[k] = EV.item("NOT_RUN", "没有候选(无种子)")
    ev["global_ambiguity"] = EV.item("NOT_RUN", "无种子")
    ev["research_gate"] = research_gate(0.0, None) | {"decision": "reject", "why": "无种子"}
    ev["seed"] = None


def _per(rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {k: {"inlier": r.get("inlier"), "amb": r.get("amb"), "best": r.get("best"),
                "n": r.get("n")} for k, r in rows.items()}


def _quality(ev: dict[str, Any], m: MapModel, q: Any, best: list[float], pl: dict[str, Any],
             rows: dict[str, dict[str, Any]]) -> None:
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


def _seed(best: list[float]) -> dict[str, Any]:
    return {"x": best[0], "y": best[1], "yaw_deg": best[2], "authoritative": False,
            "requires": ["superlio_converge", "mapfit", "production_verify",
                         "owner_approval_stage2"],
            "note": "只是 Super-LIO 的候选初值 / Shadow 证据;不能覆盖权威位姿"}


def _escalate(ev: dict[str, Any], pl: dict[str, Any] | None, win: Any) -> dict[str, Any] | None:
    e = _escalate_why(ev, pl, win)
    if e is not None and isinstance(ev.get("search"), dict):
        ev["search"]["escalate"] = e["to"]
    return e


def _escalate_why(ev: dict[str, Any], pl: dict[str, Any] | None, win: Any
                  ) -> dict[str, Any] | None:
    """局部失败 → 升级全局的**明确条件**。超时 / 不完整 / 撤销不是「没找到」。全局不再升级。"""
    if win is None:
        return None
    s = ev["search"]["status"]
    if s != "VALID":
        return {"to": None, "why": f"search_{s.lower()}_not_a_miss",
                "note": "窗口没搜完:不算没找到,这次作废等下一次"}
    if pl is None:
        return {"to": "global", "why": "no_window_candidate", "policy": ESCALATE_POLICY}
    if float(pl["inlier"]) < ESC_MIN_INLIER:
        return {"to": "global", "why": "window_fit_low", "inlier": pl["inlier"],
                "policy": ESCALATE_POLICY}
    if pl["amb"] is not None and float(pl["amb"]) > ESC_MAX_AMB:
        return {"to": "global", "why": "window_ambiguous", "amb": pl["amb"],
                "policy": ESCALATE_POLICY}
    return {"to": None, "why": "found_in_window"}


def _escalate_all(forms: dict[str, Any]) -> dict[str, Any] | None:
    """整条请求的升级结论:任一形式「窗口没搜完」→ 不升级(这次作废);否则 L 有效时按 L,再按 S。"""
    es = {f: (forms.get(f) or {}).get("escalate") for f in ("L", "S")}
    for f, e in es.items():
        if e is not None and e.get("why", "").startswith("search_"):
            return {"form": f, **e}
    for f in ("L", "S"):
        e = es[f]
        if e is not None and e.get("why") != "input_incomplete_not_a_miss":
            return {"form": f, **e}
    return None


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
