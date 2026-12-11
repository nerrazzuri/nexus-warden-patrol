"""测试用:把第 1 / 2 轮测试里的「旧字段」请求翻成 ``loc3d/3``(场景和期望不变,只换协议形状)。

- ``prior`` + ``local_radius_m`` → ``window``(朝向半宽默认 180°,即旧语义「不限朝向」;
  ``trust`` 默认空 = 不是核过的位姿,和旧测试里运行时塞进来的没核过的候选一致);
- ``deadline_s``(相对)→ 工程模式 ``clock.deadline_mono_ns`` = 现在 + 秒数(本机启动号);
- ``loc_session`` / ``backend_epoch`` / ``src_seq`` / ``attempt_id`` → ``ident``;
- ``digest``:工程模式 = D81 摘要(给了就用给的,模拟错图);复现模式 = D63 清单摘要。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from nexwar_loc3d.budget import boot_id
from nexwar_loc3d.mapident import DIGEST_ALG, d81_digest
from nexwar_loc3d.mapmodel import manifest_digest
from nexwar_loc3d.protocol import SCHEMA, MapIdentity, parse_request

_D81: dict[str, str] = {}


def d81(map_dir: str | Path) -> str:
    k = str(map_dir)
    if k not in _D81:
        _D81[k] = d81_digest(map_dir)
    return _D81[k]


def ident_of(map_dir: str | Path, digest: str | None = None) -> MapIdentity:
    return MapIdentity(Path(map_dir).name, "v1", DIGEST_ALG, digest or d81(map_dir))


def warm(engine: Any, map_dir: str | Path, digest: str | None = None, wait_s: float = 120.0
         ) -> str:
    return engine.warm(ident_of(map_dir, digest), str(map_dir), wait_s=wait_s)


def build(map_dir: str | Path, *, mode: str = "engineered", **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"schema": SCHEMA, "mode": mode, "req_id": kw.pop("req_id", "r1"),
                         "capture": {"source": "bag", "bag": "/synthetic",
                                     "t_ns": 10_000_000_000, "t_kind": "bag"}}
    digest = kw.pop("digest", None)
    mp: dict[str, Any] = {"dir": str(map_dir)}
    if mode == "engineered":
        mi = ident_of(map_dir, digest)
        mp["identity"] = {"map_id": mi.map_id, "version": mi.version,
                          "digest_alg": mi.digest_alg, "digest": mi.digest}
    else:
        mp["digest_d63"] = digest or manifest_digest(map_dir)
    d["map"] = mp
    ident = {"loc_session": kw.pop("loc_session", 1), "backend_epoch": kw.pop("backend_epoch",
                                                                               "e1"),
             "src_seq": kw.pop("src_seq", 5), "attempt_id": kw.pop("attempt_id", "a1")}
    dl = float(kw.pop("deadline_s", 120.0))
    if mode == "engineered":
        ident["gen"] = kw.pop("gen", 1)
        d["clock"] = {"boot_id": kw.pop("boot_id", boot_id()),
                      "deadline_mono_ns": time.monotonic_ns() + int(dl * 1e9)}
    else:
        d["deadline_s"] = dl
    d["ident"] = ident
    prior = kw.pop("prior", None)
    rad = kw.pop("local_radius_m", None)
    yh = kw.pop("yaw_half_deg", 180.0)
    trust = kw.pop("trust", None)
    if prior is not None:
        d["window"] = {"x": prior[0], "y": prior[1], "yaw_deg": prior[2],
                       "radius_m": rad if rad is not None else 3.0, "yaw_half_deg": yh,
                       **({"trust": trust} if trust is not None else {})}
    d.update(kw)
    return d


def req(map_dir: str | Path, **kw: Any) -> Any:
    return parse_request(json.dumps(build(map_dir, **kw)))
