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

Phase 6(评审 P5-I1):空间证据 :class:`Space`(近场障碍栅格量出来的两侧空距、前后空距,带时刻)
**必须有**:生产这一份 ``require_space`` 为真,没有、过期(:data:`SPACE_MAX_AGE_S`)、不是有限数 → 拒签;
不能只填了标定参数就放行。

- 前后空距要扣掉纵向的位置误差、地图误差、感知误差、车头 / 车尾余量(步态、上装)之后,才拿来跟停车距离
  比;前进、后退各算各的上限(后面没空不影响往前走)。
- 转向:停车期间还会多转 ``w·时延 + w²/(2·角减速度)``,这个角加上朝向误差乘力臂,横向也要放得下 ——
  反解出转向角速度上限。大角度原地转身的整机扫掠由路线检查管(``route_check`` 的原地转向扫掠检查)。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: 余量模型的全部参数(单位见名字)。
PARAMS = ("swept_half_width_m", "heading_lever_m", "map_error_m", "perception_error_m",
          "stop_latency_s", "brake_decel_mps2", "max_speed_mps", "max_yaw_rate_rps",
          "front_margin_m", "yaw_decel_rps2")
#: 可以是 0 的(其余要严格大于 0)。
_ZERO_OK = ("map_error_m", "perception_error_m", "front_margin_m")
#: 空间证据最多多旧(秒,暂定;近场栅格本身的新鲜线另有)。
SPACE_MAX_AGE_S = 0.5


@dataclass(frozen=True)
class Space:
    """此刻机器人周围的空间(近场证据):机身两侧到最近的「挡」多远(取小的那边)、车头往前、车尾往后
    多远(米,从机身边沿量);``at`` 量的那一刻(单调钟);``source`` 哪来的。"""

    side_m: float
    front_m: float
    back_m: float
    at: float
    #: 量空距用的机身半宽(名义,不含步态摆动)
    body_half_m: float
    source: str = ""

    @property
    def clearance_m(self) -> float:
        """按两侧小的那边算的等效通道全宽(机身宽另加);:class:`MarginModel` 跟半宽比。"""
        return math.inf if not _finite(self.side_m) else self.side_m * 2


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
    #: 后退的速度上限(``None`` = 同 ``speed_mps``)
    reverse_mps: float | None = None


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


@dataclass(frozen=True)
class MarginModel:
    params: Mapping[str, Param]
    #: 生产必须有空间证据(评审 P5-I1)。**只有**测许可之上行为的测试替身(``tests/conftest.py``)
    #: 关掉;生产代码里没有地方构造关掉的(测试守着)。
    require_space: bool = True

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

    def stop_angle_rad(self, w: float) -> float:
        """以角速度 ``w`` 转着叫停,停下来之前还会多转多少。"""
        return w * self._v("stop_latency_s") + w * w / (2.0 * self._v("yaw_decel_rps2"))

    def _speed_for(self, free_m: float) -> float:
        """停车距离不超过 ``free_m`` 的最大速度(``free_m`` ≤ 0 → 0)。"""
        if free_m <= 0:
            return 0.0
        a, t = self._v("brake_decel_mps2"), self._v("stop_latency_s")
        # v·t + v²/2a ≤ d  →  v ≤ a·(−t + √(t² + 2d/a))
        return a * (-t + math.sqrt(t * t + 2.0 * free_m / a))

    def caps(self, bound: Any, *, space: Space | None = None,
             now: float | None = None) -> Caps:
        """按误差界 ``bound``(``position_m``、``yaw_rad``)和空间证据 ``space`` 算许可上限。"""
        miss = self.missing()
        if miss:
            return Caps(why=f"安全余量参数没标定:{'、'.join(miss)}(标定之前不签生产运动许可)")
        pos, yaw = getattr(bound, "position_m", math.inf), getattr(bound, "yaw_rad", math.inf)
        if not (_finite(pos) and _finite(yaw)) or pos < 0 or yaw < 0:
            return Caps(why=f"误差界不是有限非负数(位置 {pos},朝向 {yaw})")
        v, w = self._v("max_speed_mps"), self._v("max_yaw_rate_rps")
        if space is None:
            if self.require_space:
                return Caps(why="没有空间证据(两侧、前后空距;近场栅格没有或不新鲜):"
                                "不签生产运动许可")
            return Caps(speed_mps=v, yaw_rate_rps=w)
        vals = (space.side_m, space.front_m, space.back_m, space.at)
        if not all(_finite(x) for x in vals) or min(vals[:3]) < 0:
            return Caps(why=f"空间证据不是有限非负数:{vals[:3]}")
        if now is None or not _finite(now) or now - space.at > SPACE_MAX_AGE_S or now < space.at:
            return Caps(why=f"空间证据过期(量于 {space.at},现在 {now})")
        if not _finite(space.body_half_m) or space.body_half_m <= 0:
            return Caps(why=f"空间证据的机身半宽不对:{space.body_half_m}")
        room = space.body_half_m + space.side_m        # 从机身中线到一侧最近的「挡」
        base = self.lateral_m(pos, 0.0)
        if base + math.sin(min(yaw, math.pi / 2)) * self._v("heading_lever_m") > room:
            need = self.lateral_m(pos, yaw)
            return Caps(why=f"横向余量不够:要 {need:.2f} m,一侧可用 {room:.2f} m")
        # 转向:朝向误差 + 停车期间多转的角,乘力臂,横向放得下
        lever = self._v("heading_lever_m")
        slack = room - base

        def fits(wz: float) -> bool:
            ang = min(yaw + self.stop_angle_rad(wz), math.pi / 2)
            return math.sin(ang) * lever <= slack
        if not fits(w):
            lo, hi = 0.0, w
            for _ in range(40):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if fits(mid) else (lo, mid)
            w = lo
        long_err = pos + self._v("map_error_m") + self._v("perception_error_m") \
            + self._v("front_margin_m")
        fwd = min(v, self._speed_for(space.front_m - long_err))
        back = min(v, self._speed_for(space.back_m - long_err))
        if fwd <= 0 and back <= 0 and w <= 1e-3:
            return Caps(why=f"前后、转向都没有余量(前 {space.front_m:.2f} m、"
                            f"后 {space.back_m:.2f} m)")
        return Caps(speed_mps=fwd, yaw_rate_rps=w, reverse_mps=back)


#: 生产这一份:全部未标定(Phase 6 标定)。**不要在生产代码里换它**;测试用 conftest 注入替身。
PRODUCTION_MARGIN = MarginModel({k: Param() for k in PARAMS})
