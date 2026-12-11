"""三维核验 worker 的版本化 IPC(一行 JSON 请求 → 一行 JSON 结果)。

版本 ``loc3d/3``(第 3 轮;``loc3d/2`` 起不再接受 —— 旧客户端拿到 ``unsupported_schema``,不会把新
证据误读成可信)。规矩:

- 请求 ``schema`` 不是 :data:`SCHEMA` → worker **不算**,回 ``void = unsupported_schema``;
- 结果**顶层没有** ``decision``;研究门结论只在每个形式的 ``research_gate`` 里,带 ``research_only``;
- 两种**运行模式**分开(``mode``):
  - ``research_repro``:冻结复现(全图 T1 / T3 / T5、冻结 ``bbs_cli``、相对截止 ``deadline_s``、
    D63 清单摘要)。只给离线回归用;
  - ``engineered``:工程行为 —— 单调钟**绝对截止**(``clock.deadline_mono_ns`` + 本机 ``boot_id``)、
    D81 地图身份(``map.identity``)、身份代次(``ident.gen``)、局部窗口(``window``)、轻量核验
    (``op = check``)。
- 结果回显请求的身份(``ident``、``map``、``clock``):客户端逐项核,对不上就不用。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

SCHEMA = "loc3d/3"
LEGACY_SCHEMAS = ("u3-shadow/1", "loc3d/2")
LEVELS = ("known", "tracking", "local", "global", "consistency")
#: 第 4 轮 B2:只做轻量核验(``op = check``)的级别;``consistency`` = 对生产候选的一致性检查
CHECK_LEVELS = ("known", "tracking", "consistency")
FORMS = ("S", "L")
SOURCES = ("bag", "live")
MODES = ("engineered", "research_repro")
OPS = ("query", "check", "warm")
MAX_LINE = 1 << 20


class ProtocolError(ValueError):
    def __init__(self, void: str, reason: str) -> None:
        super().__init__(reason)
        self.void, self.reason = void, reason


@dataclass(frozen=True)
class Window:
    """局部搜索窗口(放平地图系):中心 = 预测的可信先验;位置半径、朝向半宽**分开**。"""
    x: float
    y: float
    yaw_deg: float
    radius_m: float
    yaw_half_deg: float
    #: 窗口中心的来历(代理填):``verified``(真的核过的位姿)、``source``、``age_s``、
    #: ``sigma_pos_m``、``sigma_yaw_deg``、``segment``(同一段连续里程)…… 没有 / 不是核过的 →
    #: 窗口里的解只当「窗口内描述」,位置不记有效。
    trust: dict[str, Any] = field(default_factory=dict)

    @property
    def verified(self) -> bool:
        return self.trust.get("verified") is True


@dataclass(frozen=True)
class MapIdentity:
    """D81 权威地图身份(``nexwar_contract.backend_manifest.MapManifest`` 的身份部分)。"""
    map_id: str
    version: str
    digest_alg: str
    digest: str


@dataclass
class Request:
    req_id: str
    map_dir: str
    mode: str = "engineered"
    op: str = "query"
    map_digest: str = ""                      # research_repro:D63 清单摘要
    map_identity: MapIdentity | None = None   # engineered:D81
    capture_source: str = "bag"
    t_ns: int = 0
    t_kind: str = "odom_header"
    bag: str | None = None
    #: engineered:本机启动号(CLOCK_MONOTONIC 同一启动才可比)
    boot_id: str | None = None
    deadline_mono_ns: int | None = None       # engineered:绝对截止(CLOCK_MONOTONIC 纳秒)
    deadline_s: float = 45.0                  # research_repro:相对截止
    ident: dict[str, Any] = field(default_factory=dict)
    level: str = "global"
    window: Window | None = None
    pose: tuple[float, float, float] | None = None    # op = check:要核的位姿(度)
    prod2d_hint: list[list[float]] | None = None      # 局部:生产这一步已有的二维结果(只记)
    local_s: float = 1.0
    forms: tuple[str, ...] = FORMS
    bbs_tmo_ms: int = 20000
    max_move_m: float = 0.05
    max_rot_deg: float = 2.0
    max_gap_s: float = 0.25
    #: 在线缓冲滞后上限:None = 没有 CAL 门槛(只记,判 UNKNOWN)
    max_lag_s: float | None = None

    # 兼容旧字段名(证据里沿用)
    @property
    def attempt_id(self) -> str:
        return str(self.ident.get("attempt_id", ""))

    @property
    def query_id(self) -> str:
        return str(self.ident.get("query_id", ""))

    @property
    def stage(self) -> str:
        return str(self.ident.get("stage", ""))

    @property
    def loc_session(self) -> Any:
        return self.ident.get("loc_session")

    @property
    def backend_epoch(self) -> Any:
        return self.ident.get("backend_epoch")

    @property
    def src_seq(self) -> Any:
        return self.ident.get("src_seq")

    @property
    def map_ref(self) -> Any:
        return self.ident.get("map_ref")

    @property
    def prior(self) -> tuple[float, float, float] | None:
        w = self.window
        return None if w is None else (w.x, w.y, w.yaw_deg)

    @property
    def local_radius_m(self) -> float | None:
        return None if self.window is None else self.window.radius_m


def _num(d: dict[str, Any], k: str, default: float, lo: float, hi: float) -> float:
    v = d.get(k, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ProtocolError("bad_request", f"{k} 不是有限数")
    if not lo <= float(v) <= hi:
        raise ProtocolError("bad_request", f"{k} = {v} 不在 [{lo}, {hi}]")
    return float(v)


def _fin(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


IDENT_KEYS = ("agent_boot", "gen", "loc_session", "backend_epoch", "map_ref", "src_seq",
              "attempt_id", "query_id", "stage")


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
                            f"只认 {SCHEMA},收到 {sch!r}" + ("(旧协议)" if sch is None
                                                            or sch in LEGACY_SCHEMAS else ""))
    mode = d.get("mode")
    if mode not in MODES:
        raise ProtocolError("bad_request", f"mode 只能是 {MODES}")
    op = d.get("op", "query")
    if op not in OPS:
        raise ProtocolError("bad_request", f"op 只能是 {OPS}")
    if not isinstance(d.get("req_id"), str) or not d["req_id"]:
        raise ProtocolError("bad_request", "缺 req_id")
    mp = d.get("map")
    if not isinstance(mp, dict) or not isinstance(mp.get("dir"), str) or not mp["dir"]:
        raise ProtocolError("bad_request", "缺 map.dir")
    r = Request(req_id=d["req_id"], map_dir=mp["dir"], mode=mode, op=op)

    # ---- 地图身份
    if mode == "engineered":
        mi = mp.get("identity")
        if not isinstance(mi, dict) or not all(isinstance(mi.get(k), str) and mi.get(k)
                                               for k in ("map_id", "version", "digest_alg",
                                                         "digest")):
            raise ProtocolError("legacy_map_no_manifest",
                                "工程模式要 D81 地图身份(map.identity:map_id / version / "
                                "digest_alg / digest);旧图先做离线清单迁移")
        r.map_identity = MapIdentity(mi["map_id"], mi["version"], mi["digest_alg"], mi["digest"])
    else:
        if not isinstance(mp.get("digest_d63"), str) or not mp["digest_d63"]:
            raise ProtocolError("bad_request", "复现模式要 map.digest_d63")
        r.map_digest = mp["digest_d63"]

    # ---- 时钟
    if mode == "engineered":
        ck = d.get("clock")
        if not isinstance(ck, dict) or not isinstance(ck.get("boot_id"), str) \
                or not ck["boot_id"] or not _int(ck.get("deadline_mono_ns")):
            raise ProtocolError("bad_request", "工程模式要 clock.boot_id + clock.deadline_mono_ns")
        r.boot_id, r.deadline_mono_ns = ck["boot_id"], int(ck["deadline_mono_ns"])
        if "deadline_s" in d:
            raise ProtocolError("bad_request", "工程模式不收相对截止 deadline_s(只认绝对单调截止)")
    else:
        r.deadline_s = _num(d, "deadline_s", 45.0, 0.1, 600.0)

    # ---- 身份(原样回显,客户端核)
    idn = d.get("ident")
    if idn is not None and not isinstance(idn, dict):
        raise ProtocolError("bad_request", "ident 要是对象")
    idn = dict(idn or {})
    if set(idn) - set(IDENT_KEYS):
        extra = sorted(set(idn) - set(IDENT_KEYS))
        raise ProtocolError("bad_request", f"ident 有不认识的字段 {extra}")
    if mode == "engineered" and not _int(idn.get("gen")):
        raise ProtocolError("bad_request", "工程模式要 ident.gen(身份代次)")
    r.ident = idn

    if op == "warm":
        return r

    # ---- 采集
    cap = d.get("capture")
    if not isinstance(cap, dict):
        raise ProtocolError("bad_request", "缺 capture")
    src = cap.get("source")
    if src not in SOURCES:
        raise ProtocolError("bad_request", f"capture.source 只能是 {SOURCES}")
    t = cap.get("t_ns")
    if not _int(t):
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
    r.capture_source, r.t_ns, r.t_kind = src, int(t), t_kind
    r.bag = bag if src == "bag" else None

    # ---- 级别 / 窗口 / 核验位姿
    level = d.get("level", "global")
    if level not in LEVELS:
        raise ProtocolError("bad_request", f"level 只能是 {LEVELS}")
    r.level = level
    w = d.get("window")
    if level == "local":
        if mode != "engineered":
            raise ProtocolError("bad_request", "局部重定位只在工程模式(复现模式只有全图)")
        if not isinstance(w, dict) or not all(_fin(w.get(k)) for k in
                                              ("x", "y", "yaw_deg", "radius_m", "yaw_half_deg")):
            raise ProtocolError("bad_request", "局部重定位要 window{x, y, yaw_deg, radius_m, "
                                               "yaw_half_deg}")
        if not 0.5 <= w["radius_m"] <= 50.0 or not 1.0 <= w["yaw_half_deg"] <= 180.0:
            raise ProtocolError("bad_request", "window 半径 / 朝向半宽超范围")
        tr = w.get("trust", {})
        if not isinstance(tr, dict):
            raise ProtocolError("bad_request", "window.trust 要是对象")
        r.window = Window(float(w["x"]), float(w["y"]), float(w["yaw_deg"]),
                          float(w["radius_m"]), float(w["yaw_half_deg"]), dict(tr))
    elif w is not None:
        raise ProtocolError("bad_request", "只有 level = local 才带 window")
    if op == "check":
        if mode != "engineered" or level not in CHECK_LEVELS:
            raise ProtocolError("bad_request",
                                "轻量核验(check)只给工程模式的 known / tracking / consistency")
        p = d.get("pose")
        if not isinstance(p, list) or len(p) != 3 or not all(_fin(v) for v in p):
            raise ProtocolError("bad_request", "check 要 pose [x, y, 航向度]")
        r.pose = (float(p[0]), float(p[1]), float(p[2]))
    elif level in CHECK_LEVELS:
        raise ProtocolError("bad_request",
                            "known / tracking / consistency 不做候选搜索(只能 op = check)")
    hint = d.get("prod2d_hint")
    if hint is not None:
        if not isinstance(hint, list) or not all(isinstance(h, list) and len(h) == 3
                                                 and all(_fin(v) for v in h) for h in hint):
            raise ProtocolError("bad_request", "prod2d_hint 要 [[x, y, 航向度], ...]")
        r.prod2d_hint = [[float(v) for v in h] for h in hint[:12]]
    forms = d.get("forms", list(FORMS))
    if (not isinstance(forms, list) or not forms or any(f not in FORMS for f in forms)
            or len(set(forms)) != len(forms)):
        raise ProtocolError("bad_request", f"forms 只能是 {FORMS} 的子集")
    r.forms = tuple(forms)
    r.local_s = _num(d, "local_s", 1.0, 1.0, 3.0)
    r.bbs_tmo_ms = int(_num(d, "bbs_tmo_ms", 20000, 100, 120000))
    r.max_move_m = _num(d, "max_move_m", 0.05, 0.0, 0.5)
    r.max_rot_deg = _num(d, "max_rot_deg", 2.0, 0.0, 20.0)
    r.max_gap_s = _num(d, "max_gap_s", 0.25, 0.01, 2.0)
    ml = d.get("max_lag_s")
    if ml is not None:
        r.max_lag_s = _num(d, "max_lag_s", 0.0, 0.0, 10.0)
    return r


def echo(req: Request | None) -> dict[str, Any]:
    """结果里回显的请求身份(客户端逐项核)。"""
    if req is None:
        return {}
    out: dict[str, Any] = {"mode": req.mode, "op": req.op, "ident": dict(req.ident),
                           "map": {"dir": req.map_dir}}
    if req.map_identity is not None:
        mi = req.map_identity
        out["map"]["identity"] = {"map_id": mi.map_id, "version": mi.version,
                                  "digest_alg": mi.digest_alg, "digest": mi.digest}
    if req.map_digest:
        out["map"]["digest_d63"] = req.map_digest
    if req.deadline_mono_ns is not None:
        out["clock"] = {"boot_id": req.boot_id, "deadline_mono_ns": req.deadline_mono_ns}
    return out


def void_reply(req_id: Any, void: str, reason: str, req: Request | None = None,
               **kw: Any) -> dict[str, Any]:
    """作废结果:**不带**任何位姿 / 种子 / 结论(``forms`` 为空)。"""
    out = {"schema": SCHEMA, "req_id": req_id if isinstance(req_id, str) else None,
           "status": "void", "void": void, "reason": reason[:300], "forms": {}}
    out.update(echo(req))
    out.update(kw)
    return out


def check_reply(d: Any, req_id: str) -> tuple[bool, str]:
    """只核协议和请求号(完整核对见代理 ``Loc3DProvider.parse``)。"""
    if not isinstance(d, dict):
        return False, "bad_reply"
    if d.get("schema") != SCHEMA:
        return False, "unsupported_schema"
    if d.get("req_id") != req_id:
        return False, "stale_reply"
    if "decision" in d:
        return False, "bad_reply"            # 新协议顶层不该有 decision
    return True, ""
