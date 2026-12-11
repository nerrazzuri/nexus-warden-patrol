"""三维核验 worker 的版本化 IPC(一行 JSON 请求 → 一行 JSON 结果)。

版本 ``loc3d/2``。规矩:

- 请求的 ``schema`` 不是 :data:`SCHEMA` → worker **不算**,回 ``void = unsupported_schema``;
- 结果的 ``schema`` 不是 :data:`SCHEMA` → 客户端(代理)当作作废,不进对照;
- 结果**顶层没有** ``decision`` 字段:旧的 D63 客户端(``u3-shadow/1``)读到新结果时只会得到它自己的
  默认 ``no_result``,不会把新证据误判成「接受」(有测试);
- 研究门的结论只在每个形式的 ``research_gate`` 里,带 ``research_only``。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

SCHEMA = "loc3d/2"
LEGACY_SCHEMAS = ("u3-shadow/1",)
LEVELS = ("known", "tracking", "local", "global")
FORMS = ("S", "L")
SOURCES = ("bag", "live")
MAX_LINE = 1 << 20


class ProtocolError(ValueError):
    def __init__(self, void: str, reason: str) -> None:
        super().__init__(reason)
        self.void, self.reason = void, reason


@dataclass
class Request:
    req_id: str
    map_dir: str
    map_digest: str
    capture_source: str               # bag / live
    t_ns: int                         # 采集时刻
    t_kind: str = "odom_header"       # odom_header(机器人钟,报文头)/ bag(录包时间)
    bag: str | None = None
    attempt_id: str = ""
    query_id: str = ""
    stage: str = ""
    level: str = "global"
    prior: tuple[float, float, float] | None = None   # x, y, 航向(度)
    local_radius_m: float = 5.0
    map_ref: list[str] | None = None
    loc_session: int | None = None
    backend_epoch: str | None = None
    src_seq: int | None = None
    local_s: float = 1.0
    forms: tuple[str, ...] = FORMS
    deadline_s: float = 45.0
    bbs_tmo_ms: int = 20000
    max_move_m: float = 0.05
    max_rot_deg: float = 2.0
    max_gap_s: float = 0.25
    extra: dict[str, Any] = field(default_factory=dict)


def _num(d: dict[str, Any], k: str, default: float, lo: float, hi: float) -> float:
    v = d.get(k, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ProtocolError("bad_request", f"{k} 不是有限数")
    if not lo <= float(v) <= hi:
        raise ProtocolError("bad_request", f"{k} = {v} 不在 [{lo}, {hi}]")
    return float(v)


def parse_request(line: str | bytes) -> Request:
    """一行 → :class:`Request`;不认 / 不合法 → :class:`ProtocolError`(带作废原因)。"""
    if len(line) > MAX_LINE:
        raise ProtocolError("bad_request", "请求太长")
    try:
        d = json.loads(line)
    except ValueError as e:
        raise ProtocolError("bad_request", f"不是 JSON: {e}") from None
    if not isinstance(d, dict):
        raise ProtocolError("bad_request", "不是对象")
    sch = d.get("schema")
    if sch != SCHEMA:
        raise ProtocolError("unsupported_schema",
                            f"只认 {SCHEMA},收到 {sch!r}" + ("(旧 D63 协议)" if sch is None
                                                            or sch in LEGACY_SCHEMAS else ""))
    for k in ("req_id", "map_dir", "map_digest"):
        if not isinstance(d.get(k), str) or not d[k]:
            raise ProtocolError("bad_request", f"缺 {k}")
    cap = d.get("capture")
    if not isinstance(cap, dict):
        raise ProtocolError("bad_request", "缺 capture")
    src = cap.get("source")
    if src not in SOURCES:
        raise ProtocolError("bad_request", f"capture.source 只能是 {SOURCES}")
    t = cap.get("t_ns")
    if isinstance(t, bool) or not isinstance(t, int):
        raise ProtocolError("bad_request", "capture.t_ns 要整数纳秒")
    if t < 0:
        raise ProtocolError("bad_request", "capture.t_ns 是负的(时间戳不可信)")
    t_kind = cap.get("t_kind", "odom_header")
    if t_kind not in ("odom_header", "bag"):
        raise ProtocolError("bad_request", "capture.t_kind 只能是 odom_header / bag")
    bag = cap.get("bag")
    if src == "bag" and not (isinstance(bag, str) and bag):
        raise ProtocolError("bad_request", "录包来源要 capture.bag")
    if src == "live" and t_kind != "odom_header":
        raise ProtocolError("bad_request", "在线来源只认机器人钟的报文头时间")
    level = d.get("level", "global")
    if level not in LEVELS:
        raise ProtocolError("bad_request", f"level 只能是 {LEVELS}")
    prior = d.get("prior")
    if prior is not None:
        if (not isinstance(prior, list) or len(prior) != 3
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           and math.isfinite(v) for v in prior)):
            raise ProtocolError("bad_request", "prior 要 [x, y, 航向度]")
        prior = (float(prior[0]), float(prior[1]), float(prior[2]))
    if level == "local" and prior is None:
        raise ProtocolError("bad_request", "局部重定位要 prior")
    forms = d.get("forms", list(FORMS))
    if (not isinstance(forms, list) or not forms or any(f not in FORMS for f in forms)
            or len(set(forms)) != len(forms)):
        raise ProtocolError("bad_request", f"forms 只能是 {FORMS} 的子集")
    ls = d.get("loc_session")
    seq = d.get("src_seq")
    return Request(
        req_id=d["req_id"], map_dir=d["map_dir"], map_digest=d["map_digest"],
        capture_source=src, t_ns=int(t), t_kind=t_kind, bag=bag if src == "bag" else None,
        attempt_id=str(d.get("attempt_id", ""))[:120], query_id=str(d.get("query_id", ""))[:200],
        stage=str(d.get("stage", ""))[:40], level=level, prior=prior,
        local_radius_m=_num(d, "local_radius_m", 5.0, 0.5, 50.0),
        map_ref=[str(v) for v in d["map_ref"]] if isinstance(d.get("map_ref"), list) else None,
        loc_session=ls if isinstance(ls, int) and not isinstance(ls, bool) else None,
        backend_epoch=str(d["backend_epoch"]) if d.get("backend_epoch") is not None else None,
        src_seq=seq if isinstance(seq, int) and not isinstance(seq, bool) else None,
        local_s=_num(d, "local_s", 1.0, 1.0, 3.0), forms=tuple(forms),
        deadline_s=_num(d, "deadline_s", 45.0, 0.1, 600.0),
        bbs_tmo_ms=int(_num(d, "bbs_tmo_ms", 20000, 100, 120000)),
        max_move_m=_num(d, "max_move_m", 0.05, 0.0, 0.5),
        max_rot_deg=_num(d, "max_rot_deg", 2.0, 0.0, 20.0),
        max_gap_s=_num(d, "max_gap_s", 0.25, 0.01, 2.0))


def void_reply(req_id: Any, void: str, reason: str, **kw: Any) -> dict[str, Any]:
    out = {"schema": SCHEMA, "req_id": req_id if isinstance(req_id, str) else None,
           "status": "void", "void": void, "reason": reason[:300], "forms": {}}
    out.update(kw)
    return out


def check_reply(d: Any, req_id: str) -> tuple[bool, str]:
    """客户端核对结果:schema、请求号。→ (能用, 不能用的原因)。"""
    if not isinstance(d, dict):
        return False, "bad_reply"
    if d.get("schema") != SCHEMA:
        return False, "unsupported_schema"
    if d.get("req_id") != req_id:
        return False, "stale_reply"
    if "decision" in d:
        return False, "bad_reply"            # 新协议顶层不该有 decision
    return True, ""
