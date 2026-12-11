"""SRC-01:里程源端证据(三机型共用的公共契约)。只定接口、解析、核验;**不改** HAL 输出,不进生产判据。

设计:``docs/SRC-01-里程源端证据-接口审计与设计-20261211.md``。要点:

- 链上分得出的时刻各记各的,不混:厂家时间(``vendor_ns``,原样)、旁路收到(``side_rx_ns``,
  旁路机单调钟)、代理收到(``hal_rx_mono_ns``)、HAL 读取(``read_mono_ns``)、
  物理采集(``phys_stamp_ns``,D1 Max 没有)。
- 号只在旁路的厂家回调入口发一次:``cb_seq``(厂家回调数,节流掉的也占号)、``fwd_seq``(真正发出去的)、
  ``throttled``(累计节流数);恒有 ``cb_seq == fwd_seq + throttled``。接收端由此分得清「旁路节流」和
  「链路丢帧」(``fwd_seq`` 跳号),**不靠**最小发送间隔去猜。
- 来源实例身份 ``inst``(哪台机器人 / 哪个 SDK 连接)+ ``epoch``(旁路这次启动),**不**拿常量
  ``frame_id=odom`` 顶替。
- 厂家时钟要有核实记录才能是 ``verified``;没核实一律 ``*_unverified``,时间等级到不了 ``source``。
- 四项分开判:时间新鲜度、估计器更新、物理采集、运动一致性。数值冻结而时间前进本身判不了(站着不动也
  这样)→ 记风险计数,留给将来多源一致性;只有自报在动而位姿不变才判 INVALID。
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.errors import ContractError

SCHEMA = "nexwar.odom_evidence/1"
#: 时间等级(低 → 高)
LEVELS = ("read", "receipt", "vendor_unverified", "vendor_verified", "physical")
#: 只有这两级允许把 ``Odometry.stamp_kind`` 报成 ``source``
SOURCE_LEVELS = ("vendor_verified", "physical")
STATUSES = ("VALID", "UNKNOWN", "INVALID", "STALE")
#: 四项分开记
ITEMS = ("time_freshness", "estimator_update", "physical_capture", "motion_consistency")
#: 时钟核实记录必填字段(跟第 4 轮 CAL 记录同口径:带数据摘要,占位 / 示例拒收)
CLOCK_RECORD_FIELDS = ("record_id", "robot_model", "robot_serial", "method", "time",
                       "record_sha256", "clock")
_PLACEHOLDER = ("", "todo", "tbd", "example", "placeholder", "fake", "dummy", "n/a")


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


@dataclass(frozen=True)
class SidecarOdomIdent:
    """旁路随每条里程帧发的身份(线上的 ``ev`` 对象)。"""
    inst: str
    epoch: str
    cb_seq: int
    fwd_seq: int
    throttled: int
    vendor_ns: int
    side_rx_ns: int
    side_clock: str
    fwd_min_ms: int

    def __post_init__(self) -> None:
        if not self.inst or self.inst.strip().lower() in ("odom", "base_link", "map"):
            raise ContractError("里程证据:inst 要是来源实例身份,不能用坐标系名顶替")
        if not self.epoch:
            raise ContractError("里程证据:epoch 要非空")
        for k in ("cb_seq", "fwd_seq", "throttled", "vendor_ns", "side_rx_ns", "fwd_min_ms"):
            if not _int(getattr(self, k)) or getattr(self, k) < 0:
                raise ContractError(f"里程证据:{k} 要是非负整数")
        if self.cb_seq < 1 or self.fwd_seq < 1:
            raise ContractError("里程证据:cb_seq / fwd_seq 从 1 起")
        if self.cb_seq != self.fwd_seq + self.throttled:
            raise ContractError("里程证据:cb_seq 必须等于 fwd_seq + throttled")
        if not self.side_clock:
            raise ContractError("里程证据:side_clock 要写旁路钟域")

    def to_wire(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "inst", "epoch", "cb_seq", "fwd_seq", "throttled", "vendor_ns", "side_rx_ns",
            "side_clock", "fwd_min_ms")}


def parse_wire(d: Any) -> SidecarOdomIdent:
    """严格解析线上的 ``ev``。字段缺 / 类型错 → :class:`ContractError`。"""
    if not isinstance(d, dict):
        raise ContractError("里程证据:ev 要是对象")
    try:
        return SidecarOdomIdent(
            inst=str(d["inst"]), epoch=str(d["epoch"]), cb_seq=d["cb_seq"],
            fwd_seq=d["fwd_seq"], throttled=d["throttled"], vendor_ns=d["vendor_ns"],
            side_rx_ns=d["side_rx_ns"], side_clock=str(d["side_clock"]),
            fwd_min_ms=d["fwd_min_ms"])
    except KeyError as e:
        raise ContractError(f"里程证据:缺字段 {e}") from None


@dataclass(frozen=True)
class VendorClock:
    """适配器声明的厂家时钟。``verified`` 只能由 :func:`vendor_clock_from_record` 给。"""
    label: str
    verified: bool = False
    record_sha256: str | None = None

    def __post_init__(self) -> None:
        if self.verified and not self.record_sha256:
            raise ContractError("厂家时钟:verified 必须带核实记录")
        if not self.verified and not self.label.endswith("_unverified"):
            raise ContractError("厂家时钟:没核实的标签要以 _unverified 结尾")


def unverified(model: str) -> VendorClock:
    return VendorClock(f"{model}_vendor_unverified")


def vendor_clock_from_record(rec: dict[str, Any]) -> VendorClock:
    """只有字段齐、不是占位、带 64 位 sha256 的核实记录才给 ``verified``。"""
    for k in CLOCK_RECORD_FIELDS:
        v = rec.get(k)
        if not isinstance(v, str) or v.strip().lower() in _PLACEHOLDER:
            raise ContractError(f"厂家时钟核实记录:{k} 缺或是占位")
    sha = rec["record_sha256"]
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or set(sha) == {"0"}:
        raise ContractError("厂家时钟核实记录:record_sha256 不像真实摘要")
    return VendorClock(rec["clock"], verified=True, record_sha256=sha)


@dataclass(frozen=True)
class OdomEvidence:
    """一次 HAL 读取对应的证据(ident 为 None = 旧旁路,没有身份)。"""
    ident: SidecarOdomIdent | None
    vendor_clock: VendorClock
    read_mono_ns: int
    hal_rx_mono_ns: int | None = None
    phys_stamp_ns: int | None = None
    phys_verified: bool = False
    #: 这次读到的是不是上次已经交过的同一帧(缓存重读);必须照实标,不许换号换时间
    reuse: bool = False

    @property
    def level(self) -> str:
        if self.phys_stamp_ns is not None and self.phys_verified:
            return "physical"
        if self.ident is None:
            return "read"
        if self.ident.vendor_ns <= 0:
            return "receipt"
        return "vendor_verified" if self.vendor_clock.verified else "vendor_unverified"

    @property
    def stamp_kind(self) -> str:
        """映射到 ``Odometry.stamp_kind``:只有核实过的才是 ``source``。"""
        return "source" if self.level in SOURCE_LEVELS else "read"

    def to_wire(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "ident": None if self.ident is None else self.ident.to_wire(),
                "vendor_clock": self.vendor_clock.label,
                "vendor_clock_verified": self.vendor_clock.verified,
                "read_mono_ns": self.read_mono_ns, "hal_rx_mono_ns": self.hal_rx_mono_ns,
                "phys_stamp_ns": self.phys_stamp_ns, "reuse": self.reuse, "level": self.level,
                "stamp_kind": self.stamp_kind}


# ----------------------------------------------------------------------------- 接收端核验


@dataclass(frozen=True)
class Check:
    ok: bool                 # False = 这条不能当新样本(重复 / 倒退 / 回拨 …)
    why: str = ""
    items: dict[str, str] = field(default_factory=dict, hash=False, compare=False)
    new_session: bool = False
    link_lost: int = 0       # fwd_seq 跳号:旁路发了、代理没收到
    throttled: int = 0       # 这段里旁路节流掉的(正常,不算丢)


@dataclass
class OdomEvidenceTracker:
    """逐条核旁路来的里程证据。``mono_ns`` = 代理本机单调钟。阈值是诊断参数,不是生产值。"""
    mono_ns: Callable[[], int]
    stale_ns: int = 1_000_000_000                 # 跟 D1 Max HAL 的 ODOM_STALE_S 同值(只诊断)
    still_v: float = 0.02                         # 自报速度低于这个算「站着」(同 STOPPED_EPS)
    frozen_moving_n: int = 5                      # 自报在动、位姿却连续这么多条不变 → INVALID
    epoch: str | None = None
    inst: str | None = None
    last: SidecarOdomIdent | None = None
    last_pose: tuple[float, float, float] | None = None
    last_rx_ns: int | None = None
    frozen_run: int = 0
    counts: dict[str, int] = field(default_factory=dict)

    def _n(self, k: str, d: int = 1) -> None:
        self.counts[k] = self.counts.get(k, 0) + d

    def freshness(self) -> str:
        if self.last_rx_ns is None:
            return "UNKNOWN"
        return "VALID" if self.mono_ns() - self.last_rx_ns <= self.stale_ns else "STALE"

    def feed(self, e: SidecarOdomIdent, pose: tuple[float, float, float],
             vel: tuple[float, float, float], *, rx_ns: int | None = None,
             reuse: bool = False) -> Check:
        now = self.mono_ns() if rx_ns is None else rx_ns
        items = {"physical_capture": "UNKNOWN"}
        if not all(math.isfinite(v) for v in (*pose, *vel)):
            self._n("non_finite")
            return Check(False, "non_finite", items | {"motion_consistency": "INVALID"})
        new = self.epoch != e.epoch or self.inst != e.inst
        if new:
            self._n("new_session")
            self.epoch, self.inst, self.last, self.last_pose, self.frozen_run = (
                e.epoch, e.inst, None, None, 0)
        p = self.last
        if p is not None and e.cb_seq == p.cb_seq:
            if reuse:
                self._n("reuse")
                return Check(True, "reuse", items | {"time_freshness": self.freshness(),
                                                     "estimator_update": "UNKNOWN",
                                                     "motion_consistency": "UNKNOWN"})
            self._n("duplicate")
            return Check(False, "duplicate_not_marked_reuse", items)
        if p is not None and (e.cb_seq < p.cb_seq or e.fwd_seq <= p.fwd_seq):
            self._n("backwards")
            return Check(False, "seq_backwards", items)
        lost = 0 if p is None else e.fwd_seq - p.fwd_seq - 1
        thr = 0 if p is None else e.throttled - p.throttled
        if lost:
            self._n("link_lost", lost)
        self.last_rx_ns = now
        # 估计器更新:厂家时间是否前进(时钟没核实也能看单调,但说明不了绝对新鲜)
        if e.vendor_ns <= 0:
            est = "UNKNOWN"
        elif p is None:
            est = "UNKNOWN"
        elif e.vendor_ns < p.vendor_ns:
            self._n("vendor_backwards")
            est = "INVALID"
        elif e.vendor_ns == p.vendor_ns:
            self._n("vendor_frozen")
            est = "INVALID"
        else:
            est = "VALID"
        # 运动一致性:数值冻结而时间前进 —— 站着不动也这样,单源判不了;自报在动才判 INVALID
        mot = "UNKNOWN"
        if self.last_pose is not None and est == "VALID":
            if pose == self.last_pose:
                self._n("values_frozen_time_advancing")
                moving = max(abs(v) for v in vel) > self.still_v
                self.frozen_run = self.frozen_run + 1 if moving else 0
                mot = "INVALID" if self.frozen_run >= self.frozen_moving_n else "UNKNOWN"
            else:
                self.frozen_run = 0
        self.last, self.last_pose = e, tuple(pose)
        it = items | {"time_freshness": self.freshness(), "estimator_update": est,
                      "motion_consistency": mot}
        ok = est != "INVALID"
        return Check(ok, "" if ok else "vendor_time_not_advancing", it, new, lost, thr)


def evidence_from_frame(ev: Any, *, vendor_clock: VendorClock, read_mono_ns: int,
                        hal_rx_mono_ns: int | None, reuse: bool = False) -> OdomEvidence:
    """旁路帧里的 ``ev``(可能没有 = 旧旁路)→ :class:`OdomEvidence`。
    旧帧不报错,等级降到 ``read``。"""
    ident = None if ev is None else (ev if isinstance(ev, SidecarOdomIdent) else parse_wire(ev))
    return OdomEvidence(ident=ident, vendor_clock=vendor_clock, read_mono_ns=read_mono_ns,
                        hal_rx_mono_ns=hal_rx_mono_ns, reuse=reuse)
