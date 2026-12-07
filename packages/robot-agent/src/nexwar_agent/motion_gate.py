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

#: D85 严格模式认可的验证器:**只有**「D76 完整车体扫掠 + 独立观测覆盖」两样都过。旧的
#: guard / rec_safe / relative_obs 不算生产安全证据(指令 7A.1 §2)。
STRICT_VALIDATORS = frozenset({"corridor_sweep+obs"})
#: D85:声明绑的位姿跟闸这一拍拿到的位姿最多差多少(PROVISIONAL)
BIND_POSE_M, BIND_YAW_RAD = 0.05, math.radians(3.0)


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


FAULT_CLASSES = ("none", "exec_restart", "comm_loss", "fatal", "unknown", "runaway")
MANUAL_FAULTS = ("fatal", "unknown", "runaway")
#: 停稳判据(PROVISIONAL 台架值):实测速度低于阈值、反馈新鲜,连续保持
STILL_V, STILL_W, STILL_HOLD_S, STILL_FB_MAX_AGE_S = 0.02, 0.05, 0.5, 0.3


@dataclass(frozen=True)
class ReauthToken:
    """D75:任务层(独立身份)对「这个任务在新执行端代次上继续」的显式确认。一次性(nonce)、有时效、
    绑定任务 / 路线 / 新代次 / 地图 / 会话;``reason`` 进审计。"""
    issuer: str
    task_id: str
    route_digest: str
    exec_epoch: Any
    map_digest: str
    loc_session: int
    nonce: str
    expires: float
    reason: str = ""


@dataclass(frozen=True)
class Claim:
    """出口在发这一拍之前写下的声明。"""
    source: str                               # SOURCES 之一
    task_id: str | None
    route_digest: str | None
    action_gen: int | None                    # 动作类要带动作授权代次
    sweep: tuple[str, bool] | None            # (验证器名, 通过?);None = 没核
    made_at: float                            # 本闸单调钟:声明时刻
    exec_epoch: Any = None                    # D75:出口知道的执行端代次(None = 不知道,不核)
    # ---- D85 严格模式:声明要绑本次命令、算核验时用的位姿、观测版本
    cmd_id: int | None = None
    pose_at: tuple[float, float, float] | None = None
    obs_ver: Any = None


@dataclass(frozen=True)
class Context:
    map_digest: str | None
    loc_session: Any
    exec_epoch: Any
    loc_valid: bool
    tf_age_s: float | None
    obs_ver: Any = None                       # D85:当前观测版本(严格模式要有)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    code: str = ""
    why: str = ""
    event: int = 0
    token: Any = None                         # D85:放行那一刻的 (授权代次, 上下文),发之前再核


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
    # ---- D75:执行端重启 / 失联 / 换图 / 会话故障后的重新授权
    #: 上下文变了时正在跑的任务:**不能**自己再签,要任务层的独立重授权
    needs_reauth: set[str] = field(default_factory=set)
    #: 结束 / 取消的任务:永远不再签
    closed_tasks: set[str] = field(default_factory=set)
    #: 故障分类:none / exec_restart / comm_loss(可恢复);fatal / unknown / runaway(只能人工)
    fault: str = "none"
    latched: bool = False
    task_layer_id: str = "task_layer"
    _nonces: set[str] = field(default_factory=set)
    _still_since: float | None = None
    _fb_at: float | None = None
    counts: dict[str, int] = field(default_factory=dict)
    #: D85 严格模式:上下文每个字段都要有真值;声明要绑命令号 / 位姿 / 观测版本;只认严格验证器
    strict: bool = False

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
                       source=None if claim is None else claim.source,
                       cmd_id=getattr(self, "_cmd_now", None))
        return Verdict(False, code, why, eid)

    # ------------------------------------------------------------- 上下文与撤销

    def set_context(self, ctx: Context) -> None:
        """地图 / 会话 / 执行端代次变了 → 撤销全部。定位有效性、TF 年龄每拍核,不撤销。"""
        old = self.ctx
        self.ctx = ctx
        if old is not None and (old.map_digest, old.loc_session, old.exec_epoch) != \
                (ctx.map_digest, ctx.loc_session, ctx.exec_epoch):
            if self.task is not None:
                self.needs_reauth.add(self.task.task_id)
            self._still_since = None                     # 停稳要在撤销以后重新确认
            if old.exec_epoch is not None and old.exec_epoch != ctx.exec_epoch \
                    and self.fault == "none":
                # D86:执行端换了代次 → 之后**任何**任务(不只是旧的)都要任务层重授权;
                # 不然换个任务号就绕过去了
                self.fault = "exec_restart"
            self.revoke_all("上下文变了(地图 / 定位会话 / 执行端代次)")

    def revoke_all(self, why: str) -> int:
        self.gen += 1
        self.task = None
        self.actions.clear()
        return self._ev("revoke_all", why=why, gen=self.gen)

    # ------------------------------------------------------------- 签发

    def issue_task(self, *, task_id: str, route_digest: str, actions: dict[str, Limits],
                   ttl_s: float, evidence: str,
                   reauth: ReauthToken | None = None) -> TaskGrant | None:
        """任务层调:上下文必须在、定位有效;证据号不能用过。
        D75:任务已结束 → 永不再签;上下文变过 / 有故障 → 要停稳 + 任务层独立重授权。"""
        c = self.ctx
        if task_id in self.closed_tasks:
            self._ev("issue_refused", why="任务已结束 / 已撤", task_id=task_id)
            return None
        if task_id in self.needs_reauth or self.fault != "none" or self.latched:
            why = self._reauth_why(task_id, route_digest, reauth)
            if why:
                self._ev("issue_refused", why=why, task_id=task_id)
                return None
            assert reauth is not None
            self._nonces.add(reauth.nonce)
            self.needs_reauth.discard(task_id)
            self.fault = "none"
            self._ev("reauth_accepted", task_id=task_id, nonce=reauth.nonce,
                     reason=reauth.reason, epoch=str(c.exec_epoch) if c else None)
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
        self.closed_tasks.add(task_id)
        self.needs_reauth.discard(task_id)
        if self.task is not None and self.task.task_id == task_id:
            self.revoke_all(f"任务 {task_id} 结束 / 取消")

    # ------------------------------------------------------------- D75
    def set_fault(self, cls: str, *, latch: bool | None = None) -> None:
        """故障分类变化;任何非 none 都先撤销全部、停稳要重新确认。"""
        if cls not in FAULT_CLASSES:
            cls = "unknown"
        if cls != "none":
            if self.task is not None:
                self.needs_reauth.add(self.task.task_id)
            self._still_since = None
            self.revoke_all(f"故障 {cls}")
        if cls in MANUAL_FAULTS:
            self.latched = True                          # 致命 / 未知 / 失控:锁存,人工清
            self.closed_tasks |= self.needs_reauth       # 旧任务不续(清了锁存也不续)
            self.needs_reauth.clear()
        if latch is not None and cls not in MANUAL_FAULTS:
            self.latched = latch
        self.fault = cls
        self._ev("fault", cls=cls, latched=self.latched)

    def clear_latch(self, *, by_operator: str) -> None:
        """人工清锁存(审计)。不签任何授权、不续旧任务。"""
        self.latched = False
        self._ev("latch_cleared", by=by_operator)

    def observe_motion(self, v_lin: float, v_ang: float, fb_age_s: float) -> None:
        """实测运动反馈(里程,不是取消回执 / 零指令)。新鲜且低于阈值连续够久才算停稳。"""
        now = self.clock()
        if fb_age_s > STILL_FB_MAX_AGE_S:
            self._still_since = None
            return
        self._fb_at = now - fb_age_s
        if abs(v_lin) < STILL_V and abs(v_ang) < STILL_W:
            if self._still_since is None:
                self._still_since = now
        else:
            self._still_since = None

    def still_confirmed(self) -> bool:
        now = self.clock()
        return (self._still_since is not None and self._fb_at is not None
                and now - self._fb_at <= STILL_FB_MAX_AGE_S
                and now - self._still_since >= STILL_HOLD_S)

    def _reauth_why(self, task_id: str, route_digest: str, tok: ReauthToken | None) -> str:
        c = self.ctx
        if self.latched or self.fault in MANUAL_FAULTS:
            return f"故障 {self.fault} / 锁存未清:只能人工处理"
        if not self.still_confirmed():
            return "没有确认实际停稳(要新鲜的实测反馈,取消回执不算)"
        if tok is None:
            return "要任务层的独立重新授权(本闸 / 执行端不能给自己签旧任务)"
        if tok.issuer != self.task_layer_id:
            return f"重授权签发方 {tok.issuer!r} 不是任务层"
        if tok.nonce in self._nonces:
            return "重授权重放"
        if self.clock() > tok.expires:
            return "重授权过期"
        if c is None or (tok.task_id, tok.route_digest, tok.exec_epoch, tok.map_digest,
                         tok.loc_session) != (task_id, route_digest, c.exec_epoch,
                                              c.map_digest, c.loc_session):
            return "重授权绑定的任务 / 路线 / 执行端代次 / 地图 / 会话跟现在不一致"
        return ""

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
              pose: tuple[float, float, float] | None, cmd_id: int | None = None) -> Verdict:
        if vx == 0.0 and vy == 0.0 and wz == 0.0:
            return Verdict(True)                         # 零速 / 停车永远放行
        self._cmd_now = cmd_id
        v = self._check(vx, vy, wz, claim, pose, cmd_id)
        if v.ok and self.strict:
            eid = self._ev("pass", cmd_id=cmd_id, source=claim.source if claim else None,
                           gen=self.gen, vx=vx, wz=wz)
            return Verdict(True, event=eid, token=(self.gen, self.ctx))
        return v

    def confirm(self, token: Any) -> bool:
        """D85:核完到真正交给执行端之前再核一次 —— 授权代次和上下文都没变才发。"""
        return token is not None and token == (self.gen, self.ctx)

    def _strict_check(self, claim: Claim, pose: tuple[float, float, float] | None,
                      cmd_id: int | None) -> tuple[str, str]:
        c = self.ctx
        assert c is not None
        missing = [k for k, v in (("map_digest", c.map_digest), ("loc_session", c.loc_session),
                                  ("exec_epoch", c.exec_epoch), ("tf_age_s", c.tf_age_s),
                                  ("obs_ver", c.obs_ver)) if v is None]
        if missing:
            return "missing_field", f"上下文缺字段 {missing}(严格模式不用代理值)"
        if claim.cmd_id is None or cmd_id is None or claim.cmd_id != cmd_id:
            return "unbound_cmd", f"声明绑的命令 {claim.cmd_id},这一拍是 {cmd_id}"
        if claim.exec_epoch is None or claim.exec_epoch != c.exec_epoch:
            return "stale_epoch", "声明没写执行端代次,或者是旧代次"
        if claim.pose_at is None or pose is None:
            return "unbound_pose", "声明没绑算核验时的位姿,或者闸拿不到位姿"
        if math.dist(claim.pose_at[:2], pose[:2]) > BIND_POSE_M or \
                abs(math.remainder(claim.pose_at[2] - pose[2], math.tau)) > BIND_YAW_RAD:
            return "unbound_pose", "核验时的位姿跟现在差太多(核验过期)"
        if claim.obs_ver is None or claim.obs_ver != c.obs_ver:
            return "stale_obs", f"核验用的观测版本 {claim.obs_ver},现在是 {c.obs_ver}"
        return "", ""

    def _check(self, vx: float, vy: float, wz: float, claim: Claim | None,
               pose: tuple[float, float, float] | None, cmd_id: int | None) -> Verdict:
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
        if claim.exec_epoch is not None and claim.exec_epoch != c.exec_epoch:
            return self._no("stale_epoch", "命令来自旧的执行端代次", claim)
        if claim.task_id != t.task_id:
            return self._no("wrong_task", f"声明的任务 {claim.task_id},授权的是 {t.task_id}",
                            claim)
        if self.strict:
            code, why = self._strict_check(claim, pose, cmd_id)
            if code:
                return self._no(code, why, claim)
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
