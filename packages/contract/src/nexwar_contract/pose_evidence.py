"""通用位姿证据接口(三维定位 P0 第 4 轮 G):RTK / LIO / VIO / WIO / 三维点云 / 语义 …… 各种来源
报给定位的「这一刻我认为机器人在哪、有多可信」都用同一个形状。**本轮只定接口和校验,不做融合**;
谁都不能凭它直接改生产定位或运动许可。

一条证据 = 来源种类 + 来源身份 + 机型 + 时间(说明是源端时间还是读的时刻)+ 坐标系 + 位姿(可缺)
+ 协方差(可缺)+ 绑定的地图 / 会话身份 + 分项状态。分项状态只用 ``VALID`` / ``UNKNOWN`` /
``INVALID`` / ``STALE`` / ``NOT_APPLICABLE``:判不了就是 ``UNKNOWN``,不往好里猜。

:func:`usable` 只回答「这条证据**能不能**被拿去用」(各项都对得上),不回答「该不该用」——
那是将来融合 / 仲裁的事,要另行评审。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.map_identity import ROBOT_MODELS

SCHEMA = "nexwar.pose_evidence/1"
#: 来源种类(可扩展:加新种类只在这里登记,判读规则不变)
KINDS = ("rtk", "lio", "vio", "wio", "pointcloud3d", "scan2d", "semantic", "visual_landmark")
STATUSES = ("VALID", "UNKNOWN", "INVALID", "STALE", "NOT_APPLICABLE")
STAMP_KINDS = ("source", "read")
#: 每条证据都要说清楚的分项
ITEMS = ("identity", "freshness", "integrity", "calibration")


@dataclass(frozen=True)
class PoseEvidence:
    kind: str
    source_id: str                       # 哪个设备 / 进程(如 ``superlio@orin``、``um982#1``)
    robot_model: str                     # ``d1max`` / ``d1ultra``
    stamp_ns: int
    stamp_kind: str                      # ``source`` = 源端时间;``read`` = 读的时刻(判不了新鲜)
    frame_id: str                        # ``map`` / ``odom`` / ``wgs84`` / ……
    pose: tuple[float, float, float] | None = None          # x, y, yaw(rad);``wgs84`` 时另约
    covariance: tuple[float, ...] | None = None             # 3×3 行主序;没有 = 判不了
    map_digest: str | None = None        # 地图坐标系的证据要绑 D81 摘要
    session: int | None = None
    backend_epoch: str | None = None
    items: dict[str, str] = field(default_factory=dict, hash=False, compare=False)
    note: str = ""

    def to_wire(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "kind": self.kind, "source_id": self.source_id,
                "robot_model": self.robot_model, "stamp_ns": int(self.stamp_ns),
                "stamp_kind": self.stamp_kind, "frame_id": self.frame_id,
                "pose": list(self.pose) if self.pose is not None else None,
                "covariance": list(self.covariance) if self.covariance is not None else None,
                "map_digest": self.map_digest, "session": self.session,
                "backend_epoch": self.backend_epoch, "items": dict(self.items),
                "note": self.note}


def parse(d: dict[str, Any]) -> PoseEvidence:
    """严格解析:种类、机型、时间口径、分项状态都要在登记表里;位姿 / 协方差要是有限数。"""
    if d.get("schema") != SCHEMA:
        raise ValueError(f"不是 {SCHEMA}")
    if d.get("kind") not in KINDS:
        raise ValueError(f"不认识的证据种类 {d.get('kind')!r}")
    if d.get("robot_model") not in ROBOT_MODELS:
        raise ValueError(f"不认识的机型 {d.get('robot_model')!r}")
    if d.get("stamp_kind") not in STAMP_KINDS:
        raise ValueError("stamp_kind 要说明是源端时间还是读的时刻")
    items = d.get("items") or {}
    if not isinstance(items, dict) or any(v not in STATUSES for v in items.values()):
        raise ValueError("分项状态只能是 " + " / ".join(STATUSES))
    pose = d.get("pose")
    if pose is not None and (len(pose) != 3 or not all(math.isfinite(float(v)) for v in pose)):
        raise ValueError("位姿要是三个有限数")
    cov = d.get("covariance")
    if cov is not None and (len(cov) != 9 or not all(math.isfinite(float(v)) for v in cov)):
        raise ValueError("协方差要是 3×3 的有限数")
    return PoseEvidence(
        kind=d["kind"], source_id=str(d.get("source_id") or ""), robot_model=d["robot_model"],
        stamp_ns=int(d["stamp_ns"]), stamp_kind=d["stamp_kind"], frame_id=str(d["frame_id"]),
        pose=tuple(float(v) for v in pose) if pose is not None else None,  # type: ignore[arg-type]
        covariance=tuple(float(v) for v in cov) if cov is not None else None,
        map_digest=d.get("map_digest"), session=d.get("session"),
        backend_epoch=d.get("backend_epoch"), items=dict(items), note=str(d.get("note") or ""))


def usable(ev: PoseEvidence, *, robot_model: str, map_digest: str | None,
           session: int | None) -> tuple[bool, list[str]]:
    """这条证据能不能被拿去用(机型、地图、会话对得上,各分项都 VALID,时间是源端的,有位姿)。
    回 (能不能, 卡点列表)。只读;判不了 → 卡住。"""
    why: list[str] = []
    if ev.robot_model != robot_model:
        why.append(f"机型不对({ev.robot_model} ≠ {robot_model})")
    if ev.stamp_kind != "source":
        why.append("时间是读的时刻:判不了新鲜")
    if ev.pose is None:
        why.append("没有位姿")
    if ev.frame_id == "map":
        if not ev.map_digest or ev.map_digest != map_digest:
            why.append("地图身份对不上")
        if session is None or ev.session != session:
            why.append("定位会话对不上")
    for k in ITEMS:
        st = ev.items.get(k, "UNKNOWN")
        if st not in ("VALID", "NOT_APPLICABLE"):
            why.append(f"{k}_{st.lower()}")
    return not why, why
