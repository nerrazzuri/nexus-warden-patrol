"""P3D-A7:地图身份统一绑定 —— **D81 是唯一权威**,D63 清单摘要降为派生记录。

- 权威身份 = D81 地图清单(``nexwar.backend/1`` 的 ``MapManifest``):``map_id``、``version``、
  ``digest_alg``(只认 ``tree_sha256/v1``)、``digest``。这里给它补上两件 D81 还没定的事:
  - 摘要怎么算:``tree_sha256(地图目录, skip = map_manifest.json)``(整个目录、路径进指纹;清单文件
    自己不算);
  - 清单放哪:地图目录里的 ``map_manifest.json``,或者**旁路清单库**(旧图离线迁移,见下)。
- worker 用的是**已核过的不可变快照**:把地图目录复制到
  ``<cache>/snap/<alg>/<digest>/``、文件设只读、
  对快照重算 D81 摘要,对上才用;之后建模型、T1 / T3 / T5 都只读快照。原目录后来被改不影响已核快照,
  也不会被当成同一张图。
- ``stat``(inode / 大小 / mtime_ns)只作缓存提示:快照上的 stat 变了 → 重新全量核;stat 没变不等于
  内容没变的证明,所以**首次**一定全量核,且快照目录只读、只有本进程写。
- 旧图(没有清单)::func:`migrate_legacy` 离线算摘要、写旁路清单库 ``<库>/<map_id>/<version>.json``,
  **不改原始历史地图目录**;标定号要人给(没标定的图 D81 不收)。

D63 清单摘要(5 个文件)仍算出来,写进证据 ``map.digest_d63``,只为对照旧影子记录。
"""
from __future__ import annotations

import json
import os
import shutil
import stat as _stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexwar_loc3d.mapmodel import manifest_digest
from nexwar_loc3d.protocol import MapIdentity

MAP_MANIFEST_NAME = "map_manifest.json"
DIGEST_ALG = "tree_sha256/v1"
SNAP_MARK = ".loc3d_verified.json"


class MapIdentityError(Exception):
    def __init__(self, void: str, reason: str) -> None:
        super().__init__(reason)
        self.void, self.reason = void, reason


def d81_digest(map_dir: str | Path, alg: str = DIGEST_ALG) -> str:
    if alg != DIGEST_ALG:
        raise MapIdentityError("unsupported_digest_alg", f"摘要算法 {alg!r} 不认识")
    from nexwar_contract.digest import tree_sha256
    return tree_sha256(Path(map_dir), skip=MAP_MANIFEST_NAME,
                       keep=lambda rel: not rel.startswith(SNAP_MARK))


def load_manifest(map_dir: str | Path, sidecar: str | Path | None = None,
                  map_ref: tuple[str, str] | None = None) -> dict[str, Any] | None:
    """地图目录里的清单,没有就去旁路清单库找(按 map_ref);都没有 → None(旧图)。经 D81 解析校验。"""
    from nexwar_contract.backend_manifest import parse_map_manifest
    cands = [Path(map_dir) / MAP_MANIFEST_NAME]
    if sidecar is not None and map_ref is not None:
        cands.append(Path(sidecar) / map_ref[0] / f"{map_ref[1]}.json")
    for p in cands:
        if p.is_file():
            m = parse_map_manifest(json.loads(p.read_text()))
            return m.to_wire()
    return None


def identity_of(manifest: dict[str, Any]) -> MapIdentity:
    return MapIdentity(manifest["map_id"], manifest["version"], manifest["digest_alg"],
                       manifest["digest"])


def migrate_legacy(map_dir: str | Path, store: str | Path, *, map_id: str, version: str,
                   calibration_ids: list[str], sensor_kind: str = "3d") -> Path:
    """旧图离线迁移:算 D81 摘要、写旁路清单(**不写进原地图目录**)。已有同名清单且内容不同 → 拒。"""
    from nexwar_contract.backend_manifest import SCHEMA, parse_map_manifest
    d = Path(map_dir)
    if (d / MAP_MANIFEST_NAME).exists():
        raise MapIdentityError("already_has_manifest", "这张图已经有清单,不用迁移")
    m = {"schema": SCHEMA, "map_id": map_id, "version": version, "sensor_kind": sensor_kind,
         "backend": {"2d": "nav2d", "3d": "nav3d"}[sensor_kind], "digest_alg": DIGEST_ALG,
         "digest": d81_digest(d), "calibration_ids": list(calibration_ids)}
    parse_map_manifest(m)                                  # 按 D81 规则校验(没标定的拒)
    out = Path(store) / map_id / f"{version}.json"
    if out.exists():
        old = json.loads(out.read_text())
        if old != m:
            raise MapIdentityError("manifest_conflict",
                                   f"旁路清单库里已有 {map_id}/{version},内容不同(不覆盖)")
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, sort_keys=True, indent=1))
    os.replace(tmp, out)
    return out


@dataclass
class Snapshot:
    path: Path
    identity: MapIdentity
    digest_d63: str
    verified_full: bool          # 这次是全量核过的(True)还是靠 stat 提示复用(False)


def _stats(root: Path) -> dict[str, list[int]]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != SNAP_MARK:
            s = p.stat()
            out[p.relative_to(root).as_posix()] = [s.st_ino, s.st_size, s.st_mtime_ns]
    return out


def _readonly(root: Path) -> None:
    for p in root.rglob("*"):
        if p.is_file():
            p.chmod(_stat.S_IRUSR | _stat.S_IRGRP)
    for p in sorted([root, *[q for q in root.rglob("*") if q.is_dir()]], reverse=True):
        p.chmod(_stat.S_IRUSR | _stat.S_IXUSR | _stat.S_IRGRP | _stat.S_IXGRP)


def _rm(root: Path) -> None:
    if not root.exists():
        return
    for p in [root, *root.rglob("*")]:
        try:
            p.chmod(_stat.S_IRWXU)
        except OSError:
            pass
    shutil.rmtree(root, ignore_errors=True)


def snapshot(map_dir: str | Path, ident: MapIdentity, cache: str | Path,
             expired: Any = None) -> Snapshot:
    """→ 已核过的不可变快照。对不上 → :class:`MapIdentityError`(``map_mismatch`` 等)。

    ``expired()`` 给了就在复制 / 核对的间隙查(预热被撤销时不白干完)。"""
    if ident.digest_alg != DIGEST_ALG:
        raise MapIdentityError("unsupported_digest_alg", f"摘要算法 {ident.digest_alg!r} 不认识")
    snap = Path(cache) / "snap" / "tree_sha256_v1" / ident.digest
    mark = snap / SNAP_MARK
    if mark.is_file():
        try:
            rec = json.loads(mark.read_text())
        except ValueError:
            rec = {}
        if rec.get("digest") == ident.digest and rec.get("stats") == _stats(snap):
            return Snapshot(snap, ident, rec.get("digest_d63", ""), verified_full=False)
        _rm(snap)                                          # stat 对不上:不信,重做
    src = Path(map_dir)
    if not src.is_dir():
        raise MapIdentityError("map_error", f"地图目录不在:{src}")
    tmp = snap.with_name(snap.name + f".tmp{os.getpid()}")
    _rm(tmp)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    try:
        for p in sorted(src.rglob("*")):
            if expired is not None and expired():
                raise MapIdentityError("cancelled", "预热被撤销 / 超时")
            rel = p.relative_to(src)
            if p.is_dir():
                (tmp / rel).mkdir(parents=True, exist_ok=True)
            elif p.is_file() and rel.as_posix() != MAP_MANIFEST_NAME:
                (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, tmp / rel)
        got = d81_digest(tmp)
        if got != ident.digest:
            raise MapIdentityError("map_mismatch",
                                   "地图目录内容跟 D81 身份对不上(换图 / 改过 / 错图)")
        d63 = manifest_digest(tmp)
        _rm(snap)
        tmp.rename(snap)
    except BaseException:
        _rm(tmp)
        raise
    (snap / SNAP_MARK).write_text(json.dumps({"digest": ident.digest, "digest_d63": d63,
                                              "stats": _stats(snap)}))
    _readonly(snap)
    return Snapshot(snap, ident, d63, verified_full=True)
