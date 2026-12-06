"""D55 SF10 公共安全接口(隔离原型,分支 ``d55-sf10-common-proto``;**没接线**)。

方案 1(只派查过的路,FollowPath)和方案 2(Nav2 内部重规划先给代理查)都要满足的同一组约束,
写成跟执行方式无关的纯逻辑,好让两个方案都拿同一套契约测试去测:

1. **不可变地图身份**:完整清单(每个文件的 sha256),不是 mtime / 大小 / 版本号。
2. **定位会话 / TF 握手**:执行端(转接节点)回执里带上会话号、地图身份、它用的 TF 时间,
   跟代理此刻的对上了才算握手;握手之前、会话换了之后,一律不授权。
3. **授权绑定**:目标号 + 任务 + 代次 + 路线身份 + 会话 + 地图身份 + 有效期,任何一项变了旧授权作废。
4. **取消与迟到速度隔离**:取消之后旧代次的速度一律丢;执行端确认停下之前,不签新授权(旧路 / 旧
   TF 拿不到新授权)。
5. **命令授权 ≠ 几何安全**:每一种运动(跟路、控制器采样、原地转、退路、恢复)都要同时有授权
   **和**车体扫掠 + 制动余量的几何验证;几何验证没实现 = 不放行(fail closed)。**不许拿离路中心
   的偏差代替扫掠。**

参数(``PROVISIONAL``)只是原型值,不是标定值。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

#: 原型参数,全部 PROVISIONAL(研究线 L2 / 真机标定前不当真)
PROVISIONAL = {
    "rejoin_m": 0.35,          # 重发时离查过的路的上限(方案 1)
    "deviate_m": 0.5,          # 走着偏离查过的路的上限(方案 1;**只是触发重查,不是安全判据**)
    "echo_tol_m": 0.10,        # 执行端回报的路跟查过的路逐点差
    "grant_ttl_s": 0.4,        # 授权有效期:不续就过期
    "tf_max_age_s": 0.2,       # 握手 / 每拍里执行端用的 TF 最老多少
}

MOTION_KINDS = ("follow_path", "controller_sample", "rotate", "retreat", "recovery")


# ------------------------------------------------------------ 1. 地图身份


@dataclass(frozen=True)
class MapIdentity:
    digest: str                                  # 整份清单的 sha256
    files: tuple[tuple[str, str, int], ...]      # (相对路径, sha256, 字节),按路径排序


def map_identity(map_dir: str | Path) -> MapIdentity:
    """目录下**所有**文件(递归,不跟符号链接出目录)的完整内容哈希。空目录 / 读不了 → 抛错。"""
    root = Path(map_dir).resolve()
    rows = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink():
            tgt = p.resolve()
            if root not in tgt.parents:
                raise ValueError(f"地图里的链接指到目录外:{p.name}")
        if not p.is_file():
            continue
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        rows.append((p.relative_to(root).as_posix(), h.hexdigest(), p.stat().st_size))
    if not rows:
        raise ValueError("地图目录是空的")
    blob = json.dumps(rows, separators=(",", ":")).encode()
    return MapIdentity(hashlib.sha256(blob).hexdigest(), tuple(rows))


# ------------------------------------------------------------ 2. 握手


@dataclass(frozen=True)
class ExecutorAck:
    """执行端(转接节点)的回执:它此刻认的会话、地图、TF。"""
    session: int
    map_digest: str
    tf_stamp: float                              # 它用的 map→odom 变换的时间(代理单调钟)
    executor_epoch: str                          # 执行端进程身份(重启换)


# ------------------------------------------------------------ 3. 授权


@dataclass(frozen=True)
class Grant:
    gen: int
    goal_id: str
    task_id: str
    route_digest: str
    session: int
    map_digest: str
    executor_epoch: str
    kind: str
    expires: float


@dataclass(frozen=True)
class Velocity:
    """执行端要下发的一拍速度,带它依据的授权代次和 TF 时间。"""
    gen: int
    vx: float
    vy: float
    wz: float
    tf_stamp: float
    kind: str = "follow_path"


@dataclass(frozen=True)
class Verdict:
    ok: bool
    why: str = ""


# ------------------------------------------------------------ 5. 几何边界


@dataclass(frozen=True)
class SweepQuery:
    """一拍运动的几何验证输入:车体从此刻按这个速度走完制动距离扫过的区域要在可通行里。"""
    pose: tuple[float, float, float]
    vel: Velocity
    horizon_s: float


class SweepValidator(Protocol):
    def validate(self, q: SweepQuery) -> Verdict: ...


class NoSweepValidator:
    """生产现状:没有每种运动的车体扫掠 + 制动余量验证 → 一律不放行。"""

    def validate(self, q: SweepQuery) -> Verdict:
        return Verdict(False, "没有车体扫掠 + 制动余量的几何验证(未实现):不放行")


# ------------------------------------------------------------ 授权中心


@dataclass
class MotionAuthority:
    """代理这一侧唯一能签运动授权的地方。执行方式(方案 1 / 2)只决定**谁提出路**,不改这里。"""
    clock: Callable[[], float]
    sweep: SweepValidator = field(default_factory=NoSweepValidator)
    ttl_s: float = PROVISIONAL["grant_ttl_s"]
    tf_max_age_s: float = PROVISIONAL["tf_max_age_s"]

    session: int | None = None
    map_digest: str | None = None
    ack: ExecutorAck | None = None
    grant: Grant | None = None
    gen: int = 0
    #: 取消了、执行端还没确认停下的代次(这期间不签新授权)
    cancelling: int | None = None
    late_dropped: int = 0
    refusals: list[str] = field(default_factory=list)

    # ---- 状态输入

    def set_localization(self, session: int | None, map_digest: str | None) -> None:
        """定位会话 / 地图变了:握手、授权全作废(旧 TF 不能拿到新授权)。"""
        if (session, map_digest) != (self.session, self.map_digest):
            self.session, self.map_digest = session, map_digest
            self.ack = None
            if self.grant is not None:
                self._halt("定位会话或地图变了")

    def on_ack(self, ack: ExecutorAck) -> Verdict:
        now = self.clock()
        if self.session is None or self.map_digest is None:
            return self._no("代理没有可信的定位会话")
        if ack.session != self.session:
            return self._no(f"执行端的会话 {ack.session} ≠ 代理的 {self.session}")
        if ack.map_digest != self.map_digest:
            return self._no("执行端的地图跟代理的不是同一份")
        if now - ack.tf_stamp > self.tf_max_age_s:
            return self._no("执行端的 TF 太旧")
        if self.ack is not None and ack.executor_epoch != self.ack.executor_epoch \
                and self.grant is not None:
            self._halt("执行端重启了")
        self.ack = ack
        return Verdict(True)

    # ---- 授权

    def issue(self, *, goal_id: str, task_id: str, route_digest: str,
              kind: str = "follow_path") -> Grant | Verdict:
        if kind not in MOTION_KINDS:
            return self._no(f"不认识的运动种类 {kind}")
        if self.cancelling is not None:
            return self._no(f"第 {self.cancelling} 代取消了、执行端还没确认停下")
        if self.ack is None:
            return self._no("还没跟执行端握手(会话 / 地图 / TF)")
        if (self.ack.session, self.ack.map_digest) != (self.session, self.map_digest):
            return self._no("握手过期")
        if not route_digest:
            return self._no("没有查过的路线身份")
        if self.grant is not None:
            self._revoke("新授权替换旧的")
        self.gen += 1
        self.grant = Grant(self.gen, goal_id, task_id, route_digest, self.session,
                           self.map_digest, self.ack.executor_epoch, kind,
                           self.clock() + self.ttl_s)
        return self.grant

    def renew(self, gen: int) -> bool:
        g = self.grant
        if g is None or g.gen != gen or self.cancelling is not None:
            return False
        self.grant = Grant(**{**g.__dict__, "expires": self.clock() + self.ttl_s})
        return True

    def cancel(self) -> int | None:
        """取消当前授权;执行端确认停下(:meth:`confirm_stopped`)之前不签新的。"""
        if self.grant is None:
            return None
        g = self.grant.gen
        self._halt("取消")
        return g

    def confirm_stopped(self, gen: int) -> None:
        if self.cancelling == gen:
            self.cancelling = None

    # ---- 每一拍速度

    def check_velocity(self, v: Velocity, pose: tuple[float, float, float], *,
                       route_digest: str | None = None) -> Verdict:
        """执行端要下发的这一拍:授权(代次、会话、地图、有效期、路线)**和**几何都要过。"""
        g, now = self.grant, self.clock()
        if g is None or v.gen != g.gen:
            self.late_dropped += 1
            return self._no(f"代次 {v.gen} 没有有效授权(迟到或越权的速度)")
        if now > g.expires:
            return self._no("授权过期")
        if v.kind != g.kind and not (g.kind == "follow_path" and v.kind == "controller_sample"):
            return self._no(f"授权的是 {g.kind},这拍是 {v.kind}")
        if (g.session, g.map_digest) != (self.session, self.map_digest):
            return self._no("授权时的会话 / 地图已经不是现在的")
        if self.ack is None or self.ack.executor_epoch != g.executor_epoch:
            return self._no("执行端不是授权时那一个")
        if now - v.tf_stamp > self.tf_max_age_s:
            return self._no("这拍用的 TF 太旧")
        if route_digest is not None and route_digest != g.route_digest:
            return self._no("执行端在走的路不是授权的那条")
        if v.vx == 0 and v.vy == 0 and v.wz == 0:
            return Verdict(True, "零速度")
        speed = math.hypot(v.vx, v.vy)
        horizon = max(0.5, speed / 0.5 + 0.2)        # 只是查询窗口,余量本身归几何验证管
        s = self.sweep.validate(SweepQuery(pose, v, horizon))
        if not s.ok:
            return self._no(f"几何:{s.why}")
        return Verdict(True)

    # ----

    def _halt(self, why: str) -> None:
        """撤掉、并且要执行端确认停下才签新的(取消、会话 / 地图变、执行端重启)。
        只有主动换一条查过的路(:meth:`issue` 替换)不用等停。"""
        assert self.grant is not None
        g = self.grant.gen
        self._revoke(why)
        self.cancelling = g

    def _revoke(self, why: str) -> None:
        self.grant = None
        self.refusals.append(f"撤销:{why}")

    def _no(self, why: str) -> Verdict:
        self.refusals.append(why)
        return Verdict(False, why)
