"""D86(第 7A.1 阶段):站点的**任务恢复授权**服务 —— 独立于派单,隔离,默认不接。

只做一件事:收代理的 :class:`~nexwar_contract.recovery.RecoveryRequest`,按规矩签
:class:`~nexwar_contract.recovery.RecoveryGrant`,或者回
:class:`~nexwar_contract.recovery.RecoveryRefusal`。
每个决定写进自己的 sqlite 审计表(站点重启以后照样防重放)。

规矩(都不过就拒,码见 :data:`CODES`):

- 申请里的站点 / 机器人身份要跟收到它的通道一致(``channel_robot``);
- 故障分类只认 ``exec_restart`` / ``comm_loss``;
  致命 / 未知 / 失控 / 失联、锁存没清 → ``manual_only``(管理员也不能用这条路绕过锁存);
- 旧任务要还有效(调用方给 ``task_active``):取消 / 结束了的不恢复;
- 停稳证据要新鲜:最近一条实测反馈 ≤ 300 ms,持续停稳 ≥ 500 ms(PROVISIONAL,跟 D75 同数);
- 健康:定位、地图、TF、控制权都要报好;
- ``request_id`` 用过 → ``replay``;
- 同一台机器人、同一个执行端代次、同一个旧任务**拒过一次**,状态没变(同样的故障 / 停稳 / 健康)
  再来 → ``refused_before``:拒绝不许自动重试绕过,要人看过原因、状态真变了再申请。

签出来的是**新**任务号(旧任务不续)、绑新执行端代次 / 地图 / 会话 / 路线、允许的动作、一次性 nonce、
期限。站点的授权**不替代**代理本地的安全证据。
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nexwar_contract.recovery import (
    MANUAL_ONLY,
    RECOVERABLE,
    RecoveryGrant,
    RecoveryRefusal,
    RecoveryRequest,
)

STILL_FB_MAX_MS = 300
STILL_HOLD_MIN_MS = 500
HEALTH_KEYS = ("loc", "map", "tf", "control")
CODES = ("identity", "manual_only", "task_closed", "not_still", "health", "replay",
         "refused_before", "unknown_fault")


@dataclass
class RecoveryAuthority:
    db_path: Path | str
    site_id: str
    seed: bytes                                     # 站点签名私钥(测试用临时生成的)
    now: Callable[[], float] = time.time
    ttl_s: float = 30.0
    site_instance: str = field(default_factory=lambda: "site-" + secrets.token_hex(6))
    _db: sqlite3.Connection = field(init=False)

    def __post_init__(self) -> None:
        self._db = sqlite3.connect(str(self.db_path))
        self._db.execute("""CREATE TABLE IF NOT EXISTS recovery_audit (
            id INTEGER PRIMARY KEY, at REAL, site_instance TEXT, robot_id TEXT, request_id TEXT,
            old_task_id TEXT, exec_epoch TEXT, state_key TEXT, decision TEXT, code TEXT,
            why TEXT, grant_id TEXT, task_id TEXT, raw TEXT)""")
        self._db.execute("CREATE INDEX IF NOT EXISTS ra_req ON recovery_audit(request_id)")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def _state_key(r: RecoveryRequest) -> str:
        still_ok = (r.still_fb_age_ms <= STILL_FB_MAX_MS
                    and r.still_hold_ms >= STILL_HOLD_MIN_MS)
        return json.dumps([r.robot_id, r.exec_epoch, r.old_task_id, r.fault, r.latched,
                           sorted(r.health.items()), r.map_digest, r.loc_session, still_ok])

    def _audit(self, r: RecoveryRequest, decision: str, code: str = "", why: str = "",
               grant: RecoveryGrant | None = None) -> None:
        self._db.execute(
            "INSERT INTO recovery_audit(at, site_instance, robot_id, request_id, old_task_id,"
            " exec_epoch, state_key, decision, code, why, grant_id, task_id, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.now(), self.site_instance, r.robot_id, r.request_id, r.old_task_id,
             r.exec_epoch, self._state_key(r), decision, code, why,
             grant.grant_id if grant else None, grant.task_id if grant else None,
             json.dumps(r.to_wire(), ensure_ascii=False)))
        self._db.commit()

    def _no(self, r: RecoveryRequest, code: str, why: str) -> RecoveryRefusal:
        self._audit(r, "refused", code, why)
        return RecoveryRefusal(r.request_id, code, why)

    def decide(self, r: RecoveryRequest, *, channel_robot: str, task_active: bool,
               actions: tuple[str, ...] = ()) -> RecoveryGrant | RecoveryRefusal:
        if r.site_id != self.site_id or r.robot_id != channel_robot:
            return self._no(r, "identity", f"申请自称 {r.site_id}/{r.robot_id},"
                                           f"通道是 {self.site_id}/{channel_robot}")
        if self._db.execute("SELECT 1 FROM recovery_audit WHERE request_id=?",
                            (r.request_id,)).fetchone():
            return self._no(r, "replay", "这个申请号用过了(重放)")
        if self._db.execute(
                "SELECT 1 FROM recovery_audit WHERE decision='refused' AND state_key=?"
                " AND code NOT IN ('replay','identity')", (self._state_key(r),)).fetchone():
            return self._no(r, "refused_before", "同一状态拒过:不许自动重试绕过,要人看过原因")
        if r.latched or r.fault in MANUAL_ONLY:
            return self._no(r, "manual_only", f"故障 {r.fault} / 锁存:只能人工处理,这条路不放行")
        if r.fault not in RECOVERABLE:
            return self._no(r, "unknown_fault", f"故障分类 {r.fault!r} 不认识:按不可恢复")
        if not task_active:
            return self._no(r, "task_closed", f"旧任务 {r.old_task_id} 已取消 / 结束:不恢复")
        if r.still_fb_age_ms > STILL_FB_MAX_MS or r.still_hold_ms < STILL_HOLD_MIN_MS:
            return self._no(r, "not_still", f"停稳证据不够(反馈 {r.still_fb_age_ms} ms 前,"
                                            f"停稳 {r.still_hold_ms} ms)")
        bad = [k for k in HEALTH_KEYS if not r.health.get(k, False)]
        if bad:
            return self._no(r, "health", f"这些没报好:{bad}")
        g = RecoveryGrant(
            site_id=self.site_id, site_instance=self.site_instance, robot_id=r.robot_id,
            request_id=r.request_id, grant_id="rg-" + secrets.token_hex(6),
            task_id="task-r" + secrets.token_hex(6), old_task_id=r.old_task_id,
            route_digest=r.route_digest, actions=tuple(actions), exec_epoch=r.exec_epoch,
            map_digest=r.map_digest, loc_session=r.loc_session,
            nonce=secrets.token_hex(12), ttl_s=self.ttl_s,
            reason=f"{r.fault} 后站点恢复授权").signed(self.seed)
        self._audit(r, "granted", grant=g)
        return g

    def audit_rows(self) -> list[dict[str, Any]]:
        cur = self._db.execute("SELECT at, site_instance, robot_id, request_id, decision, code,"
                               " grant_id, task_id FROM recovery_audit ORDER BY id")
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
