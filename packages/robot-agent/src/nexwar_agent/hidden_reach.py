"""D88(第 7A.1 阶段):R76 候选 H —— 隐藏入侵者可达域证明。**隔离实现,没接线,不是生产策略。**

依据:RES ``p7a-r76-bounded-freespace.md``(e5297ce1)和 ``p7a1-r83-counterexamples.md``(0fe554f9)。

模型(每个高度带一份):

- ``R``:此刻**可能有看不见的入侵者**的格子。冷启动 / 作废后 = 全部非静态格。
  每次推进 Δt:``R ← dilate(R, v_h·Δt)``(穿墙照算,保守);
  观测:``R -= 确认为空的格``,``R |= 动态占用``;``R -= B0``(精确车体,人不可能在刚性车体里);
  最后一次空观测早于 TTL 的格子回到 ``R``(TTL 只是**附加**失效门,不是证据,重复引用不续期)。
- **放行判据**(R76 §3.2 + R83 §3 第 1 条):新扫掠 ``S\\B0`` 里车体在 τ 时刻到达的每一格 c:

      dist(c, R_now) > v_h · (τ + lat_cmd) + pose_err + cell

  ``R_now`` 是把 R 从最后一次观测的**有效采集时刻**推到现在。有效采集时刻 =
  ``min(观测时戳, 接收时刻 − 感知时延上界)``:时戳语义不可信时(R82 / R89 发现过)按接收时刻倒推。
- **漏检**:``free_confirm`` 次连续空观测才把格子从 R 里拿掉(参数只是合成实验输入)。
- **作废**(全部回冷启动):地图 / 定位会话 / 传感器 epoch 变化、时钟回拨、断流超过 ``gap_s``、
  位姿跳变超过预算(**由独立来源报**::meth:`HiddenReach.pose_event`)、旧会话的观测被再用。
- **高度带**:查询要的高度带(车体全高)必须每一带都有传感器覆盖,不然 ``UNKNOWN / out_of_plane``。
  2D 平面只证明那一条线,**不拿适用域声明冒充物理证据**。
- **速度整形**::func:`shape` 只是按从快到慢挨个用**同一个**判据试,只会减少扫掠,不放宽判据。

参数 ``v_h`` / 时延 / TTL / 断流 / 跳变预算**没有默认值**:任何一个是 ``None`` → ``BLOCKED``。
v_h 必须是适用域内入侵速度的真实上界(所有者给、记出处);不能用「实验里 0 危险」倒推。
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field

import numpy as np

Band = tuple[float, float]


def edt(mask: np.ndarray) -> np.ndarray:
    """精确欧氏距离变换(单位:格):每格到最近 True 格的距离;没有 True → inf。纯 numpy。"""
    h, w = mask.shape
    if w > h:
        return edt(mask.T).T
    if not mask.any():
        return np.full(mask.shape, np.inf)
    big = h + w + 1
    # 第一遍:每列上到最近 True 的行距离
    idx = np.arange(h)[:, None].repeat(w, 1)
    last = np.where(mask, idx, -big)
    last = np.maximum.accumulate(last, axis=0)
    nxt = np.where(mask, idx, 2 * big + h)
    nxt = np.minimum.accumulate(nxt[::-1], axis=0)[::-1]
    g = np.minimum(idx - last, nxt - idx).astype(float)
    # 第二遍:每行上 D²[i, j] = min_k g[i, k]² + (j − k)²
    jj = np.arange(w)
    d2 = (g[:, None, :] ** 2 + (jj[None, :, None] - jj[None, None, :]) ** 2).min(axis=2)
    return np.sqrt(d2)


@dataclass(frozen=True)
class Grid:
    x0: float
    y0: float
    res: float
    shape: tuple[int, int]            # (行 = y, 列 = x)

    def ij(self, x: float, y: float) -> tuple[int, int]:
        return int(math.floor((y - self.y0) / self.res)), int(math.floor((x - self.x0) / self.res))

    def centers(self) -> tuple[np.ndarray, np.ndarray]:
        iy, ix = np.indices(self.shape)
        return self.x0 + (ix + 0.5) * self.res, self.y0 + (iy + 0.5) * self.res


@dataclass(frozen=True)
class HParams:
    v_h: float | None = None           # 入侵速度上界(适用域;所有者给)
    lat_sense_s: float | None = None   # 感知时延上界(采集 → 接收)
    lat_cmd_s: float | None = None     # 处理 + 下发时延上界(判定 → 执行)
    ttl_s: float | None = None         # 附加失效门
    gap_s: float | None = None         # 断流作废
    pose_jump_m: float | None = None   # 位姿跳变预算
    pose_err_m: float | None = None    # 定位误差预算
    free_confirm: int = 1              # 连续几次空观测才算空(漏检)

    def missing(self) -> list[str]:
        return [k for k, v in self.__dict__.items() if v is None]


@dataclass(frozen=True)
class Obs:
    """一帧观测(投到栅格、按高度带)。``free`` / ``occ`` 是 bool 数组。"""
    obs_id: str
    sensor: str
    sensor_epoch: str
    band: Band
    t_stamp: float                     # 观测自带的采集时戳(单调钟)
    t_rx: float                        # 接收端单调钟
    free: np.ndarray
    occ: np.ndarray
    map_digest: str
    loc_session: int


@dataclass(frozen=True)
class Verdict:
    ok: bool
    code: str            # ok / blocked / out_of_plane / occupied / unobserved /
    #                      hidden_reachable / invalidated
    why: str = ""
    cell: tuple[int, int] | None = None
    tau: float | None = None


@dataclass
class _BandState:
    R: np.ndarray
    seen: np.ndarray                   # 冷启动以后被确认空过
    last_free: np.ndarray
    run: np.ndarray                    # 连续空观测次数
    occ: np.ndarray


@dataclass
class HiddenReach:
    grid: Grid
    p: HParams
    bands: list[Band]                  # 传感器实际覆盖的高度带(2D = (h, h))
    static: np.ndarray | None = None   # 地图静态障碍(只用于「不当入侵者来源」;**不**当空)
    t: float | None = None             # 最近一次观测的有效采集时刻
    events: list[dict] = field(default_factory=list)
    _st: dict[Band, _BandState] = field(default_factory=dict)
    _bind: dict[str, object] = field(default_factory=dict)
    _ids: set[str] = field(default_factory=set)
    _last_rx: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.cold("init")

    # ------------------------------------------------------------ 作废 / 冷启动
    def cold(self, why: str) -> None:
        base = np.ones(self.grid.shape, bool)
        if self.static is not None:
            base &= ~self.static
        self._st = {b: _BandState(base.copy(), np.zeros_like(base), np.full(base.shape, -np.inf),
                                  np.zeros(base.shape, int), np.zeros_like(base))
                    for b in self.bands}
        self.t = None
        self.events.append({"kind": "cold", "why": why})

    def pose_event(self, jump_m: float) -> None:
        """独立来源报的位姿突变(不靠本模块自己察觉)。超预算 → 作废。"""
        if self.p.pose_jump_m is None or jump_m > self.p.pose_jump_m:
            self.cold(f"pose_jump {jump_m:.2f} m")

    def body(self, b0: np.ndarray) -> None:
        """每拍报此刻精确车体格:刚性车体里不可能有人,从 R 里扣掉(R76 §3.1)。
        机身底下的小物体不在模型内(适用域限制)。"""
        for st in self._st.values():
            st.R &= ~b0

    # ------------------------------------------------------------ 推进
    def _dilate(self, st: _BandState, dt: float) -> None:
        if dt <= 0 or not st.R.any():
            return
        r = self.p.v_h * dt / self.grid.res
        st.R |= edt(st.R) <= r
        if self.static is not None:
            st.R &= ~self.static

    def observe(self, o: Obs) -> str:
        """吃一帧观测。回空串 = 用上了;否则没用上 / 引起作废的原因。"""
        if self.p.missing():
            return "blocked"
        if o.obs_id in self._ids:
            self.events.append({"kind": "reuse_ignored", "obs": o.obs_id})
            return "重复引用:不续期"
        if o.band not in self._st:
            return "高度带不在配置里"
        b = self._bind
        if b and (b.get("map"), b.get("session")) != (o.map_digest, o.loc_session):
            self.cold("map_or_session_change")
            self._bind = {}
            if o.loc_session < int(b.get("session", -1)):
                return "旧会话的观测:不用"
        se = b.get("epoch:" + o.sensor)
        if se is not None and se != o.sensor_epoch:
            self.cold(f"sensor_epoch_change {o.sensor}")
        last = self._last_rx.get(o.sensor)
        if last is not None and o.t_rx < last:
            self.cold("clock_rollback")
        elif last is not None and o.t_rx - last > self.p.gap_s:
            self.cold(f"sensor_gap {o.t_rx - last:.2f} s")
        self._bind.update({"map": o.map_digest, "session": o.loc_session,
                           "epoch:" + o.sensor: o.sensor_epoch})
        self._last_rx[o.sensor] = o.t_rx
        self._ids.add(o.obs_id)
        t_eff = min(o.t_stamp, o.t_rx - self.p.lat_sense_s)
        if self.t is not None and t_eff < self.t:
            # 乱序 / 晚到:旧帧只许加占用,不许减 R(减了就是拿旧证据当新的)
            st = self._st[o.band]
            st.R |= o.occ
            st.run[o.occ] = 0
            return "晚到:只加占用"
        for st in self._st.values():
            self._dilate(st, 0.0 if self.t is None else t_eff - self.t)
        self.t = t_eff
        st = self._st[o.band]
        st.run = np.where(o.free & ~o.occ, st.run + 1, 0)
        conf = st.run >= self.p.free_confirm
        st.R &= ~conf
        st.seen |= conf
        st.last_free[conf] = t_eff
        st.R |= o.occ
        st.occ = o.occ.copy()
        return ""

    # ------------------------------------------------------------ 判定
    def _r_now(self, st: _BandState, now: float, b0: np.ndarray) -> np.ndarray:
        R = st.R.copy()
        # TTL 只让**确认空过**的历史证据过期;没确认过的格要么本来就在 R 里,要么是车体 / 静态扣掉的
        R |= (now - st.last_free > self.p.ttl_s) & st.seen
        if self.t is not None and now > self.t:
            r = self.p.v_h * (now - self.t) / self.grid.res
            R |= edt(R) <= r
        R &= ~b0
        return R

    def check(self, b0: np.ndarray, sweep: Iterable[tuple[np.ndarray, float]], now: float,
              need: Band) -> Verdict:
        """``b0``:此刻精确车体格;``sweep``:[(这一段扫到的格, 到达时刻 τ)](车体全轮廓 + INFL +
        半格,积分到停);``need``:车体要的高度范围。零速(空扫掠)永远允许。"""
        if self.p.missing():
            return Verdict(False, "blocked", f"参数没给:{self.p.missing()}(不自己拍数)")
        segs = [(m & ~b0, tau) for m, tau in sweep]
        if not any(m.any() for m, _ in segs):
            return Verdict(True, "ok", "零速 / 没有新扫掠")
        bands = [b for b in self.bands if b[0] <= need[1] and b[1] >= need[0]]
        lo = min((b[0] for b in bands), default=math.inf)
        hi = max((b[1] for b in bands), default=-math.inf)
        if not bands or lo > need[0] or hi < need[1] or any(b[0] == b[1] for b in bands):
            return Verdict(False, "out_of_plane",
                           f"要 {need} 的高度,传感器只覆盖 {self.bands}:平面外 UNKNOWN")
        if self.t is None:
            return Verdict(False, "invalidated", "冷启动 / 作废后还没有观测")
        pad = self.p.pose_err_m + self.grid.res
        for band in bands:
            st = self._st[band]
            R = self._r_now(st, now, b0)
            d = edt(R) * self.grid.res
            for m, tau in segs:
                if not m.any():
                    continue
                if (m & st.occ).any():
                    c = tuple(int(v) for v in np.argwhere(m & st.occ)[0])
                    return Verdict(False, "occupied", f"带 {band} 有占用", c, tau)
                need_d = self.p.v_h * (tau + self.p.lat_cmd_s) + pad
                bad = m & (d <= need_d)
                if bad.any():
                    c = tuple(int(v) for v in np.argwhere(bad)[0])
                    code = "hidden_reachable" if st.seen[c] else "unobserved"
                    return Verdict(False, code, f"带 {band}:{d[c]:.2f} m ≤ {need_d:.2f} m", c, tau)
        return Verdict(True, "ok")


Sweep = list[tuple[np.ndarray, float]]


def shape(h: HiddenReach, b0: np.ndarray, options: list[tuple[float, Sweep]],
          now: float, need: Band) -> tuple[float, Verdict]:
    """速度整形:``options`` = [(速度, 这个速度的扫掠)],从快到慢;同一个判据挨个试。都不过 → 0。"""
    last = Verdict(False, "no_option")
    for v, sw in sorted(options, key=lambda o: -o[0]):
        last = h.check(b0, sw, now, need)
        if last.ok:
            return v, last
    return 0.0, last
