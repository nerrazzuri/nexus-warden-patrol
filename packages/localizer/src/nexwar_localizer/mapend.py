"""D69:建图终点记录的落盘 / 读回,和「这个终点还能不能当先验」的完整核对(只做先验)。

在 :mod:`nexwar_localizer.initprior` 的 :class:`~nexwar_localizer.initprior.MapEnd` 上加绑定:

- **地图内容摘要**(``map_digest``,调用方按地图清单算 —— 跟 D63 同一种):图换过内容(同名同版本
  但文件变了)就不认;
- **建图会话**(``mapping_session``):哪一次建图写的;
- **末帧身份**(``last_scan_ns`` 最后一帧点云的帧头、``last_scan_sig`` 末帧粗指纹):
  后面拿当前扫描直接比;
- 读回带 **sha256 校验**:坏了、截断、格式不认识 → 不提供(不猜)。

先验核对(:func:`mapend_prior_checked`)在 ``initprior.mapend_prior`` 的三条(没断电、里程没重置、
没挪、扫描一致)之外,再要:

- 地图内容摘要一致;
- **建图结束到现在里程一直连续**(``odom_continuous``:调用方按运控里程流有没有断档给;
  拿不到 = 不知道);
- **没有被抬起 / 搬动的迹象**(``lifted_since``:受力检测 W26 自建图结束起报过抬起、异常受力 → 真;
  拿不到 = 不知道)—— 腿式里程**看不到**被人抱走,只看里程会把「抱走又放回附近」当成没挪;
- 终点那一处**不是多层**(同一 XY 有别的地面高度 → 先验给不出楼层,降为人点的同等处理);坡面 / 路沿
  只标出来(高度候选多个),不拒。

任何一条不满足、拿不到 → 降为「人点的」同等处理(``HUMAN_PRIOR_M``)或 ``none``。**永远只是先验**:
:class:`MapEndPrior` 的 ``verify_required`` 恒为真,提交照样要绝对位置证据(§5)。

参数(时间窗、指纹门)沿用 ``initprior`` 的暂定值,**未标定**(等 H2 / H5 / 多层真实数据)。
**没有接生产运行路径**:接之前要多层真实证据和所有者批准。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexwar_contract.errors import ContractError
from nexwar_contract.locbridge import HUMAN_PRIOR_M
from nexwar_localizer import initprior as ip

VERSION = 2
FILE_NAME = "map_end.json"


@dataclass(frozen=True)
class MapEndRecord:
    end: ip.MapEnd
    map_digest: str
    mapping_session: str
    last_scan_ns: int
    last_scan_sig: tuple[float, ...]     # 末帧粗指纹(比如按方位的距离分位数),只做直接比对

    def __post_init__(self) -> None:
        for k in ("map_digest", "mapping_session"):
            v = getattr(self, k)
            if not isinstance(v, str) or not v:
                raise ContractError(f"建图终点:{k} 要非空字符串")
        if not isinstance(self.last_scan_ns, int) or isinstance(self.last_scan_ns, bool) \
                or self.last_scan_ns <= 0:
            raise ContractError("建图终点:last_scan_ns 要正整数")
        if not self.last_scan_sig or not all(ip._finite(v) for v in self.last_scan_sig):
            raise ContractError("建图终点:末帧指纹要非空有限数")

    def body(self) -> dict[str, Any]:
        return {"version": VERSION, "end": self.end.to_json(), "map_digest": self.map_digest,
                "mapping_session": self.mapping_session, "last_scan_ns": self.last_scan_ns,
                "last_scan_sig": list(self.last_scan_sig)}

    @classmethod
    def from_body(cls, d: Any) -> MapEndRecord:
        if not isinstance(d, dict) or d.get("version") != VERSION:
            raise ContractError("建图终点:不认识的版本")
        try:
            return cls(end=ip.MapEnd.from_json(d["end"]), map_digest=d["map_digest"],
                       mapping_session=d["mapping_session"], last_scan_ns=d["last_scan_ns"],
                       last_scan_sig=tuple(d["last_scan_sig"]))
        except (KeyError, TypeError) as e:
            raise ContractError(f"建图终点:格式不对({e})") from None


def _canon(body: dict[str, Any]) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def write_mapend(directory: Path, rec: MapEndRecord) -> Path:
    """原子写(临时文件 + fsync + 改名 + 目录 fsync),带 sha256。写不进 → 抛 OSError(建图服务
    记下「没有终点先验」,不影响地图本身)。"""
    directory = Path(directory)
    body = rec.body()
    doc = {"body": body, "sha256": hashlib.sha256(_canon(body)).hexdigest()}
    tmp = directory / (FILE_NAME + ".tmp")
    data = json.dumps(doc, ensure_ascii=False, indent=1).encode()
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, directory / FILE_NAME)
    try:
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass
    return directory / FILE_NAME


def read_mapend(directory: Path) -> tuple[MapEndRecord | None, str]:
    """读回。``(记录, "")`` 或 ``(None, 原因)``:没有、读不了、校验不对、格式不认识。"""
    p = Path(directory) / FILE_NAME
    try:
        doc = json.loads(p.read_bytes())
    except FileNotFoundError:
        return None, "没有建图终点记录"
    except (OSError, ValueError) as e:
        return None, f"建图终点记录读不了({type(e).__name__})"
    if not isinstance(doc, dict) or not isinstance(doc.get("body"), dict):
        return None, "建图终点记录格式不对"
    if hashlib.sha256(_canon(doc["body"])).hexdigest() != doc.get("sha256"):
        return None, "建图终点记录校验不对(坏了或被改过)"
    try:
        return MapEndRecord.from_body(doc["body"]), ""
    except ContractError as e:
        return None, str(e)


def sig_score(a: Sequence[float], b: Sequence[float] | None) -> float | None:
    """末帧粗指纹的直接比对分(0–1):每一维相对差的平均,换成相似度。维数不同 / 拿不到 → None。"""
    if b is None or len(a) != len(b) or not a:
        return None
    if not all(ip._finite(v) for v in b):
        return None
    d = sum(abs(x - y) / max(1.0, abs(x), abs(y)) for x, y in zip(a, b, strict=True)) / len(a)
    return max(0.0, 1.0 - d)


@dataclass(frozen=True)
class MapEndPrior:
    """先验结果。``verify_required`` 恒为真:不管哪种先验,提交都要绝对位置证据。"""
    choice: ip.PriorChoice
    heights: tuple[float, ...]           # 终点那一处的地面高度候选(空 = 没有地面层或给不了)
    terrain: str                         # "" / 坡面路沿 / 多层 / 没有地面层 …
    verify_required: bool = True


def mapend_prior_checked(rec: MapEndRecord | None, *, map_ref: tuple[str, str],
                         map_digest: str | None, boot_id: str | None,
                         odom_session: str | None, odom_now: Sequence[float] | None,
                         odom_continuous: bool | None, lifted_since: bool | None,
                         scan_sig_now: Sequence[float] | None, now: float,
                         ground: ip.GroundLayer | None = None) -> MapEndPrior:
    def out(c: ip.PriorChoice, g: ip.GroundAt | None = None) -> MapEndPrior:
        return MapEndPrior(c, g.heights if g else (), g.why if g else "")

    if rec is None:
        return out(ip.PriorChoice("none", 0.0, 0.0, 0.0, 0.0, "没有建图终点记录"))
    e = rec.end
    if (e.map_id, e.map_version) != tuple(map_ref):
        return out(ip.PriorChoice("none", 0.0, 0.0, 0.0, 0.0,
                                  f"建图终点是 {e.map_id}@{e.map_version} 的,现在用的不是这张图"))
    if not map_digest or map_digest != rec.map_digest:
        return out(ip.PriorChoice("none", 0.0, 0.0, 0.0, 0.0,
                                  "地图内容跟写终点时不一样(同名同版本但文件变了)"))
    g = ip.ground_at(ground, e.x, e.y)

    def human(why: str) -> MapEndPrior:
        return out(ip.PriorChoice("human", e.x, e.y, e.yaw, HUMAN_PRIOR_M, why), g)

    base = ip.mapend_prior(e, map_ref=map_ref, boot_id=boot_id, odom_session=odom_session,
                           odom_now=odom_now, scan_score=sig_score(rec.last_scan_sig,
                                                                   scan_sig_now), now=now)
    if base.kind != "mapend":
        return out(base, g)
    if odom_continuous is not True:
        return human("建图结束以后运控里程有没有断过拿不到或断过(期间可能被挪)")
    if lifted_since is not False:
        return human("建图结束以后有抬起 / 异常受力,或拿不到受力记录(腿式里程看不到被人搬动)")
    if "多层" in g.why:
        return human("终点那一处有多层地面:先验给不出在哪一层")
    if not ground_ok(g) and ground is not None:
        return human(f"终点那一处的地面高度给不了({g.why})")
    return out(base, g)


def ground_ok(g: ip.GroundAt) -> bool:
    return bool(g.heights) and all(math.isfinite(h) for h in g.heights)
