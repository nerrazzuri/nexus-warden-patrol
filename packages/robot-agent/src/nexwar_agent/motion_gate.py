"""D74(第 7A 阶段):全自主动作的统一运动授权闸 —— 隔离实现,**默认关**(``NEXWAR_D74_GATE``)。

在 D55 公共契约(授权绑定目标 / 任务 / 代次 / 路线 / 会话 / 地图 / 执行端,有效期)上推广到**所有**
自主非零出口:控制器(``ctl``)、行为(``beh``)、代理自己的动作(``rotate`` / ``look`` / ``retreat`` /
``recovery`` / ``rejoin``)。规则:

- 每一拍非零自主速度都要带**声明**(:class:`Claim`:来源、动作种类、这一拍的扫掠 / 观测核验结论)。
  没声明 = 未知来源 → 拒。零速 / 停车**永远放行**,不经本闸判断。
- 授权两层:
  - **任务授权**(:class:`TaskGrant`)由任务层发:任务号、目标 / 路线摘要、地图摘要、定位会话、执行端
    代次、允许的动作种类和每种的**空间 / 幅度上限**、有效期;
  - **动作授权**(:class:`ActionGrant`)是动作开始时向本闸要的:只能是任务授权里列了的种类,范围不超过
    上限(以动作起点为心的半径、累计转角、累计位移),有效期更短。**没有通用绕行授权。**
- 每拍核:来源已知、授权在、没撤销、没到期(**本闸自己的单调钟**,不用仿真钟、不用 Nav2)、任务 /
  路线 / 地图 / 会话 / 执行端代次一致、定位有效、TF 新鲜、扫掠结论在且通过且验证器是认可的那几种、
  动作没出范围、命令不迟到。
- 任何上下文变化(取消、故障、会话、地图、执行端代次)→ 撤销**全部**授权(代次 +1)。撤销不依赖控制器。
- 续期:要带**新的**证据号;同一份证据重复用不延长有效期。
- 事件:每次签发 / 拒绝 / 撤销都记一条带事件号的记录(给 RES 注入与对账)。

本模块**不**证明物理执行(SDK 回执、时间对上的里程都不是);它只管「这拍能不能发出去」。
扫掠是否「完整车体」由调用方的验证器决定 —— 现在认可的验证器名单是 PROVISIONAL(见 D74 文档)。
"""

from __future__ import annotations

import contextvars
import math
import time
from dataclasses import dataclass, field
from typing import Any

#: 认可的来源 → 动作种类。``ctl`` / ``beh`` 走任务授权本身(沿路线),其余要动作授权。
SOURCES = ("ctl", "beh", "rotate", "look", "retreat", "recovery", "rejoin", "relative")
ACTION_KINDS = ("rotate", "look", "retreat", "recovery", "rejoin")

#: PROVISIONAL:现在代码里有的「这一拍安全吗」判断。都**不是**完整车体扫掠(D76 补)。
DEFAULT_VALIDATORS = frozenset({"guard", "guard+map", "rec_safe", "relative_obs"})

MAX_CMD_AGE_S = 0.3
TF_MAX_AGE_S = 0.35


@dataclass(frozen=True)
class Limits:
    radius_m: float           # 离动作起点最远多远
    yaw_rad: float            # 累计转角上限
    path_m: float             # 累计位移上限
    ttl_s: float              # 动作授权有效期


@dataclass(frozen=True)
class TaskGrant:
    gen: int
    task_id: str
    route_digest: str
    map_digest: str
    loc_session: Any
    exec_epoch: Any
    actions: dict[str, Limits]
    issued: float
    expires: float
    evidence: str


@dataclass
class ActionGrant:
    gen: int
    task_gen: int
    kind: str
    origin_xy: tuple[float, float]
    origin_yaw: float
    limits: Limits
    issued: float
    expires: float
    yaw_used: float = 0.0
    path_used: float = 0.0
    last: tuple[float, float, float] | None = None


@dataclass(frozen=True)
class Claim:
    """出口在发这一拍之前写下的声明。"""
    source: str                               # SOURCES 之一
    task_id: str | None
    route_digest: str | None
    action_gen: int | None                    # 动作类要带动作授权代次
    sweep: tuple[str, bool] | None            # (验证器名, 通过?);None = 没核
    made_at: float                            # 本闸单调钟:声明时刻


@dataclass(frozen=True)
class Context:
    map_digest: str | None
    loc_session: Any
    exec_epoch: Any
    loc_valid: bool
    tf_age_s: float | None


@dataclass(frozen=True)
class Verdict:
    ok: bool
    code: str = ""
    why: str = ""
    event: int = 0


#: 出口写声明用的上下文变量(跟 D67 的 note 一样,同一个 asyncio 任务里一路传到统一出口)
CLAIM: contextvars.ContextVar[Claim | None] = contextvars.ContextVar("nexwar_d74_claim",
                                                                    default=None)


@dataclass
class MotionGate:
    clock: Any = time.monotonic
    validators: frozenset[str] = DEFAULT_VALIDATORS
    gen: int = 0
    task: TaskGrant | None = None
    actions: dict[int, ActionGrant] = field(default_factory=dict)
    ctx: Context | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    _evidence_seen: set[str] = field(default_factory=set)
    counts: dict[str, int] = field(default_factory=dict)

    # ------------------------------------------------------------- 事件

    def _ev(self, etype: str, **kw: Any) -> int:
        eid = len(self.events) + 1
        self.events.append({"id": eid, "t": self.clock(), "kind": etype, **kw})
        if len(self.events) > 20000:
            del self.events[:10000]
        return eid

    def _no(self, code: str, why: str, claim: Claim | None) -> Verdict:
        self.counts[code] = self.counts.get(code, 0) + 1
        eid = self._ev("reject", code=code, why=why,
                       source=None if claim is None else claim.source)
        return Verdict(False, code, why, eid)

    # ------------------------------------------------------------- 上下文与撤销

    def set_context(self, ctx: Context) -> None:
        """地图 / 会话 / 执行端代次变了 → 撤销全部。定位有效性、TF 年龄每拍核,不撤销。"""
        old = self.ctx
        self.ctx = ctx
        if old is not None and (old.map_digest, old.loc_session, old.exec_epoch) != \
                (ctx.map_digest, ctx.loc_session, ctx.exec_epoch):
            self.revoke_all("上下文变了(地图 / 定位会话 / 执行端代次)")

    def revoke_all(self, why: str) -> int:
        self.gen += 1
        self.task = None
        self.actions.clear()
        return self._ev("revoke_all", why=why, gen=self.gen)

    # ------------------------------------------------------------- 签发

    def issue_task(self, *, task_id: str, route_digest: str, actions: dict[str, Limits],
                   ttl_s: float, evidence: str) -> TaskGrant | None:
        """任务层调:上下文必须在、定位有效;证据号不能用过。"""
        c = self.ctx
        if c is None or not c.loc_valid or c.map_digest is None:
            self._ev("issue_refused", why="上下文不全或定位无效", task_id=task_id)
            return None
        if evidence in self._evidence_seen:
            self._ev("issue_refused", why="证据号重复用", task_id=task_id)
            return None
        bad = [k for k in actions if k not in ACTION_KINDS]
        if bad:
            self._ev("issue_refused", why=f"不认识的动作种类 {bad}", task_id=task_id)
            return None
        self._evidence_seen.add(evidence)
        self.gen += 1
        now = self.clock()
        self.task = TaskGrant(self.gen, task_id, route_digest, c.map_digest, c.loc_session,
                              c.exec_epoch, dict(actions), now, now + ttl_s, evidence)
        self.actions.clear()
        self._ev("issue_task", gen=self.gen, task_id=task_id)
        return self.task

    def renew_task(self, *, evidence: str, ttl_s: float) -> bool:
        """续期要新的证据号;同一份证据不能续两次。"""
        t = self.task
        if t is None or evidence in self._evidence_seen or self.clock() > t.expires:
            self._ev("renew_refused", why="没有任务授权 / 证据重复 / 已过期")
            return False
        self._evidence_seen.add(evidence)
        self.task = TaskGrant(t.gen, t.task_id, t.route_digest, t.map_digest, t.loc_session,
                              t.exec_epoch, t.actions, t.issued, self.clock() + ttl_s, evidence)
        return True

    def cancel_task(self, task_id: str) -> None:
        if self.task is not None and self.task.task_id == task_id:
            self.revoke_all(f"任务 {task_id} 结束 / 取消")

    def request_action(self, kind: str, pose: tuple[float, float, float]) -> ActionGrant | None:
        """动作开始时要授权。只给任务授权里列了的种类,范围用任务授权写的上限。"""
        t = self.task
        if t is None or kind not in t.actions or self.clock() > t.expires:
            self._ev("action_refused", kind=kind,
                     why="没有任务授权" if t is None else "任务授权没列这种动作或已过期")
            return None
        lim = t.actions[kind]
        self.gen += 1
        now = self.clock()
        # 自己的有效期;任务授权过期 / 撤销时动作授权跟着失效(每拍先核任务授权)
        g = ActionGrant(self.gen, t.gen, kind, (pose[0], pose[1]), pose[2], lim, now,
                        now + lim.ttl_s, last=pose)
        self.actions[g.gen] = g
        self._ev("issue_action", gen=g.gen, kind=kind)
        return g

    # ------------------------------------------------------------- 每拍

    def check(self, vx: float, vy: float, wz: float, claim: Claim | None,
              pose: tuple[float, float, float] | None) -> Verdict:
        if vx == 0.0 and vy == 0.0 and wz == 0.0:
            return Verdict(True)                         # 零速 / 停车永远放行
        now = self.clock()
        if claim is None or claim.source not in SOURCES:
            return self._no("unknown_source", "非零速度没有来源声明", claim)
        if now - claim.made_at > MAX_CMD_AGE_S or claim.made_at > now + 1e-6:
            return self._no("stale_cmd", f"命令声明于 {now - claim.made_at:.2f} s 前(迟到)",
                            claim)
        c = self.ctx
        if c is None:
            return self._no("no_context", "没有上下文", claim)
        if not c.loc_valid:
            return self._no("loc_invalid", "定位无效", claim)
        if c.tf_age_s is None or c.tf_age_s > TF_MAX_AGE_S:
            return self._no("tf_stale", f"TF 太旧({c.tf_age_s})", claim)
        t = self.task
        if t is None:
            return self._no("no_grant", "没有任务授权", claim)
        if now > t.expires:
            return self._no("expired", "任务授权过期", claim)
        if (t.map_digest, t.loc_session, t.exec_epoch) != \
                (c.map_digest, c.loc_session, c.exec_epoch):
            return self._no("context_mismatch", "授权的地图 / 会话 / 执行端代次跟现在不一样",
                            claim)
        if claim.task_id != t.task_id:
            return self._no("wrong_task", f"声明的任务 {claim.task_id},授权的是 {t.task_id}",
                            claim)
        if claim.sweep is None:
            return self._no("no_validator", "这一拍没有扫掠 / 观测核验", claim)
        vname, vok = claim.sweep
        if vname not in self.validators:
            return self._no("validator_not_accepted", f"验证器 {vname} 不在认可名单", claim)
        if not vok:
            return self._no("sweep_failed", f"{vname} 判这一拍不安全", claim)
        if claim.source in ("ctl", "beh", "relative"):
            if claim.source != "relative" and claim.route_digest != t.route_digest:
                return self._no("wrong_route", "声明的路线跟授权的不一样", claim)
            return Verdict(True, event=0)
        g = self.actions.get(claim.action_gen or -1)
        if g is None or g.task_gen != t.gen:
            return self._no("no_action_grant", f"{claim.source} 没有有效的动作授权", claim)
        if g.kind != claim.source:
            return self._no("wrong_action", f"动作授权是 {g.kind},这一拍是 {claim.source}", claim)
        if now > g.expires:
            return self._no("action_expired", f"{g.kind} 动作授权过期", claim)
        if pose is None:
            return self._no("no_pose", "没有位姿,核不了动作范围", claim)
        if g.last is not None:
            g.path_used += math.dist(g.last[:2], pose[:2])
            g.yaw_used += abs(math.remainder(pose[2] - g.last[2], math.tau))
        g.last = pose
        lim = g.limits
        if math.dist(g.origin_xy, pose[:2]) > lim.radius_m:
            return self._no("action_out_of_area", f"{g.kind} 离起点超过 {lim.radius_m} m", claim)
        if g.yaw_used > lim.yaw_rad:
            return self._no("action_yaw_exceeded", f"{g.kind} 累计转角超过上限", claim)
        if g.path_used > lim.path_m:
            return self._no("action_path_exceeded", f"{g.kind} 累计位移超过上限", claim)
        return Verdict(True)
