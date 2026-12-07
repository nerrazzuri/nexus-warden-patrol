"""D77(第 7A 阶段):有界历史自由空间证明 —— **公共接口 + 契约核对器**(不是生产策略,没接线)。

只定「证据长什么样、什么时候必须失效、怎么说明来源和失效原因」。**历史证据多久可信(TTL)、动态进入
风险怎么估**等研究问题留给 R76:策略里 ``ttl_s`` 是 ``None`` 时一律 BLOCKED(不放行),不自己拍数。

格子状态:

| 状态 | 含义 |
|---|---|
| ``FREE_CURRENT`` | 这一帧(``query.current_obs``)真看见是空的 |
| ``FREE_HISTORY_VALID`` | 以前真看见是空的,证据此刻仍满足全部失效规则 |
| ``OCCUPIED`` | 任何仍有效的观测说占着(占用优先于空) |
| ``UNKNOWN`` | 没有任何观测覆盖 / 覆盖不到要的高度 |
| ``EXPIRED`` | 有过观测,但失效了(过期、回拨、换图 / 会话、断流、遮挡、跳变、误差大、动态)|

要证明的是**新增扫掠 + 制动空间**的每一格:``cells_sweep_new`` ∪ ``cells_brake``。车体此刻占着的地方
(``cells_body_now``)**不**自动算空 —— 外伸的腿 / 上装扫到的格子必须各自有观测。
2D 扫描只证明它那个平面(``z_band`` 是一条线);要的高度范围不在里面 → ``UNKNOWN``。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field

Cell = tuple[int, int]


class S(enum.Enum):
    FREE_CURRENT = "free_current"
    FREE_HISTORY_VALID = "free_history_valid"
    OCCUPIED = "occupied"
    UNKNOWN = "unknown"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Obs:
    """一次真实观测(一帧扫描 / 点云投影后的结果)。"""
    obs_id: str
    t_mono: float                      # 接收端单调钟上的观测时刻
    free: frozenset[Cell]
    occupied: frozenset[Cell]
    map_digest: str
    loc_session: int
    pose_sigma_m: float                # 观测时的位姿误差(1σ)
    z_band: tuple[float, float]        # 覆盖的高度范围;2D = (h, h)
    sensor: str                        # "2d" / "3d"


@dataclass(frozen=True)
class Break:
    """观测之后发生的、让旧证据失效的事件(接收端自己的单调钟)。"""
    t_mono: float
    kind: str            # stream_gap / occlusion_change / loc_jump / pose_change / dynamic
    cells: frozenset[Cell] | None = None   # None = 全部失效;否则只这些格子


@dataclass(frozen=True)
class Policy:
    ttl_s: float | None = None         # None = R76 没给 → BLOCKED
    max_pose_sigma_m: float | None = None


@dataclass(frozen=True)
class Query:
    now: float
    map_digest: str
    loc_session: int
    cells_body_now: frozenset[Cell]
    cells_sweep_new: frozenset[Cell]
    cells_brake: frozenset[Cell]
    z_need: tuple[float, float]
    current_obs: str | None = None


@dataclass
class Proof:
    ok: bool
    why: str
    states: dict[Cell, S] = field(default_factory=dict)
    sources: dict[Cell, str] = field(default_factory=dict)        # 格子 → 证明它的观测号
    reasons: dict[Cell, str] = field(default_factory=dict)        # 格子 → 不是空的原因
    expires: float | None = None                                  # 最早过期的历史证据


def _covers(o: Obs, z: tuple[float, float]) -> bool:
    return o.z_band[0] <= z[0] and z[1] <= o.z_band[1]


def prove(q: Query, obs: list[Obs], breaks: list[Break], pol: Policy) -> Proof:
    need = q.cells_sweep_new | q.cells_brake
    if pol.ttl_s is None or pol.max_pose_sigma_m is None:
        return Proof(False, "BLOCKED:历史证据策略(TTL / 位姿误差上限)等 R76,没给不放行",
                     {c: S.UNKNOWN for c in need})
    states: dict[Cell, S] = {}
    src: dict[Cell, str] = {}
    why: dict[Cell, str] = {}
    expires: float | None = None

    def invalid(o: Obs, c: Cell) -> str:
        if q.now < o.t_mono:
            return "钟回拨(观测时刻在此刻之后)"
        if o.map_digest != q.map_digest or o.loc_session != q.loc_session:
            return "换图 / 换定位会话"
        if o.pose_sigma_m > pol.max_pose_sigma_m:
            return "观测时位姿误差超上限"
        if not _covers(o, q.z_need):
            return f"{o.sensor} 观测高度 {o.z_band} 盖不住要的 {q.z_need}"
        for b in breaks:
            if b.t_mono > o.t_mono and (b.cells is None or c in b.cells):
                return f"观测之后发生 {b.kind}"
        if o.obs_id != q.current_obs and q.now - o.t_mono > pol.ttl_s:
            return "过期"
        return ""

    for c in sorted(need):
        valid: list[Obs] = []
        last_why = ""
        for o in sorted(obs, key=lambda o: o.t_mono, reverse=True):      # 新到旧
            if c not in o.free and c not in o.occupied:
                continue
            w = invalid(o, c)
            if w:
                last_why = last_why or w
                continue
            valid.append(o)
        occ = next((o for o in valid if c in o.occupied), None)          # 有效占用优先于空
        if occ is not None:
            states[c], src[c], why[c] = S.OCCUPIED, occ.obs_id, "占用"
            continue
        if not valid:
            states[c] = S.EXPIRED if last_why else S.UNKNOWN
            why[c] = last_why or "没有观测覆盖"
            continue
        o = valid[0]
        if o.obs_id == q.current_obs:
            states[c] = S.FREE_CURRENT
        else:
            states[c] = S.FREE_HISTORY_VALID
            e = o.t_mono + pol.ttl_s                    # 过期时刻只由观测时刻定,重复引用不延寿
            expires = e if expires is None else min(expires, e)
        src[c] = o.obs_id
    bad = [c for c in need if states[c] not in (S.FREE_CURRENT, S.FREE_HISTORY_VALID)]
    if bad:
        return Proof(False, f"{len(bad)} 格未证自由(例 {bad[0]}:{why.get(bad[0])})",
                     states, src, why, expires)
    return Proof(True, "", states, src, why, expires)
