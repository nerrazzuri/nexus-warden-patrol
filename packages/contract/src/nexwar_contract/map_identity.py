"""D81 地图身份的**唯一**规则(第 4 轮 D1:所有模块共用这一份,不各自定义)。

- 权威身份 = 地图清单(:class:`~nexwar_contract.backend_manifest.MapManifest`):``map_id``、
  ``version``、``digest_alg``、``digest``。
- 摘要怎么算(``tree_sha256/v1``)::func:`map_tree_digest` =
  :func:`~nexwar_contract.digest.tree_sha256`(整个地图目录、相对路径进指纹),**不算**清单文件自己(:data:`MAP_MANIFEST_NAME`),也不算以
  :data:`DERIVED_PREFIX` 开头的派生标记文件(快照核对记录)。
- 清单放哪:地图目录里的 :data:`MAP_MANIFEST_NAME`;旧图(没有清单)由离线迁移写进**旁路清单库**
  ``<库>/<map_id>/<version>.json``(:func:`sidecar_path`),**不改原始地图目录**。
- 读清单 :func:`read_manifest` **每次都重新读**(清单很小;不缓存 —— 同名清单内容变了要看得见)。
- 核内容 :func:`verify_map_dir`:按清单的算法重算目录摘要,对上才算这张图。代理(实时循环里)**不**
  调它 —— 内容由三维 worker 在自己的快照上核(不阻塞定位 / 控制循环)。

**预留**(第 4 轮 D6,本轮**不实现**):清单可以带 ``layers``,键只能是 :data:`RESERVED_LAYERS`
(语义层、视觉地标层、地理坐标层、拓扑层),值只能是 ``{"status": "reserved"}``。

**标定证据**(第 4 轮 D5):``calibration_ids`` 只是编号;旧图迁移必须给**真实标定记录**
(:func:`calibration_record`),清单里记下每条记录的摘要和机型(``calibration_evidence``)。填一个编号
不算标定。:func:`calibration_applies` 判这份标定能不能用在某台机型上(G:D1 Max 的标定没经独立验证
不能直接给 D1 Ultra 用)。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexwar_contract.backend_manifest import MapManifest, parse_map_manifest
from nexwar_contract.digest import sha256_file, tree_sha256
from nexwar_contract.errors import ContractError

MAP_MANIFEST_NAME = "map_manifest.json"
DIGEST_ALG = "tree_sha256/v1"
#: 派生标记文件(快照核对记录等)的前缀:不进地图摘要
DERIVED_PREFIX = ".loc3d_"
#: 地图契约预留的层(本轮只预留名字,不实现)
RESERVED_LAYERS = ("semantic", "visual_landmarks", "geo", "topology")
#: 商业适配机型(第 4 轮 G);标定记录的 ``robot_model`` 只认这些
ROBOT_MODELS = ("d1max", "d1ultra")
#: 标定记录必填字段
CAL_FIELDS = ("calibration_id", "robot_model", "robot_serial", "sensor", "method",
              "performed_at", "data_sha256")


@dataclass(frozen=True)
class MapId:
    map_id: str
    version: str
    digest_alg: str
    digest: str

    def as_tuple(self) -> tuple[str, str, str, str]:
        return (self.map_id, self.version, self.digest_alg, self.digest)


def map_tree_digest(map_dir: str | Path, alg: str = DIGEST_ALG) -> str:
    """D81 地图目录摘要(唯一算法)。"""
    if alg != DIGEST_ALG:
        raise ContractError(f"地图摘要算法 {alg!r} 不认识(只认 {DIGEST_ALG})")
    return tree_sha256(Path(map_dir), skip=MAP_MANIFEST_NAME,
                       keep=lambda rel: not rel.rsplit("/", 1)[-1].startswith(DERIVED_PREFIX))


def sidecar_path(store: str | Path, map_id: str, version: str) -> Path:
    if not map_id or "/" in map_id or ".." in map_id or not version or "/" in version \
            or ".." in version:
        raise ContractError(f"旁路清单库路径不合法:{map_id!r}/{version!r}")
    return Path(store) / map_id / f"{version}.json"


def read_manifest(map_dir: str | Path | None, *, store: str | Path | None = None,
                  map_ref: tuple[str, str] | None = None) -> MapManifest | None:
    """地图目录里的清单;没有就按 ``map_ref`` 查旁路清单库;都没有 → None(旧图)。

    **每次都重新读**(不缓存)。清单坏了 → :class:`ContractError`(调用方按「没有可用身份」处理)。"""
    cands = [Path(map_dir) / MAP_MANIFEST_NAME] if map_dir else []
    if store and map_ref is not None:
        cands.append(sidecar_path(store, str(map_ref[0]), str(map_ref[1])))
    for p in cands:
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ContractError(f"地图清单读不了:{p}:{exc}") from exc
            m = parse_map_manifest(raw)
            check_layers(raw.get("layers"))
            return m
    return None


def map_id_of(m: MapManifest) -> MapId:
    return MapId(m.map_id, m.version, m.digest_alg, m.digest)


def verify_map_dir(map_dir: str | Path, ident: MapId) -> tuple[bool, str]:
    """按身份的算法重算目录摘要 → (对上没有, 算出来的摘要)。慢(读整张图):别在实时循环里调。"""
    got = map_tree_digest(map_dir, ident.digest_alg)
    return got == ident.digest, got


def check_layers(layers: Any) -> None:
    """预留层:只认 :data:`RESERVED_LAYERS`,值只能是 ``{"status": "reserved"}``(本轮不实现)。"""
    if layers is None:
        return
    if not isinstance(layers, dict):
        raise ContractError("地图清单:layers 要是对象")
    for k, v in layers.items():
        if k not in RESERVED_LAYERS:
            raise ContractError(f"地图清单:layers 只预留 {RESERVED_LAYERS}:{k!r}")
        if v != {"status": "reserved"}:
            raise ContractError(f"地图清单:layers.{k} 本轮只能是预留(status=reserved)")


# ---------------------------------------------------------------- 标定证据(D5 / G)
def calibration_record(path: str | Path) -> dict[str, Any]:
    """读一条真实标定记录(JSON 文件)并核字段 → 清单里的 ``calibration_evidence`` 一项
    ``{id, robot_model, robot_serial, sensor, record_sha256}``。

    拒:字段不全、机型不认识、标成占位 / 合成 / 示例(``placeholder`` / ``synthetic`` / ``example``
    为真)、数据摘要不是 64 位十六进制。只核**记录形状**;标定做得对不对由标定流程负责。"""
    p = Path(path)
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContractError(f"标定记录读不了:{p}:{exc}") from exc
    if not isinstance(rec, dict):
        raise ContractError(f"标定记录要是 JSON 对象:{p}")
    miss = [k for k in CAL_FIELDS if not isinstance(rec.get(k), str) or not rec.get(k)]
    if miss:
        raise ContractError(f"标定记录缺字段 {miss}(只填标定编号不算标定):{p}")
    if any(rec.get(k) for k in ("placeholder", "synthetic", "example")):
        raise ContractError(f"标定记录标成占位 / 合成 / 示例,不能当真实标定:{p}")
    if rec["robot_model"] not in ROBOT_MODELS:
        raise ContractError(f"标定记录机型 {rec['robot_model']!r} 不认识(只认 {ROBOT_MODELS})")
    d = rec["data_sha256"]
    if len(d) != 64 or any(c not in "0123456789abcdef" for c in d):
        raise ContractError(f"标定记录 data_sha256 要是 64 位小写十六进制:{p}")
    return {"id": rec["calibration_id"], "robot_model": rec["robot_model"],
            "robot_serial": rec["robot_serial"], "sensor": rec["sensor"],
            "record_sha256": sha256_file(p)}


def check_calibration_evidence(ev: Any, ids: tuple[str, ...]) -> None:
    if ev is None:
        return
    if not isinstance(ev, list) or not ev:
        raise ContractError("地图清单:calibration_evidence 要是非空列表")
    for e in ev:
        if not isinstance(e, dict) or set(e) != {"id", "robot_model", "robot_serial", "sensor",
                                                  "record_sha256"}:
            raise ContractError("地图清单:calibration_evidence 每项要有 id / robot_model / "
                                "robot_serial / sensor / record_sha256")
        if e["robot_model"] not in ROBOT_MODELS:
            raise ContractError(f"地图清单:标定机型 {e['robot_model']!r} 不认识")
    if sorted(e["id"] for e in ev) != sorted(ids):
        raise ContractError("地图清单:calibration_evidence 跟 calibration_ids 对不上")


def calibration_applies(evidence: list[dict[str, Any]] | None, robot_model: str | None
                        ) -> tuple[str, str]:
    """→ (``VALID`` / ``UNKNOWN`` / ``INVALID``, 原因)。没有标定证据、或不知道本机机型 → UNKNOWN;
    证据里有别的机型(如 D1 Max 的标定拿到 D1 Ultra 上)→ INVALID。"""
    if not evidence:
        return "UNKNOWN", "清单没有标定证据(只有编号):判不了这份标定能不能用在本机"
    if not robot_model:
        return "UNKNOWN", "不知道本机机型:判不了标定适不适用"
    if robot_model not in ROBOT_MODELS:
        return "UNKNOWN", f"本机机型 {robot_model!r} 不在商业适配范围"
    other = sorted({e.get("robot_model") for e in evidence} - {robot_model})
    if other:
        return "INVALID", f"标定是 {other} 机型的,不能直接用在 {robot_model}(要独立标定 / 验证)"
    return "VALID", ""
