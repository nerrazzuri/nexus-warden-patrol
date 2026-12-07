"""D83(第 7A.1 阶段):代理收原生消费身份,跟位姿**按关联键**配对、核验 —— 只读 / 隔离,不激活生产。

- 位姿(定位桥 ``pose``)和身份(``ident``)各走各的,按 ``stamp_ns == pose_stamp_ns`` **完全相等**配对;
  配不上的等 :attr:`IdentBinder.pair_window_s`(代理自己的单调钟),过了就判「缺」。不拿最近一条凑。
- 每一对给一个结论 :class:`Bound`:``proven``(原生、核过)或者不是,带拒绝码。拒绝码:

  ``missing_ident`` 位姿等不到身份;``missing_pose`` 身份等不到位姿;
  ``dup_pose`` / ``dup_ident`` 同一个键又来一遍;
  ``late_ident`` / ``late_pose`` 对方早就判缺了才到;
  ``old_session`` 地图 / 定位会话不是现在的;
  ``epoch_mid`` / ``out_seq`` / ``frozen`` / ``clock_back`` / ``backlog`` 来自
  :class:`~nexwar_contract.src_ident.SrcIdentTracker`;``not_native`` 推导 / 未知身份(只诊断)。

- **复用**:身份里所有输入都声明了 ``reuse``(2D AMCL 一帧扫描出几条输出)→ 这一对可以算 ``proven``,
  但**不刷新**独立观测的鲜度(:attr:`IdentBinder.last_fresh_at` 不动)。
- 引擎换 epoch:旧 epoch 没配上的全部判缺、清掉(重启),旧 epoch 迟到的身份由 tracker 拒。
- 统计(:meth:`IdentBinder.stats`):分母(位姿 / 身份)、配上的、证明的、各拒绝码、配对延迟
  P50 / P95 / 最大、证明覆盖率、相邻两条「新鲜证明」之间最长的断档。

**D53 旧规则不动**:``bridge_localizer._src_drop`` 照旧 fail closed;这里另算一份,两边并排比
(``compare_d53``)。原生身份**不证明位姿正确**:旧内容换新时间戳这里照样识别不了。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.identbridge import Ident
from nexwar_contract.src_ident import SrcIdentTracker


@dataclass(frozen=True)
class Bound:
    stamp_ns: int
    proven: bool
    code: str = ""
    why: str = ""
    pair_ms: float | None = None
    fresh: bool = False                 # 这一条刷新了独立观测的鲜度


@dataclass
class IdentBinder:
    mono: Callable[[], float]
    pair_window_s: float = 0.5          # PROVISIONAL
    max_pending: int = 256
    map_session: str | None = None
    loc_session: str | None = None
    results: list[Bound] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    n_pose: int = 0
    n_ident: int = 0
    last_fresh_at: float | None = None
    max_fresh_gap_s: float = 0.0
    _poses: OrderedDict[int, float] = field(default_factory=OrderedDict)      # 键 → 收到时刻
    _idents: OrderedDict[int, tuple[Ident, float]] = field(default_factory=OrderedDict)
    _done: OrderedDict[int, str] = field(default_factory=OrderedDict)         # 键 → 结论码
    _epoch: str | None = None
    _pair_ms: list[float] = field(default_factory=list)
    tracker: SrcIdentTracker = field(init=False)

    def __post_init__(self) -> None:
        self.tracker = SrcIdentTracker(mono_ns=lambda: int(self.mono() * 1e9))

    # ------------------------------------------------------------------ 上下文

    def set_sessions(self, map_session: str | None, loc_session: str | None) -> None:
        """换图 / 重定位:会话变了。等着配的全部作废(判 ``old_session``)。"""
        if (map_session, loc_session) != (self.map_session, self.loc_session):
            for k in list(self._poses):
                self._finish(k, Bound(k, False, "old_session", "会话换了,没配上的作废"))
            for k in list(self._idents):
                self._finish(k, Bound(k, False, "old_session", "会话换了,没配上的作废"))
            self._poses.clear()
            self._idents.clear()
        self.map_session, self.loc_session = map_session, loc_session

    # ------------------------------------------------------------------ 输入

    def on_pose(self, stamp_ns: int) -> list[Bound]:
        now = self.mono()
        self.n_pose += 1
        out = self.expire(now)
        if stamp_ns in self._done:
            code = "late_pose" if self._done[stamp_ns] == "missing_pose" else "dup_pose"
            out.append(self._finish(stamp_ns, Bound(stamp_ns, False, code, "这个键已经有结论了"),
                                    record=False))
            return out
        if stamp_ns in self._poses:
            out.append(self._finish(stamp_ns, Bound(stamp_ns, False, "dup_pose", "位姿重复"),
                                    record=False))
            return out
        if stamp_ns in self._idents:
            idt, t_i = self._idents.pop(stamp_ns)
            out.append(self._pair(stamp_ns, idt, min(now, t_i), now))
            return out
        self._poses[stamp_ns] = now
        self._trim()
        return out

    def on_ident(self, m: Ident) -> list[Bound]:
        now = self.mono()
        self.n_ident += 1
        out = self.expire(now)
        k = m.pose_stamp_ns
        if self._epoch is not None and m.ident.engine_epoch != self._epoch:
            # 引擎重启:比新一代第一条早的位姿(位姿不带 epoch,按时间分)再也等不到身份 → 判缺
            for pk in [x for x in self._poses if x < k]:
                del self._poses[pk]
                self._finish(pk, Bound(pk, False, "missing_ident", "引擎重启,旧位姿没等到身份"))
            for ik in list(self._idents):
                self._idents.pop(ik)
                self._finish(ik, Bound(ik, False, "missing_pose", "引擎重启,旧身份没等到位姿"))
        if (m.map_session, m.loc_session) != (self.map_session, self.loc_session):
            out.append(self._finish(k, Bound(k, False, "old_session",
                                             f"身份属于会话 {m.map_session}/{m.loc_session},"
                                             f"现在是 {self.map_session}/{self.loc_session}")))
            self._poses.pop(k, None)
            return out
        if k in self._done:
            code = "late_ident" if self._done[k] == "missing_ident" else "dup_ident"
            out.append(self._finish(k, Bound(k, False, code, "这个键已经有结论了"), record=False))
            return out
        if k in self._idents:
            out.append(self._finish(k, Bound(k, False, "dup_ident", "身份重复"), record=False))
            return out
        if k in self._poses:
            t_p = self._poses.pop(k)
            out.append(self._pair(k, m, t_p, now))
            return out
        self._idents[k] = (m, now)
        self._trim()
        return out

    def expire(self, now: float | None = None) -> list[Bound]:
        now = self.mono() if now is None else now
        out = []
        for k, t in list(self._poses.items()):
            if now - t > self.pair_window_s:
                del self._poses[k]
                out.append(self._finish(k, Bound(k, False, "missing_ident",
                                                 f"{self.pair_window_s} s 内没等到身份")))
        for k, (_, t) in list(self._idents.items()):
            if now - t > self.pair_window_s:
                del self._idents[k]
                out.append(self._finish(k, Bound(k, False, "missing_pose",
                                                 f"{self.pair_window_s} s 内没等到位姿")))
        return out

    # ------------------------------------------------------------------ 内部

    def _pair(self, k: int, m: Ident, t0: float, now: float) -> Bound:
        ms = (now - t0) * 1e3
        self._pair_ms.append(ms)
        self._epoch = m.ident.engine_epoch
        c = self.tracker.feed(m.ident)
        if not c.ok:
            return self._finish(k, Bound(k, False, _code_from(c.why), c.why, ms))
        if not c.proven:
            return self._finish(k, Bound(k, False, "not_native", c.why, ms))
        fresh = not all(r.reuse for r in m.ident.inputs)
        if fresh:
            if self.last_fresh_at is not None:
                self.max_fresh_gap_s = max(self.max_fresh_gap_s, now - self.last_fresh_at)
            self.last_fresh_at = now
        return self._finish(k, Bound(k, True, "", "", ms, fresh))

    def _finish(self, k: int, b: Bound, *, record: bool = True) -> Bound:
        self.results.append(b)
        if len(self.results) > 20000:
            del self.results[:10000]
        code = b.code or "proven"
        self.counts[code] = self.counts.get(code, 0) + 1
        if record:
            self._done[k] = b.code or "proven"
            while len(self._done) > 4 * self.max_pending:
                self._done.popitem(last=False)
        return b

    def _trim(self) -> None:
        while len(self._poses) > self.max_pending:
            k, _ = self._poses.popitem(last=False)
            self._finish(k, Bound(k, False, "missing_ident", "等着配的太多,最老的判缺"))
        while len(self._idents) > self.max_pending:
            k, _ = self._idents.popitem(last=False)
            self._finish(k, Bound(k, False, "missing_pose", "等着配的太多,最老的判缺"))

    # ------------------------------------------------------------------ 对外

    def freshness_why(self, now: float, fresh_s: float) -> str:
        """给许可层看(隔离):最近一条**独立**的原生证明离现在多久;空串 = 新鲜。"""
        if self.last_fresh_at is None:
            return "还没有原生证明的独立观测"
        age = now - self.last_fresh_at
        return "" if age <= fresh_s else f"原生证明的独立观测已经 {age:.2f} s 没更新"

    def stats(self) -> dict[str, Any]:
        ms = sorted(self._pair_ms)

        def q(p: float) -> float | None:
            return None if not ms else round(ms[min(len(ms) - 1, int(p * len(ms)))], 3)
        proven = self.counts.get("proven", 0)
        return {"poses": self.n_pose, "idents": self.n_ident, "proven": proven,
                "codes": dict(sorted(self.counts.items())),
                "coverage": None if not self.n_pose else round(proven / self.n_pose, 4),
                "pair_ms_p50_p95_max": [q(0.5), q(0.95), None if not ms else round(ms[-1], 3)],
                "max_fresh_gap_s": round(self.max_fresh_gap_s, 3),
                "tracker_gaps": self.tracker.gaps}


def _code_from(why: str) -> str:
    """tracker 只给原因文字;按文字归到拒绝码(跟 tracker 的计数键一致)。"""
    for frag, code in (("换了 epoch", "epoch_mid"), ("out_seq", "out_seq"), ("没前进", "frozen"),
                       ("时间倒退", "clock_back"), ("积压", "backlog")):
        if frag in why:
            return code
    return "rejected"


def compare_d53(native: list[Bound], derived_ok: dict[int, bool]) -> dict[str, int]:
    """原生结论 vs D53 推导规则(同一个位姿键)并排比:两边都过 / 只原生过 / 只推导过 / 都不过。"""
    r = {"both": 0, "native_only": 0, "derived_only": 0, "neither": 0, "derived_missing": 0}
    for b in native:
        d = derived_ok.get(b.stamp_ns)
        if d is None:
            r["derived_missing"] += 1
        elif b.proven and d:
            r["both"] += 1
        elif b.proven:
            r["native_only"] += 1
        elif d:
            r["derived_only"] += 1
        else:
            r["neither"] += 1
    return r
