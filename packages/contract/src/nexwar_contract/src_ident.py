"""D72(第 7A 阶段):定位引擎**原生**消费身份 —— 通用协议 + 接收端核验(原型,没接进定位桥)。

一条定位输出带上:

- ``engine_epoch``:引擎这次启动的身份(重启就换);``out_seq``:这次启动里第几条输出;
- ``kind``:``native``(引擎在**实际消费处**绑的)/ ``derived``(别人按时间推的)/ ``unknown``;
- ``inputs``:这条输出实际用到的输入,**可以多条、多种流**(雷达一帧 + 一段 IMU;2D AMCL 可能拿同一帧
  扫描出好几条输出 —— 要显式写 ``reuse``);每条写流名、引擎收到的序号、时间范围(输入自己的时钟);
- ``proc_ns`` + ``clock``:引擎处理时刻和它的时钟域(``engine_steady`` 之类;
  **不跟**代理的钟直接比)。

接收端(:class:`SrcIdentTracker`)用**自己的**单调钟记收到时刻,逐条核:

| 情况 | 结论 |
|---|---|
| 引擎换了 epoch | 新会话:旧的计数清空,这一条只能是新会话的第一条 |
| ``out_seq`` 重复 / 倒退 / 迟到 | 拒 |
| 同一流的输入序号没前进、又没写 ``reuse`` | 拒(冻结:引擎反复交旧输入的结果) |
| 输入时间倒退而序号前进 | 拒(时钟回拨) |
| 输入在引擎侧等太久才处理(积压) | 拒(``max_input_age``) |
| 输入序号跳号 | 记缺口(丢帧),不单独拒 |
| ``derived`` / ``unknown`` | 不当原生证明(只能诊断 / Shadow) |
| 旧内容换新时间戳 | **本协议识别不了**:序号、时间都新,内容旧 → 要独立证据 |

输入序号递增**不等于**内容健康。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.errors import ContractError

KINDS = ("native", "derived", "unknown")


@dataclass(frozen=True)
class InputRef:
    stream: str
    seq: int
    t_first_ns: int
    t_last_ns: int
    reuse: bool = False


@dataclass(frozen=True)
class SrcIdent:
    engine_epoch: str
    out_seq: int
    kind: str
    inputs: tuple[InputRef, ...]
    proc_ns: int
    clock: str
    out_stamp_ns: int
    recv_ns: int | None = None    # 主输入被引擎收到的时刻(同 ``clock`` 域),用来量积压

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ContractError(f"源端身份:kind 只能是 {KINDS}")
        if not self.engine_epoch or self.out_seq < 1:
            raise ContractError("源端身份:engine_epoch 要非空、out_seq 从 1 起")
        if self.kind == "native" and not self.inputs:
            raise ContractError("源端身份:native 要写实际用到的输入")
        for r in self.inputs:
            if r.t_last_ns < r.t_first_ns or r.seq < 1:
                raise ContractError("源端身份:输入的时间范围 / 序号不对")


def from_superlio(d: dict[str, Any]) -> SrcIdent:
    """Super-LIO 补丁(``lio.nexwar.src_ident``)发的 JSON → :class:`SrcIdent`。
    ``consumed`` 为 null(这一拍没有新消费)→ ``unknown``,**不**拿最近一帧顶上。"""
    c = d.get("consumed")
    if c is None:
        return SrcIdent(d["epoch"], d["out_seq"], "unknown", (), d["pub_mono_ns"],
                        "engine_steady", d["odom_stamp_ns"])
    ins = [InputRef("lidar", c["in_seq"], c["start_ns"], c["end_ns"])]
    if c["imu_n"]:
        # IMU 没有逐条序号:用这段的时间范围;序号 = 消费它的那帧雷达(同一份测量)
        ins.append(InputRef("imu", c["in_seq"], c["imu_first_ns"], c["imu_last_ns"]))
    return SrcIdent(d["epoch"], d["out_seq"], "native", tuple(ins), c["consume_mono_ns"],
                    "engine_steady", d["odom_stamp_ns"], c["recv_mono_ns"])


def parse_superlio(text: str) -> SrcIdent:
    try:
        return from_superlio(json.loads(text))
    except (ValueError, KeyError, TypeError) as e:
        raise ContractError(f"源端身份:格式不对({e})") from None


@dataclass(frozen=True)
class Check:
    ok: bool
    proven: bool              # 只有 native 且核过才算「原生证明」
    why: str = ""
    gap: int = 0              # 输入跳号数(丢帧)


@dataclass
class SrcIdentTracker:
    mono_ns: Callable[[], int]
    max_input_age_ns: int = 300_000_000           # PROVISIONAL:引擎侧输入→处理最长等待
    epoch: str | None = None
    last_out: int = 0
    last_in: dict[str, tuple[int, int]] = field(default_factory=dict)   # 流 → (序号, 时间)
    counts: dict[str, int] = field(default_factory=dict)
    gaps: int = 0
    last_rx_ns: int | None = None
    max_silence_ns: int = 0

    def _no(self, why: str, code: str) -> Check:
        self.counts[code] = self.counts.get(code, 0) + 1
        return Check(False, False, why)

    def feed(self, s: SrcIdent) -> Check:
        now = self.mono_ns()
        if self.last_rx_ns is not None:
            self.max_silence_ns = max(self.max_silence_ns, now - self.last_rx_ns)
        self.last_rx_ns = now
        if s.engine_epoch != self.epoch:
            if self.epoch is not None and s.out_seq != 1:
                return self._no(f"引擎换了 epoch,这一条却是第 {s.out_seq} 条(旧会话迟到)",
                                "epoch_mid")
            self.epoch, self.last_out = s.engine_epoch, 0
            self.last_in.clear()
        if s.out_seq <= self.last_out:
            return self._no(f"out_seq {s.out_seq} 不前进(上一条 {self.last_out}):重复 / 乱序",
                            "out_seq")
        self.last_out = s.out_seq
        if s.kind != "native":
            self.counts[s.kind] = self.counts.get(s.kind, 0) + 1
            return Check(True, False, f"{s.kind}:不当原生证明")
        gap = 0
        for r in s.inputs:
            prev = self.last_in.get(r.stream)
            if prev is not None:
                pseq, pt = prev
                if r.seq < pseq or (r.seq == pseq and not r.reuse):
                    return self._no(f"{r.stream} 输入序号 {r.seq} 没前进(上一次 {pseq}),"
                                    "又没声明复用:冻结 / 旧输入", "frozen")
                if r.seq > pseq and r.t_first_ns < pt:
                    return self._no(f"{r.stream} 序号前进但时间倒退:时钟回拨", "clock_back")
                if r.stream == "lidar" and r.seq > pseq + 1:
                    gap += r.seq - pseq - 1
            self.last_in[r.stream] = (r.seq, r.t_last_ns)
        self.gaps += gap
        # 积压:引擎自己的钟比引擎自己的钟(同一时钟域);输入时间是传感器钟,不拿来比
        if s.recv_ns is not None and s.proc_ns - s.recv_ns > self.max_input_age_ns:
            return self._no(f"输入在引擎里等了 {(s.proc_ns - s.recv_ns) / 1e6:.0f} ms 才处理(积压)",
                            "backlog")
        return Check(True, True, "", gap)
