"""D83(第 7A.1 阶段):定位桥上的**原生消费身份**侧路报文 —— 隔离,生产不用。

定位器在定位桥上除了 ``pose`` 再发一种 ``ident``:引擎在**实际消费处**记下的那一条输出用了哪些输入
(:class:`nexwar_contract.src_ident.SrcIdent`),加上**关联键** ``pose_stamp_ns`` —— 跟它配对的那一条
``pose`` 的 ``stamp_ns``,必须**完全相等**才算一对(不用「最近一条」凑)。Super-LIO 的 ``/lio/odom``
本身不带输出序号,D72 补丁把位姿的时间戳写进身份里,所以键是「引擎 epoch + 位姿时间戳」:同一个 epoch
里位姿时间戳严格递增,唯一。

还带上这条身份属于哪个**地图会话** / **定位会话**(定位器载图、重定位时换的号),代理拿它跟自己当前的
会话比,旧会话的身份不认。

**协议版本**:带 ``ident`` 的定位桥是 :data:`PROTO_IDENT`(3)。生产的定位桥仍是 2
(:data:`nexwar_contract.locbridge.PROTO`),握手时明确拒 3 —— 两头成套升级(D70)以前,本报文只在
隔离环境用。原生身份**不证明**位姿对;旧内容换新时间戳仍要独立的健康证据。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from nexwar_contract.errors import ContractError
from nexwar_contract.src_ident import KINDS, InputRef, SrcIdent

PROTO_IDENT = 3
CLOCKS = ("engine_steady",)


def _int(v: Any, what: str, lo: int = 0) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise ContractError(f"身份侧路:{what} 要是不小于 {lo} 的整数:{v!r}")
    return v


def _str(v: Any, what: str, limit: int = 64) -> str:
    if not isinstance(v, str) or not v or len(v) > limit:
        raise ContractError(f"身份侧路:{what} 要是非空字符串(最多 {limit} 字)")
    return v


@dataclass(frozen=True)
class Ident:
    T: ClassVar[str] = "ident"
    ident: SrcIdent
    pose_stamp_ns: int
    map_session: str
    loc_session: str

    def to_wire(self) -> dict[str, Any]:
        s = self.ident
        return {"t": self.T, "pose_stamp_ns": self.pose_stamp_ns,
                "map_session": self.map_session, "loc_session": self.loc_session,
                "engine_epoch": s.engine_epoch, "out_seq": s.out_seq, "kind": s.kind,
                "proc_ns": s.proc_ns, "clock": s.clock, "recv_ns": s.recv_ns,
                "inputs": [[r.stream, r.seq, r.t_first_ns, r.t_last_ns, r.reuse]
                           for r in s.inputs]}


_FIELDS = {"t", "pose_stamp_ns", "map_session", "loc_session", "engine_epoch", "out_seq", "kind",
           "proc_ns", "clock", "recv_ns", "inputs"}


def parse_ident(d: Any) -> Ident:
    if not isinstance(d, dict) or d.get("t") != Ident.T:
        raise ContractError("身份侧路:不是 ident 报文")
    extra = set(d) - _FIELDS
    if extra:
        raise ContractError(f"身份侧路:不认识的字段 {sorted(extra)}")
    kind = d.get("kind")
    if kind not in KINDS:
        raise ContractError(f"身份侧路:kind 只能是 {KINDS}")
    if d.get("clock") not in CLOCKS:
        raise ContractError(f"身份侧路:时钟域 {d.get('clock')!r} 不认识")
    ins = d.get("inputs")
    if not isinstance(ins, list):
        raise ContractError("身份侧路:inputs 要是列表")
    refs = []
    for r in ins:
        if not (isinstance(r, list) and len(r) == 5 and isinstance(r[4], bool)):
            raise ContractError("身份侧路:输入格式 [流, 序号, 起, 止, 复用]")
        refs.append(InputRef(_str(r[0], "流名", 32), _int(r[1], "输入序号", 1),
                             _int(r[2], "输入起"), _int(r[3], "输入止"), r[4]))
    recv = d.get("recv_ns")
    s = SrcIdent(_str(d.get("engine_epoch"), "engine_epoch"), _int(d.get("out_seq"), "out_seq", 1),
                 kind, tuple(refs), _int(d.get("proc_ns"), "proc_ns"), d["clock"],
                 _int(d.get("pose_stamp_ns"), "pose_stamp_ns"),
                 None if recv is None else _int(recv, "recv_ns"))
    return Ident(s, s.out_stamp_ns, _str(d.get("map_session"), "map_session"),
                 _str(d.get("loc_session"), "loc_session"))
