"""初始化先验:建图终点、局部地面高度、姿态初值(V0.2.1 §7.1、§7.2 第 3 条、§9.2、§9.3;Phase 6 P1)。

**只做接口、换算和失败分支**。参数(``D_MOVED``、``R_MAPEND``、坡面阈值……)全是**暂定、未标定**的,
等 H2(地面高程录包)、H5(建图终点「没挪过」判据)实测再定。运行路径还没有接这里(地图包还没导出
地面层、建图服务还没写终点记录),接上之前不改现场行为。

建图终点(§9.2)
    - **只是先验,永远不是证据**:哪怕三条「没挪过」都满足,也只给一个小一点的先验范围,提交照样要
      §5 的绝对位置证据。:func:`mapend_prior` 回的 :class:`PriorChoice` 没有「可信」这个选项。
    - 三条要同时满足:建图结束到现在没断电、运控里程没重置(启动号、运控会话号一致);腿式里程位移
      < ``D_MOVED``;当前扫描与建图最后一帧**直接比对**一致(不经过地图匹配)。
    - 任何一条不满足、拿不到、不是有限数 → 降为「人点的」同等处理(``HUMAN_PRIOR_M``)。
    - 终点记录要跟地图版本绑定(同一 ``map_id``/``map_version``);对不上就不提供。

地面高度与姿态(§9.3)
    - :class:`GroundLayer`:按格子的地面高度(建图时 ``grid._Ground`` 导出;纯 Python,狗上没有
      numpy 也能查)。
    - :func:`ground_at` 的失败分支:出图 → 没有高度;空洞 → 退回邻格、垂直搜索加大;坡面/路沿
      (格子跟邻格高差 > ``GROUND_SLOPE_MAX_M``)→ 多个候选高度逐个试;多层(``alt``)→ 每层一个候选。
    - :func:`init_height` 把地面高度换成雷达高度(+ 建图时量的雷达离地高 ``clearance``,按当前横滚、
      俯仰修正雷达在机身上的高度);:func:`attitude` 取 IMU 的横滚、俯仰,拿不到、不是有限数、
      倾得离谱 → 回失败原因,调用方按「站正了」退回并加大搜索。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from nexwar_contract.errors import ContractError
from nexwar_contract.locbridge import HUMAN_PRIOR_M

# ------------------------------------------------------------ 暂定参数(未标定)

#: 建图终点「没挪过」:腿式里程位移上限(米,暂定,等 H5)。
D_MOVED_M = 0.3
#: 建图终点「没挪过」:里程转角上限(弧度,暂定,等 H5)。
D_TURNED_RAD = math.radians(10.0)
#: 建图终点先验范围(米,§7.1 ``R_MAPEND``;暂定,等 H5)。
R_MAPEND_M = 1.0
#: 当前扫描与建图最后一帧直接比对:一致的最低分(0–1,暂定,等 H5)。
MAPEND_SCAN_MIN = 0.7
#: 建图终点记录最多放多久还当先验用(秒,暂定)。
MAPEND_MAX_AGE_S = 7 * 24 * 3600.0
#: 格子跟邻格高差超过它 → 「格内多高度」(坡面、路沿),逐个候选试(米,暂定,等 H2)。
GROUND_SLOPE_MAX_M = 0.15
#: 空洞退回邻格时垂直搜索范围(米,暂定,等 H2)。
GROUND_HOLE_SIGMA_M = 0.5
#: 正常格子的垂直搜索范围(米,暂定,等 H2)。
GROUND_SIGMA_M = 0.1
#: IMU 横滚、俯仰超过它就不按它初始化(机器人倒了、IMU 坏了;弧度,暂定)。
MAX_TILT_RAD = math.radians(25.0)
#: IMU 读数最多多旧(秒)。
IMU_MAX_AGE_S = 0.5


# ------------------------------------------------------------ 建图终点

@dataclass(frozen=True)
class MapEnd:
    """建图服务在**最终优化后的地图**上算的终点(地图平面系,机身中心)。"""
    map_id: str
    map_version: str
    x: float
    y: float
    yaw: float
    stamp: float                      # 建图结束的墙钟时刻(秒)
    boot_id: str                      # 那时运控的启动号
    odom_session: str                 # 那时运控的里程会话号
    odom: tuple[float, float, float]  # 那时运控里程的 (x, y, yaw)

    def __post_init__(self) -> None:
        for k in ("map_id", "map_version", "boot_id", "odom_session"):
            if not isinstance(getattr(self, k), str) or not getattr(self, k):
                raise ContractError(f"建图终点:{k} 要非空字符串")
        for k in ("x", "y", "yaw", "stamp"):
            _fin(getattr(self, k), k)
        if not isinstance(self.odom, (tuple, list)) or len(self.odom) != 3:
            raise ContractError("建图终点:odom 要 (x, y, yaw)")
        for v in self.odom:
            _fin(v, "odom")

    def to_json(self) -> dict[str, Any]:
        return {"version": 1, "map_id": self.map_id, "map_version": self.map_version,
                "x": self.x, "y": self.y, "yaw": self.yaw, "stamp": self.stamp,
                "boot_id": self.boot_id, "odom_session": self.odom_session,
                "odom": list(self.odom)}

    @classmethod
    def from_json(cls, d: Any) -> MapEnd:
        if not isinstance(d, dict) or d.get("version") != 1:
            raise ContractError("建图终点:不认识的格式")
        try:
            return cls(map_id=d["map_id"], map_version=d["map_version"], x=d["x"], y=d["y"],
                       yaw=d["yaw"], stamp=d["stamp"], boot_id=d["boot_id"],
                       odom_session=d["odom_session"], odom=tuple(d["odom"]))
        except KeyError as e:
            raise ContractError(f"建图终点:缺 {e.args[0]}") from None


def mapend_from_traj(traj: Sequence[Sequence[float]], *, map_id: str, map_version: str,
                     stamp: float, boot_id: str, odom_session: str,
                     odom: Sequence[float]) -> MapEnd:
    """建图轨迹(**已经换到最终地图的平面系**的 ``(x, y, yaw)``,按时间排)的最后一个 → 终点记录。
    轨迹空、最后一个不是有限数 → :class:`ContractError`(不提供这个先验,不猜)。离线优化改了坐标系
    要调用方先按变换换好;换不了就别调。"""
    if not traj:
        raise ContractError("建图终点:轨迹是空的")
    last = traj[-1]
    if len(last) < 3:
        raise ContractError("建图终点:轨迹点要 (x, y, yaw)")
    return MapEnd(map_id=map_id, map_version=map_version, x=float(last[0]), y=float(last[1]),
                  yaw=float(last[2]), stamp=float(stamp), boot_id=boot_id,
                  odom_session=odom_session, odom=(float(odom[0]), float(odom[1]),
                                                   float(odom[2])))


@dataclass(frozen=True)
class PriorChoice:
    """先验选择的结果:**只有先验种类和范围**,没有「可信」—— 提交照样要 §5 的绝对位置证据。"""
    kind: str                         # "mapend" | "human"(降为人点的同等处理)| "none"
    x: float
    y: float
    yaw: float
    radius_m: float
    why: str                          # 为什么是这个(降级的原因)


def mapend_prior(end: MapEnd | None, *, map_ref: tuple[str, str], boot_id: str | None,
                 odom_session: str | None, odom_now: Sequence[float] | None,
                 scan_score: float | None, now: float) -> PriorChoice:
    """§9.2:建图终点能不能当(小范围的)先验。任何一条拿不到或不满足 → 降为「人点的」同等处理
    (范围 ``HUMAN_PRIOR_M``);连终点都没有、图对不上 → ``none``。"""
    if end is None:
        return PriorChoice("none", 0.0, 0.0, 0.0, 0.0, "没有建图终点记录")
    if (end.map_id, end.map_version) != tuple(map_ref):
        return PriorChoice("none", 0.0, 0.0, 0.0, 0.0,
                           f"建图终点是 {end.map_id}@{end.map_version} 的,现在用的不是这张图")

    def human(why: str) -> PriorChoice:
        return PriorChoice("human", end.x, end.y, end.yaw, HUMAN_PRIOR_M, why)

    if not _finite(now) or now - end.stamp > MAPEND_MAX_AGE_S or now < end.stamp:
        return human("建图终点太旧或时间对不上")
    if not boot_id or boot_id != end.boot_id:
        return human("建图结束以后运控重启过(或拿不到启动号)")
    if not odom_session or odom_session != end.odom_session:
        return human("建图结束以后运控里程重置过(或拿不到里程会话号)")
    if odom_now is None or len(odom_now) != 3 or not all(_finite(v) for v in odom_now):
        return human("拿不到当前运控里程")
    d = math.hypot(odom_now[0] - end.odom[0], odom_now[1] - end.odom[1])
    t = abs(math.remainder(odom_now[2] - end.odom[2], 2 * math.pi))
    if d >= D_MOVED_M or t >= D_TURNED_RAD:
        return human(f"建图结束以后里程走了 {d:.2f} m、转了 {math.degrees(t):.0f}°")
    if scan_score is None or not _finite(scan_score):
        return human("当前扫描没跟建图最后一帧比上(没有分数)")
    if scan_score < MAPEND_SCAN_MIN:
        return human(f"当前扫描跟建图最后一帧不一致(分 {scan_score:.2f})")
    return PriorChoice("mapend", end.x, end.y, end.yaw, R_MAPEND_M,
                       "建图终点:没断电、里程没重置、没挪、扫描一致(只是先验,提交照样要绝对证据)")


# ------------------------------------------------------------ 地面高度层

@dataclass(frozen=True)
class GroundLayer:
    """按格子的地面高度(地图平面系)。``z[行][列]`` 为 None = 空洞(没扫到地面)。``alt``:同一格
    别的地面高度(多层、楼层歧义;``(列, 行) -> [高度…]``)。"""
    lo: tuple[float, float]
    cell: float
    z: tuple[tuple[float | None, ...], ...]
    alt: dict[tuple[int, int], tuple[float, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _fin(self.lo[0], "lo")
        _fin(self.lo[1], "lo")
        if not _finite(self.cell) or self.cell <= 0:
            raise ContractError("地面层:格子大小要正数")
        w = len(self.z[0]) if self.z else 0
        for row in self.z:
            if len(row) != w:
                raise ContractError("地面层:每行一样长")
            for v in row:
                if v is not None:
                    _fin(v, "z")

    @classmethod
    def from_ground(cls, ground: Any) -> GroundLayer:
        """建图时 ``grid._Ground``(numpy)→ 纯 Python 的层。"""
        from nexwar_localizer.grid import GROUND_CELL_M
        z = tuple(tuple(float(v) if k else None for v, k in zip(r, kr, strict=True))
                  for r, kr in zip(ground.z.tolist(), ground.known.tolist(), strict=True))
        return cls(lo=(float(ground.lo[0]), float(ground.lo[1])),
                   cell=float(GROUND_CELL_M), z=z)

    def to_json(self) -> dict[str, Any]:
        return {"version": 1, "lo": list(self.lo), "cell": self.cell,
                "z": [list(r) for r in self.z],
                "alt": [[c, r, list(v)] for (c, r), v in sorted(self.alt.items())]}

    @classmethod
    def from_json(cls, d: Any) -> GroundLayer:
        if not isinstance(d, dict) or d.get("version") != 1:
            raise ContractError("地面层:不认识的格式")
        try:
            return cls(lo=(d["lo"][0], d["lo"][1]), cell=d["cell"],
                       z=tuple(tuple(r) for r in d["z"]),
                       alt={(int(c), int(r)): tuple(v) for c, r, v in d.get("alt", [])})
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise ContractError(f"地面层:格式不对({e})") from None

    def _at(self, c: int, r: int) -> float | None:
        if 0 <= r < len(self.z) and 0 <= c < len(self.z[r]):
            return self.z[r][c]
        return None


@dataclass(frozen=True)
class GroundAt:
    """某个 (x, y) 的地面高度候选(逐个试)和每个的垂直搜索范围;``heights`` 空 = 给不了高度。"""
    heights: tuple[float, ...]
    sigma_m: float
    why: str                          # "" = 正常的一格;否则是哪种情况(空洞、多高度、多层、出图)


def ground_at(layer: GroundLayer | None, x: float, y: float) -> GroundAt:
    """§9.3 的几种情况。没有层、出图、四周都是空洞 → 没有高度(调用方退回建图平均高度、加大搜索)。"""
    if layer is None:
        return GroundAt((), 0.0, "地图没有地面高度层")
    if not (_finite(x) and _finite(y)):
        return GroundAt((), 0.0, "位置不是有限数")
    c = math.floor((x - layer.lo[0]) / layer.cell)
    r = math.floor((y - layer.lo[1]) / layer.cell)
    if not (0 <= r < len(layer.z) and 0 <= c < len(layer.z[0])):
        return GroundAt((), 0.0, "出了地面层的范围")
    here = layer._at(c, r)
    nb = [v for dc in (-1, 0, 1) for dr in (-1, 0, 1) if dc or dr
          for v in (layer._at(c + dc, r + dr),) if v is not None]
    if here is None:
        if not nb:
            return GroundAt((), 0.0, "空洞,邻格也没有地面")
        return GroundAt(_uniq(nb), GROUND_HOLE_SIGMA_M, "空洞:退回邻格,加大垂直搜索")
    cands = [here]
    why = ""
    extra = layer.alt.get((c, r), ())
    if extra:
        cands += list(extra)
        why = "同一处多层地面:每层一个候选(楼层歧义按 §7.4)"
    steep = [v for v in nb if abs(v - here) > GROUND_SLOPE_MAX_M]
    if steep:
        cands += steep
        why = why or "坡面/路沿:格内多高度,逐个候选试"
    return GroundAt(_uniq(cands), GROUND_SIGMA_M, why)


# ------------------------------------------------------------ 姿态与初值高度

@dataclass(frozen=True)
class Attitude:
    roll: float
    pitch: float
    why: str                          # "" = 取的是 IMU;否则是退回「站正了」的原因


def attitude(imu_rp: Sequence[float] | None, imu_age_s: float | None) -> Attitude:
    """§7.2 第 3 条:横滚、俯仰取 IMU。拿不到、太旧、不是有限数、倾得离谱 → 回 (0, 0) 和原因,
    调用方按「站正了」退回并加大搜索。"""
    if imu_rp is None or len(imu_rp) != 2:
        return Attitude(0.0, 0.0, "没有 IMU 姿态")
    if imu_age_s is None or not _finite(imu_age_s) or not 0 <= imu_age_s <= IMU_MAX_AGE_S:
        return Attitude(0.0, 0.0, "IMU 姿态太旧")
    r, p = imu_rp
    if not (_finite(r) and _finite(p)):
        return Attitude(0.0, 0.0, "IMU 姿态不是有限数")
    if abs(r) > MAX_TILT_RAD or abs(p) > MAX_TILT_RAD:
        return Attitude(0.0, 0.0, f"IMU 说倾了 {math.degrees(max(abs(r), abs(p))):.0f}°:不按它")
    return Attitude(float(r), float(p), "")


@dataclass(frozen=True)
class InitHeight:
    """初值高度候选(雷达在地图平面系里的高度)。``fallback`` 为真 = 用的是建图平均高度(没有地面)。"""
    heights: tuple[float, ...]
    sigma_m: float
    fallback: bool
    why: str


def init_height(ground: GroundAt, *, clearance: float, sensor_in_base: Sequence[float],
                sensor_z_in_base: float, att: Attitude, mean_height: float) -> InitHeight:
    """§7.2 第 3 条:初值高度 = 局部地面高度 + 雷达离地高(机身站正时)+ 横滚、俯仰让雷达在机身上
    的位置抬高/压低的量。给不了地面 → 退回建图平均高度(``mean_height``),垂直搜索放到空洞那么大。"""
    for k, v in (("clearance", clearance), ("sensor_z_in_base", sensor_z_in_base),
                 ("mean_height", mean_height)):
        _fin(v, k)
    fx, fy = float(sensor_in_base[0]), float(sensor_in_base[1])
    # 机身绕中心先俯仰再横滚:雷达 (fx, fy, fz) 的竖直位置变化
    cr, sr = math.cos(att.roll), math.sin(att.roll)
    cp, sp = math.cos(att.pitch), math.sin(att.pitch)
    dz = (-sp * fx + cp * sr * fy + cp * cr * sensor_z_in_base) - sensor_z_in_base
    if not ground.heights:
        return InitHeight((mean_height + dz,), GROUND_HOLE_SIGMA_M, True,
                          f"{ground.why}:退回建图平均高度")
    hs = tuple(h + clearance + dz for h in ground.heights)
    why = "; ".join(w for w in (ground.why, att.why) if w)
    sigma = ground.sigma_m if not att.why else max(ground.sigma_m, GROUND_HOLE_SIGMA_M)
    return InitHeight(hs, sigma, False, why)


# ------------------------------------------------------------ 小工具

def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _fin(v: Any, k: str) -> None:
    if not _finite(v):
        raise ContractError(f"{k} 要有限数")


def _uniq(vs: Sequence[float], tol: float = 0.02) -> tuple[float, ...]:
    out: list[float] = []
    for v in vs:
        if all(abs(v - o) > tol for o in out):
            out.append(v)
    return tuple(out)
