"""标定数据读取与适用域验证(Phase 6;评审「实现标定数据读取及适用域验证」)。

**这一模块不接进运行时。** 生产的误差界来源仍是 :data:`motion_permit.PRODUCTION_BOUNDS`
(``Uncalibrated``,永远不给 calibrated),安全余量仍是 :data:`safety_margin.PRODUCTION_MARGIN`
(全部未标定)。接上要等:Phase 6 标定做完、独立验收通过、用户批准 —— 到时候在运行时把
:func:`load` 读出来的 :class:`Calibration` 换进去,不改这里的判据。

标定文件(JSON)要满足的(任何一条不满足 → :class:`CalibrationError`,不部分采用):

- ``version`` = 1;``id``(这份标定的编号)、``robot``(机器人编号)、``created``(墙钟秒)、
  ``expires``(过期时刻;过期就不用)。
- ``datasets``:``calibration``(标定用的数据集编号列表)和 ``acceptance``(独立验收用的),
  **两边不能有交集**(评审:标定和独立验收数据隔离),验收那边不能空。
- ``acceptance``:``passed`` 为真、``by``(谁验收的)、``report``(报告在哪);没有、没通过 → 不用。
- ``margin``::data:`safety_margin.PARAMS` **每一个**都要有 ``value``(有限、非负;不许 0 的要正)
  和 ``source``(哪次实测)。缺一个整份拒(不拿一半标定的参数去签)。
- ``bounds``:误差界表,每条 ``{domain, position_m, yaw_rad, source}``。
- ``domain``(适用域):键 → 允许的取值列表(字符串)或 ``[下限, 上限]``(数)。当前工况
  (:func:`domain_why`)**缺任何一个键 → 域外**;取值不在列表/区间里 → 域外。

适用域里认的键(其它键拒,防写错了悄悄不查):``map``(地图 ``id@version``)、``surface``(地面)、
``payload``(负载)、``gait``(步态)、``speed_mps``(速度上限)、``slope_deg``(坡度)、
``temp_c``(环境温度)、``zone``(区域标签)。
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexwar_agent.motion_permit import ErrorBound, Uncalibrated
from nexwar_agent.safety_margin import _ZERO_OK, PARAMS, MarginModel, Param

#: 适用域里认的键:取值是列表(``"set"``)还是区间(``"range"``)。
DOMAIN_KEYS: dict[str, str] = {"map": "set", "surface": "set", "payload": "set", "gait": "set",
                               "zone": "set", "speed_mps": "range", "slope_deg": "range",
                               "temp_c": "range"}


class CalibrationError(ValueError):
    """标定文件不能用(原因给人看)。"""


@dataclass(frozen=True)
class Domain:
    sets: Mapping[str, frozenset[str]]
    ranges: Mapping[str, tuple[float, float]]

    def why(self, now: Mapping[str, Any]) -> str:
        """当前工况在不在域里;在回空串。当前工况缺键 = 域外(不知道就不算在里面)。"""
        for k, allowed in self.sets.items():
            v = now.get(k)
            if not isinstance(v, str) or not v:
                return f"当前工况没有「{k}」"
            if v not in allowed:
                return f"{k}={v} 不在标定的适用域里"
        for k, (lo, hi) in self.ranges.items():
            v = now.get(k)
            if not _finite(v):
                return f"当前工况没有「{k}」"
            if not lo <= v <= hi:
                return f"{k}={v:g} 超出标定的适用域 [{lo:g}, {hi:g}]"
        return ""


@dataclass(frozen=True)
class BoundRow:
    domain: Domain
    position_m: float
    yaw_rad: float
    source: str


@dataclass(frozen=True)
class Calibration:
    id: str
    robot: str
    created: float
    expires: float
    calibration_sets: frozenset[str]
    acceptance_sets: frozenset[str]
    margin: MarginModel
    bounds: tuple[BoundRow, ...]

    def expired_why(self, now_wall: float) -> str:
        if not _finite(now_wall):
            return "墙钟不可用,判不了标定过没过期"
        if now_wall < self.created:
            return "墙钟早于标定时刻(时间不对)"
        if now_wall >= self.expires:
            return f"标定 {self.id} 已过期"
        return ""

    def bound_for(self, now: Mapping[str, Any], now_wall: float) -> tuple[BoundRow | None, str]:
        """当前工况能用的那条误差界(多条都在域里取**最保守**的);没有回 ``(None, 原因)``。"""
        why = self.expired_why(now_wall)
        if why:
            return None, why
        hits, whys = [], []
        for r in self.bounds:
            w = r.domain.why(now)
            (whys if w else hits).append(w or r)
        if not hits:
            return None, whys[0] if whys else "标定里没有误差界"
        return max(hits, key=lambda r: (r.position_m, r.yaw_rad)), ""


class CalibratedBounds:
    """误差界来源:标定在域里才给 ``calibrated``(``applicable=True``);过期、域外、没有标定 →
    退回 :class:`Uncalibrated` 那样(``provisional``/``unknown``,``applicable=False``)。

    ``conditions()`` 回当前工况(:data:`DOMAIN_KEYS` 那些键);``wall()`` 回墙钟秒。**不接进生产**,
    见模块说明。"""

    def __init__(self, cal: Calibration, conditions: Any, wall: Any) -> None:
        self.cal, self.conditions, self.wall = cal, conditions, wall
        self._fallback = Uncalibrated()
        self.why = ""

    def bound(self, anchor: Any, odom_ok: bool) -> ErrorBound:
        try:
            now = self.conditions()
        except Exception:  # noqa: BLE001 - 工况拿不到(哪儿炸了都一样):退回未标定
            now = None
        if not isinstance(now, Mapping):
            self.why = "拿不到当前工况"
            return self._fallback.bound(anchor, odom_ok)
        row, self.why = self.cal.bound_for(now, self.wall())
        if row is None or not odom_ok:
            if row is not None:
                self.why = "里程不可用"
            return self._fallback.bound(anchor, odom_ok)
        return ErrorBound("calibrated", row.position_m, row.yaw_rad, applicable=True)


# ------------------------------------------------------------ 读

def load(path: Path | str, *, robot: str) -> Calibration:
    """读、全量校验;任何不对 → :class:`CalibrationError`(整份不用,不部分采用)。"""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CalibrationError(f"标定文件读不了:{e}") from None
    return parse(d, robot=robot)


def parse(d: Any, *, robot: str) -> Calibration:
    if not isinstance(d, dict) or d.get("version") != 1:
        raise CalibrationError("标定文件:不认识的格式(version 要是 1)")
    cid = _str(d, "id")
    if _str(d, "robot") != robot:
        raise CalibrationError(f"标定 {cid} 是机器人 {d.get('robot')!r} 的,不是 {robot!r}")
    created, expires = _num(d, "created"), _num(d, "expires")
    if expires <= created:
        raise CalibrationError("标定文件:expires 要晚于 created")
    ds = d.get("datasets")
    if not isinstance(ds, dict):
        raise CalibrationError("标定文件:缺 datasets")
    cs, acc = _ids(ds, "calibration"), _ids(ds, "acceptance")
    if not acc:
        raise CalibrationError("标定文件:没有独立验收数据集")
    both = cs & acc
    if both:
        raise CalibrationError(f"标定和验收用了同一份数据:{'、'.join(sorted(both))}(要隔离)")
    a = d.get("acceptance")
    if not isinstance(a, dict) or a.get("passed") is not True:
        raise CalibrationError("标定文件:独立验收没通过(或没有验收记录)")
    _str(a, "by")
    _str(a, "report")
    return Calibration(id=cid, robot=robot, created=created, expires=expires,
                       calibration_sets=cs, acceptance_sets=acc,
                       margin=_margin(d.get("margin")), bounds=_bounds(d.get("bounds")))


def _margin(m: Any) -> MarginModel:
    if not isinstance(m, dict):
        raise CalibrationError("标定文件:缺 margin")
    extra = set(m) - set(PARAMS)
    if extra:
        raise CalibrationError(f"标定文件:margin 有不认识的参数 {sorted(extra)}")
    miss = [k for k in PARAMS if k not in m]
    if miss:
        raise CalibrationError(f"标定文件:margin 缺 {'、'.join(miss)}(不拿一半标定的参数签许可)")
    out = {}
    for k in PARAMS:
        p = m[k]
        if not isinstance(p, dict):
            raise CalibrationError(f"标定文件:margin.{k} 要是对象")
        v = p.get("value")
        if not _finite(v) or v < 0 or (v == 0 and k not in _ZERO_OK):
            raise CalibrationError(f"标定文件:margin.{k} 的值不对({v!r})")
        out[k] = Param(float(v), True, _str(p, "source"))
    return MarginModel(out)


def _bounds(b: Any) -> tuple[BoundRow, ...]:
    if not isinstance(b, list) or not b:
        raise CalibrationError("标定文件:bounds 要非空列表")
    rows = []
    for i, r in enumerate(b):
        if not isinstance(r, dict):
            raise CalibrationError(f"标定文件:bounds[{i}] 要是对象")
        pos, yaw = r.get("position_m"), r.get("yaw_rad")
        if not (_finite(pos) and pos > 0 and _finite(yaw) and yaw > 0):
            raise CalibrationError(f"标定文件:bounds[{i}] 的误差界要是有限正数")
        rows.append(BoundRow(_domain(r.get("domain"), i), float(pos), float(yaw),
                             _str(r, "source")))
    return tuple(rows)


def _domain(d: Any, i: int) -> Domain:
    if not isinstance(d, dict) or not d:
        raise CalibrationError(f"标定文件:bounds[{i}].domain 要非空对象(没有适用域的误差界不用)")
    if "map" not in d:
        raise CalibrationError(f"标定文件:bounds[{i}].domain 要写明地图")
    sets: dict[str, frozenset[str]] = {}
    ranges: dict[str, tuple[float, float]] = {}
    for k, v in d.items():
        kind = DOMAIN_KEYS.get(k)
        if kind is None:
            raise CalibrationError(f"标定文件:bounds[{i}].domain 有不认识的键 {k!r}")
        if kind == "set":
            if (not isinstance(v, list) or not v
                    or not all(isinstance(x, str) and x for x in v)):
                raise CalibrationError(f"标定文件:bounds[{i}].domain.{k} 要非空字符串列表")
            sets[k] = frozenset(v)
        else:
            if (not isinstance(v, list) or len(v) != 2 or not all(_finite(x) for x in v)
                    or v[0] > v[1]):
                raise CalibrationError(f"标定文件:bounds[{i}].domain.{k} 要 [下限, 上限]")
            ranges[k] = (float(v[0]), float(v[1]))
    return Domain(sets, ranges)


def _ids(ds: Mapping[str, Any], k: str) -> frozenset[str]:
    v = ds.get(k)
    if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
        raise CalibrationError(f"标定文件:datasets.{k} 要字符串列表")
    return frozenset(v)


def _str(d: Mapping[str, Any], k: str) -> str:
    v = d.get(k)
    if not isinstance(v, str) or not v:
        raise CalibrationError(f"标定文件:{k} 要非空字符串")
    return v


def _num(d: Mapping[str, Any], k: str) -> float:
    v = d.get(k)
    if not _finite(v):
        raise CalibrationError(f"标定文件:{k} 要有限数")
    return float(v)


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


__all__: Sequence[str] = ("CalibratedBounds", "Calibration", "CalibrationError", "Domain",
                          "load", "parse")
