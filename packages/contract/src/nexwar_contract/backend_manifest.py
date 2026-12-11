"""D81(第 7A.1 阶段):后端 / 地图清单 + 能力上报的 schema —— 隔离,默认不接线。

三样东西都带 ``schema``,**认不出的 schema 整条拒**,没有 schema 的(旧格式)不静默解释:

- 地图清单 :class:`MapManifest`:这张图是哪种雷达、哪套后端建的,摘要用哪种**算法**(``digest_alg``)。
  不同算法的摘要**不能直接比**(:func:`digests_comparable`);旧图没有清单 → :data:`LEGACY_MAP`,
  只能当「种类未知」,自动选择一律拒。
- 后端握手 :class:`BackendHello`:后端进程报自己是哪种(2D / 3D)、哪一代、用哪份标定。
- 能力上报 :class:`BackendCapability`:代理报给站点 / App / 网页的当前后端、地图种类、标定身份、
  状态和拒绝原因。旧代理不报 → 站点按「受限」处理(不派自主),见 :func:`capability_verdict`。

**跟 D70 兼容级别的关系**:本模块默认不接线,所以 ``AGENT_LEVEL`` 不变(4)。要在生产里打开 D81,
站点和代理都要认这份 schema —— 那时候代理级别加一、站点先升(写在 D81 文档里,本轮不改)。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from nexwar_contract.errors import ContractError

SCHEMA = "nexwar.backend/1"
#: 认得的地图摘要算法。``tree_sha256/v1`` = :func:`nexwar_contract.digest.tree_sha256`(整个地图目录)
DIGEST_ALGS = ("tree_sha256/v1",)
KINDS = ("2d", "3d")
BACKENDS = ("nav2d", "nav3d")
STATES = ("DISCOVER", "IDENTIFY", "VALIDATE", "START_BACKEND", "VERIFY_LOCALIZATION", "READY",
          "BLOCKED", "REVOKE_AND_STOP")
LEGACY_MAP = "legacy_map_no_manifest"
LEGACY_CAPABILITY = "legacy_agent_no_backend_capability"


def _s(d: dict[str, Any], k: str, what: str, *, empty: bool = False, limit: int = 128) -> str:
    v = d.get(k)
    if not isinstance(v, str) or len(v) > limit or (not empty and not v):
        raise ContractError(f"{what}:{k} 要是{'' if empty else '非空'}字符串(最多 {limit} 字)")
    return v


def _schema(d: Any, what: str) -> None:
    if not isinstance(d, dict):
        raise ContractError(f"{what}:要是 JSON 对象")
    s = d.get("schema")
    if s is None:
        raise ContractError(f"{what}:没有 schema(旧格式,不静默解释)")
    if s != SCHEMA:
        raise ContractError(f"{what}:schema {s!r} 不认识(只认 {SCHEMA})")


def _no_extra(d: dict[str, Any], allowed: set[str], what: str) -> None:
    extra = set(d) - allowed
    if extra:
        raise ContractError(f"{what}:不认识的字段 {sorted(extra)}(加字段要升 schema)")


@dataclass(frozen=True)
class MapManifest:
    map_id: str
    version: str
    sensor_kind: str
    backend: str
    digest_alg: str
    digest: str
    #: 建图用的那台(那几台)雷达的标定身份;定位时要跟当前雷达标定对得上
    calibration_ids: tuple[str, ...]
    schema: str = SCHEMA
    #: 第 4 轮 D5:真实标定记录的摘要(见 :func:`nexwar_contract.map_identity.calibration_record`)
    calibration_evidence: tuple[dict[str, Any], ...] = field(default=(), hash=False)
    #: 第 4 轮 D6:预留层(只预留,不实现)
    layers: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    def to_wire(self) -> dict[str, Any]:
        d = asdict(self)
        d["calibration_ids"] = list(self.calibration_ids)
        if self.calibration_evidence:
            d["calibration_evidence"] = [dict(e) for e in self.calibration_evidence]
        else:
            d.pop("calibration_evidence")
        if not self.layers:
            d.pop("layers")
        return d


def parse_map_manifest(d: Any) -> MapManifest:
    what = "地图清单"
    _schema(d, what)
    # 第 4 轮:``layers``(预留层,只能是 reserved)、``calibration_evidence``(真实标定记录的摘要)
    # 是可选字段;旧解析器见到会整条拒(= 当旧图,自动选择一律拒),安全方向
    _no_extra(d, {"schema", "map_id", "version", "sensor_kind", "backend", "digest_alg", "digest",
                  "calibration_ids", "layers", "calibration_evidence"}, what)
    kind = _s(d, "sensor_kind", what)
    if kind not in KINDS:
        raise ContractError(f"{what}:sensor_kind 要是 {KINDS}:{kind!r}")
    be = _s(d, "backend", what)
    if be not in BACKENDS or be != {"2d": "nav2d", "3d": "nav3d"}[kind]:
        raise ContractError(f"{what}:backend {be!r} 跟 sensor_kind {kind} 对不上")
    alg = _s(d, "digest_alg", what)
    if alg not in DIGEST_ALGS:
        raise ContractError(f"{what}:摘要算法 {alg!r} 不认识")
    cal = d.get("calibration_ids")
    if not isinstance(cal, list) or not cal or not all(isinstance(c, str) and c for c in cal):
        raise ContractError(f"{what}:calibration_ids 要是非空字符串列表(没标定的图不能用)")
    from nexwar_contract.map_identity import check_calibration_evidence, check_layers
    check_layers(d.get("layers"))
    check_calibration_evidence(d.get("calibration_evidence"), tuple(cal))
    ev = d.get("calibration_evidence")
    return MapManifest(_s(d, "map_id", what), _s(d, "version", what), kind, be, alg,
                       _s(d, "digest", what), tuple(cal),
                       calibration_evidence=tuple(dict(e) for e in ev) if ev else (),
                       layers=dict(d.get("layers") or {}))


def digests_comparable(a: MapManifest, b: MapManifest) -> bool:
    """只有同一种摘要算法才能比;不同算法的摘要不同**不说明**图不同,相同也不说明相同。"""
    return a.digest_alg == b.digest_alg


def same_map(a: MapManifest, b: MapManifest) -> bool | None:
    """``True`` / ``False`` / ``None``(算法不同,比不了 —— 调用方按不是同一张处理)。"""
    if not digests_comparable(a, b):
        return None
    return (a.map_id, a.version, a.digest) == (b.map_id, b.version, b.digest)


@dataclass(frozen=True)
class BackendHello:
    """后端进程(2D 或 3D 定位导航)连上代理时的第一条。"""
    backend: str
    sensor_kind: str
    gen: int
    calibration_id: str
    name: str = ""
    version: str = ""
    schema: str = SCHEMA


def parse_backend_hello(d: Any) -> BackendHello:
    what = "后端握手"
    _schema(d, what)
    _no_extra(d, {"schema", "backend", "sensor_kind", "gen", "calibration_id", "name", "version"},
              what)
    be, kind = _s(d, "backend", what), _s(d, "sensor_kind", what)
    if be not in BACKENDS or kind not in KINDS or be != {"2d": "nav2d", "3d": "nav3d"}[kind]:
        raise ContractError(f"{what}:后端 {be!r} / 种类 {kind!r} 不认识或对不上")
    g = d.get("gen")
    if isinstance(g, bool) or not isinstance(g, int) or g < 1:
        raise ContractError(f"{what}:gen 要是正整数")
    return BackendHello(be, kind, g, _s(d, "calibration_id", what),
                        _s(d, "name", what, empty=True, limit=64),
                        _s(d, "version", what, empty=True, limit=64))


@dataclass(frozen=True)
class BackendCapability:
    """代理 → 站点 / App / 网页:当前后端的实际情况。``READY`` 只说后端能用,**不是**运动许可。"""
    state: str
    reason: str
    gen: int
    backend: str | None
    map_kind: str | None
    map_id: str | None
    map_version: str | None
    calibration_ids: tuple[str, ...]
    sensors: tuple[tuple[str, str, str], ...]          # (sensor_id, model, kind)
    identity_sources: tuple[str, ...] = ()             # 每台雷达的身份从哪来(设备自报 / 装机登记)
    schema: str = SCHEMA

    def to_wire(self) -> dict[str, Any]:
        d = asdict(self)
        d["calibration_ids"] = list(self.calibration_ids)
        d["sensors"] = [list(s) for s in self.sensors]
        d["identity_sources"] = list(self.identity_sources)
        return d


def parse_capability(d: Any) -> BackendCapability:
    what = "后端能力"
    _schema(d, what)
    _no_extra(d, {"schema", "state", "reason", "gen", "backend", "map_kind", "map_id",
                  "map_version", "calibration_ids", "sensors", "identity_sources"}, what)
    st = _s(d, "state", what)
    if st not in STATES:
        raise ContractError(f"{what}:state {st!r} 不认识")
    sensors = d.get("sensors")
    if not isinstance(sensors, list) or not all(
            isinstance(s, list) and len(s) == 3 and all(isinstance(x, str) for x in s)
            for s in sensors):
        raise ContractError(f"{what}:sensors 格式不对")
    return BackendCapability(st, _s(d, "reason", what, empty=True, limit=512), int(d["gen"]),
                             d.get("backend"), d.get("map_kind"), d.get("map_id"),
                             d.get("map_version"), tuple(d.get("calibration_ids") or ()),
                             tuple(tuple(s) for s in sensors),
                             tuple(d.get("identity_sources") or ()))


def capability_verdict(raw: Any) -> tuple[str, str]:
    """站点看代理报上来的能力:``("ready", "")`` / ``("limited", 原因)`` / ``("reject", 原因)``。
    没报(旧代理)= 受限:不派自主;报了但格式不对 = 拒。"""
    if raw is None:
        return "limited", LEGACY_CAPABILITY
    try:
        c = parse_capability(raw)
    except ContractError as e:
        return "reject", str(e)
    if c.state != "READY":
        return "limited", f"{c.state}: {c.reason}"
    return "ready", ""
