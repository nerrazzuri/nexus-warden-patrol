"""控制权识别与事件记录(Phase 6 现场准备,用户 12-04「控制权管理」P0)。

12-03 POC:15:13:38–15:17:40 厂家 App 端拿着控制权(不可抢占),两段约 5 m / 4.6 m 的运动都是 App
手动下发的;我方当时只能从旁路日志「接管被拒」看出来,代理没记、站点没有任何事件。

这里只做三件事,不做任何「抢回」(用户决定:自动抢回控制权不做):

1. **识别**:每拍读 HAL 的 ``control_status().held``(D1 Max 上来自旁路:SDK ``OnControlLost`` /
   ``TakeControlAck``;12-03 15:05:09 实测 App 接管后约 2 s 旁路报 ``held=0``)。读不到算「不知道」,
   按**没有控制权**处理(fail-closed)。
2. **联锁**:没有控制权(或不知道)时 :meth:`why` 给出原因;运动许可管理把它当成「暂时不签」——
   撤回许可、导航原地零速等、不接新任务。拿回来以后**先保持** :data:`REGAIN_HOLD_S` 秒再签,
   任务本身仍按安全规则(``on_control_lost``)暂停或中止,不会因为拿回控制权自己接着走。
3. **记录**:每次变化记一条日志、报一条站点事件 ``control_changed``(``{held, prev, reason,
   held_for_s, lost_count}``)。站点按事件原样入库(build 39 站点不校验事件类型)。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

#: 拿回控制权后先保持这么久(秒)再签运动许可(**暂定**):给人反应、给运控把对方最后一条指令走完。
REGAIN_HOLD_S = 3.0
#: 站点事件类型。
EVENT_KIND = "control_changed"


class ControlWatch:
    """控制权状态机:``None``(还没读过 / 读不到)、``True``(在我方)、``False``(不在我方)。"""

    def __init__(self, monotonic: Callable[[], float],
                 emit: Callable[[str, dict[str, Any]], Any] | None = None) -> None:
        self._mono = monotonic
        self._emit = emit
        self.held: bool | None = None
        self.reason = "还没读过控制权"
        self._since = monotonic()
        self._regained_at: float | None = None
        self.lost_count = 0

    def update(self, held: bool | None, reason: str = "") -> bool:
        """这一拍读到的控制权;变了就记日志、报事件,回 True。"""
        if held == self.held:
            return False
        now = self._mono()
        prev, dur = self.held, now - self._since
        self.held, self._since = held, now
        if held is True:
            self.reason = ""
            self._regained_at = now if prev is not None else None
            log.warning("控制权回到我方(之前%s %.1f s)", _name(prev), dur)
        else:
            self.lost_count += 1 if prev is True else 0
            self.reason = reason or ("HAL 报控制权不在我方" if held is False
                                     else "读不到控制权状态")
            self._regained_at = None
            log.warning("控制权%s:%s(之前%s %.1f s)", "不在我方" if held is False else "未知",
                        self.reason, _name(prev), dur)
        if self._emit is not None:
            try:
                self._emit(EVENT_KIND, {"held": held, "prev": prev, "reason": self.reason,
                                        "held_for_s": round(dur, 3),
                                        "lost_count": self.lost_count})
            except Exception:                    # 报不出去不许带走这一拍;日志里已经有了
                log.exception("control_changed 事件没报出去")
        return True

    def why(self) -> str:
        """现在不许签运动许可的原因;空串 = 控制权在我方且已保持够久。"""
        if self.held is None:
            return f"控制权未知({self.reason}),按没有处理"
        if self.held is False:
            return f"控制权不在我方({self.reason})"
        if self._regained_at is not None:
            left = self._regained_at + REGAIN_HOLD_S - self._mono()
            if left > 0:
                return (f"控制权刚拿回来,先保持 {REGAIN_HOLD_S:g} 秒(还有 {left:.1f} 秒,"
                        "暂定)再签许可")
            self._regained_at = None
        return ""

    def snapshot(self) -> dict[str, Any]:
        """给状态上报 / 现场卡核对用。"""
        return {"held": self.held, "reason": self.reason, "lost_count": self.lost_count,
                "for_s": round(self._mono() - self._since, 1)}


def _name(v: bool | None) -> str:
    return "在我方" if v is True else "不在我方" if v is False else "未知"
