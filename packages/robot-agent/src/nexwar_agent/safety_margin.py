"""安全余量框架(定位架构 V0.2.1 §6.1;实施 Phase 5,评审 P3-I1)。

运动许可不能只看「误差界已标定」,还要看这份误差放到机器人身上够不够安全:

- **横向**:扫掠半宽(机体 + 步态摆动) + 位置误差 + 朝向误差 × 力臂 + 地图误差 + 感知误差,
  要不大于通道半宽;
- **纵向**:停车距离 = 速度 × 停车时延 + 速度² / (2 × 制动减速度),要不大于前方空出来的距离;
- 速度、转向角速度都有**有限**上限。

**任一参数没标定(或不是有限正数)→ 拒签**,原因里列出缺哪几个。生产这一份 :data:`PRODUCTION_MARGIN`
所有参数都是「未标定」—— Phase 6 拿真机实测(I01 停车时延与距离、制动、步态摆动)和现场数据(地图、
感知误差)标定之前,生产许可签不出来。这是预期行为,不是配置开关;测试换参数用 ``tests/conftest.py``
注入的测试替身。

通道宽度、前方空出来的距离要导航按当前路线给(:meth:`MarginModel.caps` 的 ``clearance_m``、
``free_ahead_m``);**现在还没接**(没给就只按参数上限),登记在关闭记录。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: 余量模型的全部参数(单位见名字)。
PARAMS = ("swept_half_width_m", "heading_lever_m", "map_error_m", "perception_error_m",
          "stop_latency_s", "brake_decel_mps2", "max_speed_mps", "max_yaw_rate_rps")
#: 可以是 0 的(其余要严格大于 0)。
_ZERO_OK = ("map_error_m", "perception_error_m")


@dataclass(frozen=True)
class Param:
    """一个参数:``calibrated`` 才算数;``note`` 记来源(哪次实测、哪份数据)。"""

    value: float | None = None
    calibrated: bool = False
    note: str = ""


@dataclass(frozen=True)
class Caps:
    """许可的上限。``why`` 非空 = 签不出(原因给人看)。"""

    speed_mps: float = 0.0
    yaw_rate_rps: float = 0.0
    why: str = ""


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


@dataclass(frozen=True)
class MarginModel:
    params: Mapping[str, Param]

    def missing(self) -> list[str]:
        """没标定、没给、不是有限数、该正不正的参数。"""
        out = []
        for k in PARAMS:
            p = self.params.get(k)
            if p is None or not p.calibrated or not _finite(p.value):
                out.append(k)
                continue
            assert p.value is not None
            if p.value < 0 or (p.value == 0 and k not in _ZERO_OK):
                out.append(k)
        return out

    def _v(self, k: str) -> float:
        p = self.params[k]
        assert p.value is not None
        return float(p.value)

    def lateral_m(self, position_m: float, yaw_rad: float) -> float:
        """横向要留的余量(米)。"""
        yaw = min(abs(yaw_rad), math.pi / 2)
        return (self._v("swept_half_width_m") + position_m
                + math.sin(yaw) * self._v("heading_lever_m")
                + self._v("map_error_m") + self._v("perception_error_m"))

    def stop_distance_m(self, v: float) -> float:
        return v * self._v("stop_latency_s") + v * v / (2.0 * self._v("brake_decel_mps2"))

    def caps(self, bound: Any, *, clearance_m: float | None = None,
             free_ahead_m: float | None = None) -> Caps:
        """按误差界 ``bound``(``position_m``、``yaw_rad``)算许可上限。"""
        miss = self.missing()
        if miss:
            return Caps(why=f"安全余量参数没标定:{'、'.join(miss)}(标定之前不签生产运动许可)")
        pos, yaw = getattr(bound, "position_m", math.inf), getattr(bound, "yaw_rad", math.inf)
        if not (_finite(pos) and _finite(yaw)) or pos < 0 or yaw < 0:
            return Caps(why=f"误差界不是有限非负数(位置 {pos},朝向 {yaw})")
        v, w = self._v("max_speed_mps"), self._v("max_yaw_rate_rps")
        if clearance_m is not None:
            if not _finite(clearance_m) or clearance_m <= 0:
                return Caps(why=f"通道宽度不是有限正数:{clearance_m}")
            need = self.lateral_m(pos, yaw)
            if need > clearance_m / 2:
                return Caps(why=f"横向余量不够:要 {need:.2f} m,通道半宽 {clearance_m / 2:.2f} m")
        if free_ahead_m is not None:
            if not _finite(free_ahead_m) or free_ahead_m <= 0:
                return Caps(why=f"前方空出来的距离不是有限正数:{free_ahead_m}")
            a, t = self._v("brake_decel_mps2"), self._v("stop_latency_s")
            # v·t + v²/2a ≤ d  →  v ≤ a·(−t + √(t² + 2d/a))
            v = min(v, a * (-t + math.sqrt(t * t + 2.0 * free_ahead_m / a)))
        return Caps(speed_mps=v, yaw_rate_rps=w)


#: 生产这一份:全部未标定(Phase 6 标定)。**不要在生产代码里换它**;测试用 conftest 注入替身。
PRODUCTION_MARGIN = MarginModel({k: Param() for k in PARAMS})
