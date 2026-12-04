"""定位与许可的运行时统计(Phase 6 P1「Shadow 统计」;实施计划 §2.1「锚刷新次数、耗时、
拒绝原因的统计:只有日志 → Shadow Mode 之前加成运行时计数并上报,不改判据」)。

**只计数,不参与任何判断。** 代理每拍喂一次许可结论,核对(人给位置的独立核对、绝对锚预算用完后的
重新核对)每做一次喂一次结果和耗时;每 :data:`REPORT_S` 秒发一条 ``loc_stats`` 事件(累计 + 这一段),
L3 Shadow、L1 静止的现场统计直接用它,不用再从日志里抠。
任务完成率站点 ``runs`` 表里本来就有,这里不重复。
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

REPORT_S = 60.0
EVENT_KIND = "loc_stats"
#: 原因归类:取第一个冒号、括号、数字之前那段(「定位不可信:…」→「定位不可信」),免得数字把类拆散。
_CUT = re.compile(r"[::((0-9]")


def reason_class(why: str) -> str:
    head = _CUT.split(why, 1)[0].strip()
    return (head or why.strip() or "?")[:40]


class _Tally:
    def __init__(self) -> None:
        self.signed_s = 0.0
        self.withheld_s: Counter[str] = Counter()
        self.signed_ticks = 0
        self.revocations = 0                 # 签着 → 不签 的次数
        self.checks: dict[str, Counter[str]] = {"verify": Counter(), "renew": Counter()}
        self.check_s: dict[str, list[float]] = {"verify": [], "renew": []}

    def to_wire(self) -> dict[str, Any]:
        def dur(xs: list[float]) -> dict[str, Any]:
            if not xs:
                return {"n": 0}
            s = sorted(xs)
            return {"n": len(s), "max_s": round(s[-1], 2),
                    "p50_s": round(s[len(s) // 2], 2), "mean_s": round(sum(s) / len(s), 2)}
        return {
            "permit_signed_s": round(self.signed_s, 1),
            "permit_withheld_s": {k: round(v, 1) for k, v in self.withheld_s.most_common(12)},
            "permit_renewals": self.signed_ticks,
            "permit_revocations": self.revocations,
            "verify": dict(self.checks["verify"]), "verify_time": dur(self.check_s["verify"]),
            "renew": dict(self.checks["renew"]), "renew_time": dur(self.check_s["renew"]),
        }


class LocStats:
    def __init__(self, monotonic: Callable[[], float],
                 emit: Callable[[str, dict[str, Any]], Any] | None = None) -> None:
        self._mono = monotonic
        self._emit = emit
        self.total = _Tally()
        self.window = _Tally()
        self._last_t: float | None = None
        self._last_why: str | None = None
        self._since = monotonic()
        self._next_report = self._since + REPORT_S

    def permit(self, why: str) -> None:
        """每拍一次:``why`` 空 = 这拍签了(续签),非空 = 不签的原因。"""
        now = self._mono()
        if self._last_t is not None and self._last_why is not None:
            dt = max(0.0, now - self._last_t)
            for t in (self.total, self.window):
                if self._last_why:
                    t.withheld_s[reason_class(self._last_why)] += dt
                else:
                    t.signed_s += dt
        for t in (self.total, self.window):
            if not why:
                t.signed_ticks += 1
            elif self._last_why == "":
                t.revocations += 1
        self._last_t, self._last_why = now, why
        if now >= self._next_report:
            self.report()

    def check(self, kind: str, result: str, took_s: float) -> None:
        """一次核对(``kind`` = verify / renew)的结果(ok / rejected / stale / error / not_stopped)
        和耗时。"""
        for t in (self.total, self.window):
            t.checks.setdefault(kind, Counter())[result] += 1
            t.check_s.setdefault(kind, []).append(max(0.0, took_s))

    def snapshot(self) -> dict[str, Any]:
        now = self._mono()
        return {"uptime_s": round(now - self._since, 1), "window_s": REPORT_S,
                "total": self.total.to_wire(), "window": self.window.to_wire()}

    def report(self) -> None:
        snap = self.snapshot()
        self.window = _Tally()
        self._next_report = self._mono() + REPORT_S
        if self._emit is not None:
            try:
                self._emit(EVENT_KIND, snap)
            except Exception:                      # 统计上报坏了不许影响代理
                log.exception("定位统计上报失败")
