"""SRC-02:雷达采集身份与实际消费身份(公共契约)。只定接口、配对、核验;**不改**守卫生产判据。

设计:``docs/SRC-02-雷达采集与消费身份-接口审计与设计-20261211.md``。要点:

- 每台雷达**分开**管(前 / 后各一套设备、采集、驱动身份)。采集身份只有**一个**来源
  (旁听节点或驱动补丁),D72 / D83 / D88、Super-LIO、U3、二维核验、避障都**引用**它,不各自编号。
- 等级 ``unknown`` < ``observed``(旁听节点) < ``driver``(驱动内发号 + 硬件时间 + 驱动启动号)
  < ``physical``(再加雷达时钟已核实)。旁听节点**只能**是 ``observed``,契约直接拒更高的。
- 采集身份消息和点云分两条话题到,按 ``(sensor_id, 报文头时间)`` **严格相等**配对;等待有界(条数、
  时间),到点没配上就按 ``unknown`` 放行给调用方,**不阻塞**实时控制。
- 3D→2D 投影等派生数据保留原始输入引用(:class:`Derived`),等级取原始里最低的。
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.errors import ContractError

SCHEMA = "nexwar.sensor_evidence/1"
LEVELS = ("unknown", "observed", "driver", "physical")
PRODUCERS = ("tap", "driver")
IDENTITY_SOURCES = ("device", "install_registration")
#: 时钟标签:没核实的以 ``_unverified`` 结尾;核实过的要有记录 sha256
CLOCK_RECORD_FIELDS = ("record_id", "sensor_id", "device_id", "method", "time", "record_sha256",
                       "clock", "offset_ns", "drift_ppm", "sync_bound_ns")
_PLACEHOLDER = ("", "todo", "tbd", "example", "placeholder", "fake", "dummy", "n/a")


def _nonneg_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def level_rank(lv: str) -> int:
    return LEVELS.index(lv)


@dataclass(frozen=True)
class SensorClock:
    """一台雷达报文头时间的时钟。``verified`` 只能由 :func:`clock_from_record` 给(要核实过时间语义、
    偏移、漂移和同步误差界)。"""
    label: str
    verified: bool = False
    record_sha256: str | None = None
    sync_bound_ns: int | None = None

    def __post_init__(self) -> None:
        if self.verified and (not self.record_sha256 or self.sync_bound_ns is None):
            raise ContractError("雷达时钟:verified 要带核实记录和同步误差界")
        if not self.verified and not self.label.endswith("_unverified"):
            raise ContractError("雷达时钟:没核实的标签要以 _unverified 结尾")


def clock_from_record(rec: dict[str, Any]) -> SensorClock:
    for k in CLOCK_RECORD_FIELDS:
        v = rec.get(k)
        if k in ("offset_ns", "drift_ppm", "sync_bound_ns"):
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise ContractError(f"雷达时钟核实记录:{k} 要是数")
        elif not isinstance(v, str):
            raise ContractError(f"雷达时钟核实记录:缺 {k}")
        elif v.strip().lower() in _PLACEHOLDER:
            raise ContractError(f"雷达时钟核实记录:{k} 是占位")
    sha = rec["record_sha256"]
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or set(sha) == {"0"}:
        raise ContractError("雷达时钟核实记录:record_sha256 不像真实摘要")
    if rec["sync_bound_ns"] <= 0:
        raise ContractError("雷达时钟核实记录:同步误差界要是正数")
    return SensorClock(rec["clock"], True, sha, int(rec["sync_bound_ns"]))


@dataclass(frozen=True)
class CaptureIdent:
    """一帧点云的采集身份(每台雷达一个来源,每帧一条)。"""
    sensor_id: str                 # 装机登记号(``front`` / ``rear``),跟 D71 SensorProfile 对得上
    device_id: str                 # 设备自报序列号;报不出就是装机登记组合
    identity_source: str           # ``device`` / ``install_registration``(不冒充读到了序列号)
    producer: str                  # ``tap`` 旁听节点 / ``driver`` 驱动补丁
    producer_epoch: str            # 发号进程这次启动的身份
    seq: int                       # 旁听:收到序号(看不见上游丢帧);驱动:采集序号
    hdr_stamp_ns: int              # 报文头时间,原样
    stamp_clock: str               # 报文头时间的钟(:class:`SensorClock` 的标签)
    level: str
    clock_verified: bool = False
    digest: str | None = None      # 内容摘要:只当「内容重复」提示,不当冻结证明
    n_pts: int | None = None
    hw_stamp_ns: tuple[int, int] | None = None     # 驱动内才有:首包 / 末包硬件时间
    pkt_lost: int | None = None                    # 驱动内才有:MSOP 丢包数

    def __post_init__(self) -> None:
        if not self.sensor_id or not self.device_id or not self.producer_epoch:
            raise ContractError("采集身份:sensor_id / device_id / producer_epoch 要非空")
        if self.identity_source not in IDENTITY_SOURCES:
            raise ContractError(f"采集身份:identity_source 只能是 {IDENTITY_SOURCES}")
        if self.producer not in PRODUCERS:
            raise ContractError(f"采集身份:producer 只能是 {PRODUCERS}")
        if self.level not in LEVELS:
            raise ContractError(f"采集身份:level 只能是 {LEVELS}")
        if not _nonneg_int(self.seq) or self.seq < 1:
            raise ContractError("采集身份:seq 从 1 起")
        if not _nonneg_int(self.hdr_stamp_ns):
            raise ContractError("采集身份:报文头时间要是非负整数")
        if self.producer == "tap" and self.level != "observed":
            raise ContractError("采集身份:旁听节点只能是 observed,不能升 driver / physical")
        if self.level in ("driver", "physical") and (
                self.hw_stamp_ns is None or self.pkt_lost is None):
            raise ContractError("采集身份:driver 级以上要有硬件时间和丢包数")
        if self.level == "physical" and not (self.clock_verified
                                             and not self.stamp_clock.endswith("_unverified")):
            raise ContractError("采集身份:physical 要雷达时钟已核实")
        if self.clock_verified and self.stamp_clock.endswith("_unverified"):
            raise ContractError("采集身份:时钟标签写着没核实,不能标 clock_verified")

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.sensor_id, self.producer, self.producer_epoch, self.seq)

    def ref(self, *, reuse: bool = False) -> InputRef:
        return InputRef(self.sensor_id, self.producer, self.producer_epoch, self.seq,
                        self.hdr_stamp_ns, self.level, reuse)

    def to_wire(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in (
            "sensor_id", "device_id", "identity_source", "producer", "producer_epoch", "seq",
            "hdr_stamp_ns", "stamp_clock", "level", "clock_verified", "digest", "n_pts",
            "pkt_lost")}
        d["hw_stamp_ns"] = list(self.hw_stamp_ns) if self.hw_stamp_ns is not None else None
        d["schema"] = SCHEMA
        return d


def parse_capture(d: Any) -> CaptureIdent:
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ContractError(f"采集身份:不是 {SCHEMA}")
    try:
        hw = d.get("hw_stamp_ns")
        return CaptureIdent(
            sensor_id=str(d["sensor_id"]), device_id=str(d["device_id"]),
            identity_source=str(d["identity_source"]), producer=str(d["producer"]),
            producer_epoch=str(d["producer_epoch"]), seq=d["seq"],
            hdr_stamp_ns=d["hdr_stamp_ns"], stamp_clock=str(d["stamp_clock"]),
            level=str(d["level"]), clock_verified=d.get("clock_verified") is True,
            digest=d.get("digest"), n_pts=d.get("n_pts"),
            hw_stamp_ns=(int(hw[0]), int(hw[1])) if hw is not None else None,
            pkt_lost=d.get("pkt_lost"))
    except (KeyError, TypeError, IndexError) as e:
        raise ContractError(f"采集身份:格式不对({e})") from None


@dataclass(frozen=True)
class InputRef:
    """消费者对一帧的引用(键 + 报文头时间 + 当时的等级)。"""
    sensor_id: str
    producer: str
    producer_epoch: str
    seq: int
    hdr_stamp_ns: int
    level: str
    reuse: bool = False

    def to_d72(self) -> dict[str, Any]:
        """D72 ``src_ident.InputRef`` 的字段形状(``stream`` / ``seq`` / 时间范围 / ``reuse``):
        D72 / D83 改引用公共来源时用,不再自己在引擎里另编号。"""
        return {"stream": f"lidar:{self.sensor_id}", "seq": self.seq,
                "t_first_ns": self.hdr_stamp_ns, "t_last_ns": self.hdr_stamp_ns,
                "reuse": self.reuse, "producer": self.producer, "epoch": self.producer_epoch,
                "level": self.level}


def unknown_ref(sensor_id: str, hdr_stamp_ns: int) -> InputRef:
    """配不上身份的帧:照样能被引用,但等级是 unknown(不编号:seq 记 0 表示没有)。"""
    return InputRef(sensor_id, "none", "none", 0, int(hdr_stamp_ns), "unknown")


@dataclass(frozen=True)
class Derived:
    """派生数据(3D→2D 投影、合并点云 …):保留原始输入引用。"""
    kind: str
    raw: tuple[InputRef | Derived, ...]

    def __post_init__(self) -> None:
        if not self.kind or not self.raw:
            raise ContractError("派生数据:要写种类和原始输入引用")

    @property
    def level(self) -> str:
        return min((r.level for r in self.raw), key=level_rank)

    def leaves(self) -> list[InputRef]:
        out: list[InputRef] = []
        for r in self.raw:
            out += r.leaves() if isinstance(r, Derived) else [r]
        return out


@dataclass(frozen=True)
class ConsumeRef:
    """一个消费者一次实际使用记下的输入。"""
    consumer_id: str
    consumer_epoch: str
    inputs: tuple[InputRef | Derived, ...]
    consume_mono_ns: int
    clock: str
    out_ref: str = ""

    def __post_init__(self) -> None:
        if not self.consumer_id or not self.consumer_epoch or not self.inputs:
            raise ContractError("消费记录:要写消费者、启动身份和用到的输入")

    @property
    def level(self) -> str:
        return min((r.level for r in self.inputs), key=level_rank)

    def leaves(self) -> list[InputRef]:
        out: list[InputRef] = []
        for r in self.inputs:
            out += r.leaves() if isinstance(r, Derived) else [r]
        return out


# ----------------------------------------------------------------------------- 配对


@dataclass(frozen=True)
class Paired:
    sensor_id: str
    hdr_stamp_ns: int
    ident: CaptureIdent | None      # None = 等不到 / 冲突 → 按 unknown 用
    why: str = ""

    @property
    def ref(self) -> InputRef:
        return self.ident.ref() if self.ident is not None else unknown_ref(
            self.sensor_id, self.hdr_stamp_ns)


@dataclass
class Pairer:
    """身份消息和点云的有界配对(按台分开)。所有方法 O(待配数),待配数有上限;**从不等待**:
    调用方按时 :meth:`expire`,过期的点云以 ``unknown`` 交回。"""
    mono_ns: Callable[[], int]
    max_wait_ns: int = 200_000_000
    max_pending: int = 32
    #: 台 → 报文头 → 到达
    _clouds: dict[str, OrderedDict[int, int]] = field(default_factory=dict)
    _idents: dict[str, OrderedDict[int, tuple[CaptureIdent, int]]] = field(default_factory=dict)
    #: 台 → 最新 (来源, epoch)
    _epoch: dict[str, tuple[str, str]] = field(default_factory=dict)
    _old_epochs: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    _done: dict[str, OrderedDict[int, CaptureIdent | None]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def _n(self, k: str) -> None:
        self.counts[k] = self.counts.get(k, 0) + 1

    def _remember(self, sid: str, hdr: int, ident: CaptureIdent | None) -> None:
        d = self._done.setdefault(sid, OrderedDict())
        d[hdr] = ident
        while len(d) > 4 * self.max_pending:
            d.popitem(last=False)

    def add_ident(self, e: CaptureIdent) -> Paired | None:
        sid, ep = e.sensor_id, (e.producer, e.producer_epoch)
        cur = self._epoch.get(sid)
        if cur is not None and cur != ep:
            if ep in self._old_epochs.get(sid, set()):
                self._n("stale_epoch")               # 旧 epoch 迟到的身份:不认
                return None
            self._old_epochs.setdefault(sid, set()).add(cur)
            self._n("new_epoch")
        self._epoch[sid] = ep
        if e.hdr_stamp_ns in self._done.get(sid, {}):
            prev = self._done[sid][e.hdr_stamp_ns]
            self._n("duplicate" if prev is not None and prev.key == e.key else "late_or_conflict")
            return None
        ids = self._idents.setdefault(sid, OrderedDict())
        if e.hdr_stamp_ns in ids:
            if ids[e.hdr_stamp_ns][0].key == e.key:
                self._n("duplicate")
                return None
            # 同一台、同一报文头时间两条不同身份:冲突,这一帧不认身份(fail closed)
            self._n("stamp_conflict")
            ids.pop(e.hdr_stamp_ns)
            self._remember(sid, e.hdr_stamp_ns, None)
            if self._clouds.get(sid, {}).pop(e.hdr_stamp_ns, None) is not None:
                return Paired(sid, e.hdr_stamp_ns, None, "stamp_conflict")
            return None
        cl = self._clouds.setdefault(sid, OrderedDict())
        if e.hdr_stamp_ns in cl:
            cl.pop(e.hdr_stamp_ns)
            self._remember(sid, e.hdr_stamp_ns, e)
            self._n("paired")
            return Paired(sid, e.hdr_stamp_ns, e)
        ids[e.hdr_stamp_ns] = (e, self.mono_ns())
        while len(ids) > self.max_pending:
            ids.popitem(last=False)
            self._n("ident_overflow")
        return None

    def add_cloud(self, sensor_id: str, hdr_stamp_ns: int) -> Paired | None:
        """点云到了:身份已经在等就配上;否则登记等待(最多 ``max_wait_ns``)。"""
        hdr = int(hdr_stamp_ns)
        done = self._done.get(sensor_id, {})
        if hdr in done:
            self._n("cloud_duplicate")
            return Paired(sensor_id, hdr, None, "cloud_duplicate")
        ids = self._idents.get(sensor_id, OrderedDict())
        if hdr in ids:
            e, _ = ids.pop(hdr)
            self._remember(sensor_id, hdr, e)
            self._n("paired")
            return Paired(sensor_id, hdr, e)
        cl = self._clouds.setdefault(sensor_id, OrderedDict())
        cl[hdr] = self.mono_ns()
        out = None
        while len(cl) > self.max_pending:
            h, _ = cl.popitem(last=False)
            self._remember(sensor_id, h, None)
            self._n("cloud_overflow")
            out = Paired(sensor_id, h, None, "overflow")
        return out

    def expire(self) -> list[Paired]:
        """到点没配上的点云 → unknown 交回;到点没等到点云的身份 → 丢(记数)。"""
        now = self.mono_ns()
        out: list[Paired] = []
        for sid, cl in self._clouds.items():
            for h in [h for h, t in cl.items() if now - t >= self.max_wait_ns]:
                cl.pop(h)
                self._remember(sid, h, None)
                self._n("ident_missing")
                out.append(Paired(sid, h, None, "ident_missing"))
        for ids in self._idents.values():
            for h in [h for h, (_e, t) in ids.items() if now - t >= self.max_wait_ns]:
                ids.pop(h)
                self._n("cloud_missing")
        return out


# ----------------------------------------------------------------------------- 序号核验


@dataclass
class SeqCheck:
    """按 (台, 来源, epoch) 查序号:跳号(丢)、重复、倒退。旁听节点的跳号只说明它自己没收到。"""
    last: dict[tuple[str, str, str], int] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def feed(self, e: CaptureIdent) -> str:
        k = (e.sensor_id, e.producer, e.producer_epoch)
        p = self.last.get(k)
        if p is None:
            self.last[k] = e.seq
            return "first"
        if e.seq == p:
            why = "duplicate"
        elif e.seq < p:
            why = "backwards"
        else:
            gap = e.seq - p - 1
            self.last[k] = e.seq
            if gap:
                self.counts["gap_frames"] = self.counts.get("gap_frames", 0) + gap
            why = "gap" if gap else "ok"
        self.counts[why] = self.counts.get(why, 0) + 1
        return why
