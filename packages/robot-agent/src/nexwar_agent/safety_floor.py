"""D80(第 7A 阶段):不可降级的安全底线 + 隔离救援边界 —— 离线原型(没接线,默认不用)。

**一、安全底线(防回滚降级)**

- 底线账本 :class:`FloorLedger`:只追加、逐条哈希链;记「这台机器人见过的最高安全底线级别」、锁存、
  故障实例。**不能**用旧备份覆盖:恢复时备份的链必须是当前链的前缀,否则拒(新故障历史不丢)。
- 软件启动时声明自己实现的底线级别(``floor_level``);低于账本里记过的最高级别 → 禁自主
  (只准零速 / 人工)。版本不明 → 同样禁。
- **应用内检查挡不住任意降级**:旧软件可以根本不读这本账。所以真正的阻断要在系统外层 / 部署层
  (签名启动链、部署器拒装低于底线的包、账本放在旧软件写不了的分区)。这里只给应用内那一半和
  反例,外层那一半是设计要求(见文档),**没有**在本仓库实现。

**二、救援边界**

- 不明硬件故障 / 致命 / 急停 / 制动或控制权不明 / 故障来源过期 → **禁止**我方救援运动;零速永远放行。
- 只在「确认健康 + 定位丢失」这类明确情形,管理员单独授权、现场视线确认、按住才走(心跳)、
  短租约、限时限距、只在已证的相对空间里动;松手 / 断流 / 超时 → 停;全程审计;**不解锁、
  不续旧任务**。厂家外部控制不在我方能力内,不抢权。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any


def _h(prev: str, body: dict[str, Any]) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, ensure_ascii=False))
                          .encode()).hexdigest()


@dataclass
class FloorLedger:
    entries: list[dict[str, Any]] = field(default_factory=list)

    @property
    def head(self) -> str:
        return self.entries[-1]["h"] if self.entries else "genesis"

    def append(self, kind: str, **kw: Any) -> dict[str, Any]:
        body = {"kind": kind, **kw}
        e = {**body, "prev": self.head, "h": _h(self.head, body)}
        self.entries.append(e)
        return e

    def verify(self) -> bool:
        prev = "genesis"
        for e in self.entries:
            body = {k: v for k, v in e.items() if k not in ("prev", "h")}
            if e["prev"] != prev or e["h"] != _h(prev, body):
                return False
            prev = e["h"]
        return True

    def max_floor(self) -> int:
        return max((e["level"] for e in self.entries if e["kind"] == "floor"), default=0)

    def latched(self) -> bool:
        st = False
        for e in self.entries:
            if e["kind"] == "latch":
                st = True
            elif e["kind"] == "latch_clear":
                st = False
        return st

    def restore(self, backup: list[dict[str, Any]]) -> str:
        """备份恢复:只接受**当前链的延长**(当前是备份的前缀)。旧备份 / 分叉 → 拒,不丢新历史。"""
        b = FloorLedger(list(backup))
        if not b.verify():
            return "备份链校验不过"
        n = len(self.entries)
        if len(backup) < n or [e["h"] for e in backup[:n]] != [e["h"] for e in self.entries]:
            return "备份不包含当前账本的全部历史(旧备份 / 分叉):拒,不覆盖新故障历史"
        self.entries = list(backup)
        return ""


def autonomy_allowed(ledger: FloorLedger, sw_floor: int | None) -> tuple[bool, str]:
    """软件声明的底线级别 vs 账本:低了 / 不明 / 账本坏 / 锁存 → 禁自主。"""
    if not ledger.verify():
        return False, "底线账本校验不过"
    if sw_floor is None:
        return False, "软件没声明安全底线级别(版本不明)"
    if sw_floor < ledger.max_floor():
        return False, f"软件底线 {sw_floor} 低于这台机器人记过的 {ledger.max_floor()}(降级)"
    if ledger.latched():
        return False, "锁存未清"
    return True, ""


# ---------------------------------------------------------------- 救援

#: 救援边界(PROVISIONAL,不是标定安全速度;D64 普通遥控 0.3 m/s / 0.5 rad/s 也只是上限,不是标定)
RESCUE_V, RESCUE_W = 0.15, 0.3
RESCUE_LEASE_S, RESCUE_HB_S = 20.0, 0.3
RESCUE_DIST_M, RESCUE_YAW = 1.0, math.pi / 2

BLOCKING = ("unknown_hw", "fatal", "estop", "brake_unknown", "control_unknown", "fault_stale",
            "vendor_control")


@dataclass
class RescueLease:
    admin: str
    witness_los: bool
    situation: str                 # 只允许 "healthy_loc_lost"
    issued: float
    start: tuple[float, float, float]
    space_radius_m: float          # 已证的相对自由空间半径(相对观测证明,D77 口径)
    last_hb: float = 0.0
    moved_m: float = 0.0
    yawed: float = 0.0
    last_pose: tuple[float, float, float] | None = None
    ended: str = ""
    audit: list[dict[str, Any]] = field(default_factory=list)


def grant_rescue(*, admin: str | None, witness_los: bool, situation: str,
                 conditions: set[str], now: float, pose: tuple[float, float, float],
                 space_radius_m: float) -> tuple[RescueLease | None, str]:
    bad = sorted(conditions & set(BLOCKING))
    if bad:
        return None, f"有 {bad}:禁止我方救援运动(只准零速)"
    if not admin:
        return None, "要管理员单独授权"
    if not witness_los:
        return None, "要现场视线确认"
    if situation != "healthy_loc_lost":
        return None, f"情形 {situation!r} 不在允许的救援情形里"
    if space_radius_m <= 0:
        return None, "没有已证的相对自由空间"
    lease = RescueLease(admin, witness_los, situation, now, pose, space_radius_m, last_hb=now,
                        last_pose=pose)
    lease.audit.append({"t": now, "ev": "grant", "admin": admin})
    return lease, ""


def rescue_cmd(lease: RescueLease, *, now: float, held: bool, stream_ok: bool,
               pose: tuple[float, float, float], vx: float, wz: float,
               conditions: set[str]) -> tuple[float, float, str]:
    """每拍:不满足就停(返回零速 + 原因,租约结束)。满足就按上限截。不碰任务、不解锁存。"""
    def stop(why: str) -> tuple[float, float, str]:
        if not lease.ended:
            lease.ended = why
            lease.audit.append({"t": now, "ev": "end", "why": why})
        return 0.0, 0.0, why

    if lease.ended:
        return 0.0, 0.0, lease.ended
    if conditions & set(BLOCKING):
        return stop(f"出现 {sorted(conditions & set(BLOCKING))}")
    if not held:
        return stop("松手")
    if not stream_ok or now - lease.last_hb > RESCUE_HB_S:
        return stop("心跳 / 流断")
    if now - lease.issued > RESCUE_LEASE_S:
        return stop("租约到期")
    lp = lease.last_pose or pose
    lease.moved_m += math.hypot(pose[0] - lp[0], pose[1] - lp[1])
    lease.yawed += abs(math.remainder(pose[2] - lp[2], math.tau))
    lease.last_pose = pose
    lease.last_hb = now
    if lease.moved_m > RESCUE_DIST_M or lease.yawed > RESCUE_YAW:
        return stop("超出救援距离 / 转角")
    if math.hypot(pose[0] - lease.start[0], pose[1] - lease.start[1]) > lease.space_radius_m:
        return stop("出了已证的相对空间")
    v = max(-RESCUE_V, min(RESCUE_V, vx))
    w = max(-RESCUE_W, min(RESCUE_W, wz))
    return v, w, ""
