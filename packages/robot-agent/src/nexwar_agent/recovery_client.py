"""D86(第 7A.1 阶段):代理这一头的任务恢复 —— **只申请 + 本地核**,不自己签。隔离,默认不接。

- :meth:`RecoveryClient.build`:从运动授权闸的现状(故障、锁存、实测停稳、上下文)拼一个
  :class:`~nexwar_contract.recovery.RecoveryRequest`。每次新 ``request_id``。
- :meth:`RecoveryClient.accept`:站点回来的授权要过本地核验 —— 验签(钉死的站点公钥)、是不是自己
  在等的申请、站点 / 机器人身份、执行端代次 / 地图 / 会话**还是不是现在的**、nonce 没用过、没过期
  (按代理自己的单调钟,从收到时算)。过了先存着,等站点按 ``task_id`` 派新任务。
- :meth:`RecoveryClient.token_for`:闸要签这个新任务、又处在「要重授权」状态时,拿存着的授权换成
  D75 的 ``ReauthToken``(签发方 ``task_layer``)。**一次性**:闸签成了(:meth:`consumed`)就删。

站点的授权**不替代**本地安全证据:换出来的令牌只让闸签任务授权,D85 每拍照样核。
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexwar_agent import motion_gate as M
from nexwar_contract.recovery import RecoveryGrant, RecoveryRequest


@dataclass
class RecoveryClient:
    site_id: str
    robot_id: str
    site_pub: bytes                                  # 钉死的站点公钥
    mono: Callable[[], float]
    outstanding: dict[str, RecoveryRequest] = field(default_factory=dict)
    held: dict[str, tuple[RecoveryGrant, float]] = field(default_factory=dict)   # task_id → 授权
    used_nonces: set[str] = field(default_factory=set)
    log: list[dict[str, Any]] = field(default_factory=list)

    def build(self, mg: M.MotionGate, *, old_task_id: str, route_digest: str,
              health: dict[str, bool]) -> RecoveryRequest | None:
        c = mg.ctx
        if c is None or c.exec_epoch is None or c.map_digest is None or c.loc_session is None:
            self.log.append({"kind": "build_refused", "why": "上下文不全,不申请"})
            return None
        now = mg.clock()
        hold = 0 if mg._still_since is None else int((now - mg._still_since) * 1000)
        fb = 10**6 if mg._fb_at is None else int(max(0.0, now - mg._fb_at) * 1000)
        fault = mg.fault if mg.fault != "none" else "exec_restart"
        r = RecoveryRequest(self.site_id, self.robot_id, "rq-" + secrets.token_hex(6), old_task_id,
                            route_digest, fault, mg.latched, str(c.exec_epoch), c.map_digest,
                            int(c.loc_session), hold, fb, dict(health))
        self.outstanding[r.request_id] = r
        self.log.append({"kind": "request", "id": r.request_id})
        return r

    def accept(self, g: RecoveryGrant, mg: M.MotionGate) -> str:
        """本地核验;过了回空串并存着,不过回原因。"""
        why = self._why(g, mg)
        self.log.append({"kind": "grant_refused" if why else "grant_held", "id": g.grant_id,
                         "why": why})
        if not why:
            self.outstanding.pop(g.request_id, None)
            self.held[g.task_id] = (g, self.mono())
        return why

    def _why(self, g: RecoveryGrant, mg: M.MotionGate) -> str:
        if not g.verify(self.site_pub):
            return "签名不对(不是钉死的站点密钥签的,或者内容被改过)"
        if g.request_id not in self.outstanding:
            return "不是在等的申请(重放 / 旧申请 / 别人的)"
        r = self.outstanding[g.request_id]
        if (g.site_id, g.robot_id) != (self.site_id, self.robot_id):
            return "站点 / 机器人身份不对"
        if g.old_task_id != r.old_task_id or g.route_digest != r.route_digest:
            return "授权的旧任务 / 路线不是申请的那个"
        if g.nonce in self.used_nonces:
            return "nonce 用过(重放)"
        c = mg.ctx
        if c is None or (g.exec_epoch, g.map_digest, g.loc_session) != (
                str(c.exec_epoch), c.map_digest, c.loc_session):
            return "执行端代次 / 地图 / 会话已经变了(授权过时)"
        if mg.latched or mg.fault in M.MANUAL_FAULTS:
            return "本地有锁存 / 不可恢复的故障"
        return ""

    def token_for(self, task_id: str, route_digest: str, mg: M.MotionGate) -> M.ReauthToken | None:
        h = self.held.get(task_id)
        if h is None:
            return None
        g, at = h
        if self.mono() - at > g.ttl_s:
            self.held.pop(task_id, None)
            self.log.append({"kind": "grant_expired", "id": g.grant_id})
            return None
        if g.route_digest != route_digest:
            self.log.append({"kind": "grant_route_mismatch", "id": g.grant_id})
            return None
        return M.ReauthToken(
            issuer=mg.task_layer_id, task_id=task_id, route_digest=route_digest,
            exec_epoch=g.exec_epoch, map_digest=g.map_digest,
            loc_session=g.loc_session, nonce=g.nonce,
            expires=mg.clock() + max(0.0, g.ttl_s - (self.mono() - at)),
            reason=f"站点 {g.site_instance} 授权 {g.grant_id}")

    def consumed(self, task_id: str) -> None:
        """闸用这份授权签成了:一次性,删掉、记 nonce。"""
        h = self.held.pop(task_id, None)
        if h is not None:
            self.used_nonces.add(h[0].nonce)
            self.log.append({"kind": "grant_used", "id": h[0].grant_id})

    def revoke_all(self) -> None:
        """执行端又变了 / 任务取消:存着的授权全部作废。"""
        for tid, (g, _) in list(self.held.items()):
            self.log.append({"kind": "grant_dropped", "id": g.grant_id})
            self.held.pop(tid, None)
