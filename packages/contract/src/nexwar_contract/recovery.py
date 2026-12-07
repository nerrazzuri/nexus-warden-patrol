"""D86(第 7A.1 阶段):执行端重启 / 失联后的**任务恢复授权** —— 站点签,代理只申请 + 本地核。隔离。

流程(指令 7A.1 §9):

1. 执行端代次变了:代理撤掉全部运动授权、保持停车;重连、核健康 / 地图 / TF / 定位 / 控制权;
   **不动**的情况下重新规划。
2. 代理发 :class:`RecoveryRequest`(带实测停稳证据、故障分类、新执行端代次、地图 / 会话 / 路线)。
   正常重连**不等于**授权。
3. 站点的恢复服务(独立于派单)核:旧任务还有效吗、故障分类允许恢复吗、停稳证据新鲜吗、
   身份对吗、是不是重放 —— 签 :class:`RecoveryGrant`(Ed25519),或者回 :class:`RecoveryRefusal`。
   每个决定都持久审计。拒了**不许**自动重试绕过:状态没变的同一个申请再来照样拒。
4. 代理本地再核一遍(验签、代次 / 地图 / 会话还是不是现在的、没过期、nonce 没用过),换成 D75 的
   ``ReauthToken`` 交给运动授权闸。站点的授权**不替代**本地安全证据(D85 每拍照样核)。

致命 / 未知 / 失控 / 锁存没清 / 失联:**不许**自动恢复,管理员也不能用这条路绕过锁存。
"""

from __future__ import annotations

import base64
import json
from dataclasses import asdict, dataclass, field
from typing import Any

from nexwar_contract import ed25519
from nexwar_contract.errors import ContractError

SCHEMA = "nexwar.recovery/1"
RECOVERABLE = ("exec_restart", "comm_loss")
MANUAL_ONLY = ("fatal", "unknown", "runaway", "lost_contact")


def _canon(d: dict[str, Any]) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@dataclass(frozen=True)
class RecoveryRequest:
    site_id: str
    robot_id: str
    request_id: str                       # 代理每次申请新生成;站点拿它防重放
    old_task_id: str
    route_digest: str
    fault: str
    latched: bool
    exec_epoch: str                       # 新的执行端代次
    map_digest: str
    loc_session: int
    still_hold_ms: int                    # 实测停稳持续了多久
    still_fb_age_ms: int                  # 最近一条实测运动反馈多旧
    health: dict[str, bool] = field(default_factory=dict)   # loc / map / tf / control
    schema: str = SCHEMA

    def to_wire(self) -> dict[str, Any]:
        return asdict(self)


def parse_request(d: Any) -> RecoveryRequest:
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ContractError("恢复申请:schema 不对")
    try:
        r = RecoveryRequest(**d)
    except TypeError as e:
        raise ContractError(f"恢复申请:字段不对({e})") from None
    for k in ("site_id", "robot_id", "request_id", "old_task_id", "route_digest", "fault",
              "exec_epoch", "map_digest"):
        v = getattr(r, k)
        if not isinstance(v, str) or not v or len(v) > 128:
            raise ContractError(f"恢复申请:{k} 要是非空字符串")
    for k in ("loc_session", "still_hold_ms", "still_fb_age_ms"):
        v = getattr(r, k)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ContractError(f"恢复申请:{k} 要是非负整数")
    if not isinstance(r.latched, bool) or not isinstance(r.health, dict) or not all(
            isinstance(k, str) and isinstance(v, bool) for k, v in r.health.items()):
        raise ContractError("恢复申请:latched / health 格式不对")
    return r


@dataclass(frozen=True)
class RecoveryGrant:
    site_id: str
    site_instance: str                    # 站点这一次启动的身份(站点重启就换)
    robot_id: str
    request_id: str
    grant_id: str
    task_id: str                          # **新**任务号:旧任务不续,按新任务执行
    old_task_id: str
    route_digest: str
    actions: tuple[str, ...]              # 允许的动作种类(空 = 只许按路线走)
    exec_epoch: str
    map_digest: str
    loc_session: int
    nonce: str
    ttl_s: float
    reason: str
    sig: str = ""
    schema: str = SCHEMA

    def body(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("sig")
        d["actions"] = list(self.actions)
        return d

    def signed(self, seed: bytes) -> RecoveryGrant:
        s = base64.b64encode(ed25519.sign(seed, _canon(self.body()))).decode()
        return RecoveryGrant(**{**self.body(), "actions": self.actions, "sig": s})

    def verify(self, pub: bytes) -> bool:
        try:
            return ed25519.verify(pub, _canon(self.body()), base64.b64decode(self.sig))
        except (ValueError, TypeError):
            return False

    def to_wire(self) -> dict[str, Any]:
        return {**self.body(), "sig": self.sig}


def parse_grant(d: Any) -> RecoveryGrant:
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ContractError("恢复授权:schema 不对")
    try:
        g = RecoveryGrant(**{**d, "actions": tuple(d.get("actions") or ())})
    except TypeError as e:
        raise ContractError(f"恢复授权:字段不对({e})") from None
    if not isinstance(g.ttl_s, (int, float)) or isinstance(g.ttl_s, bool) or not 0 < g.ttl_s <= 120:
        raise ContractError("恢复授权:ttl_s 要在 (0, 120] 秒")
    return g


@dataclass(frozen=True)
class RecoveryRefusal:
    request_id: str
    code: str
    why: str
    schema: str = SCHEMA

    def to_wire(self) -> dict[str, Any]:
        return asdict(self)
