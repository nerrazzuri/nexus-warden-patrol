"""D71(第 7A 阶段):代理自己识别雷达、选 2D / 3D 定位导航后端 —— 隔离原型,**默认不接线**。

规则(指令 D71):

- 识别不只看 ROS 报文类型(3D 投影出来的可以是 ``LaserScan``,2D 也能包成 ``PointCloud2``)。要几样
  **独立**证据都对得上:装机时登记的传感器档案、驱动自报的身份和设备号、数据本身的语义(线数、
  高度分布、每圈点数、频率)、TF。设备说不清自己是什么 → 只认装机登记 + 核验,**不猜**。
- 选择和激活分开:``DISCOVER → IDENTIFY → VALIDATE → START_BACKEND → VERIFY_LOCALIZATION → READY``;
  任一步不满足 → ``BLOCKED``(带原因);``READY`` 里出异常 → ``REVOKE_AND_STOP``。
- **选上了不等于能动**:``READY`` 只是「这套后端可以拿来申请运动许可」,许可照旧由运动许可那一层签。
- 混合配置(2D + 3D 同时在)只有机器人档案里有**已验证**的那种组合才行。3D 坏了**不**自动降成 2D:
  断了先撤销、停稳、清旧状态,再按剩下的设备重新走一遍(地图种类对不上照样拒)。
- 2D 后端没有高度证据,证据里高度必须是 ``None``,不许填假值。

没有 M10 真数据:本模块只是 PROTOTYPE,真机自动识别**没有**验证。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

KIND_2D, KIND_3D = "2d", "3d"
BACKEND_FOR_KIND = {KIND_2D: "nav2d", KIND_3D: "nav3d"}
MSG_SCAN, MSG_CLOUD = "sensor_msgs/msg/LaserScan", "sensor_msgs/msg/PointCloud2"

DISCOVER, IDENTIFY, VALIDATE = "DISCOVER", "IDENTIFY", "VALIDATE"
START_BACKEND, VERIFY_LOCALIZATION, READY = "START_BACKEND", "VERIFY_LOCALIZATION", "READY"
BLOCKED, REVOKE_AND_STOP = "BLOCKED", "REVOKE_AND_STOP"

#: 撤销时要做的事(调用方逐条执行;本模块只列出来、等「停稳了」的确认)
REVOKE_ACTIONS = ("revoke_all_authorizations", "stop", "clear_loc_session", "clear_map_binding",
                  "clear_free_space", "clear_candidates", "clear_permit", "drop_task_no_resume")

#: 投影 / 转换节点:报文是 ``LaserScan`` 但来源其实是 3D 雷达(或反过来)
PROJECTION_DRIVERS = ("pointcloud_to_laserscan", "laserscan_to_pointcloud",
                      "depthimage_to_laserscan")


@dataclass(frozen=True)
class SensorProfile:
    """装机时登记的一台雷达(装机人员核验后写,不是运行时猜的)。"""
    sensor_id: str
    model: str
    kind: str                                   # "2d" / "3d"
    driver: str                                 # 期望的驱动身份
    device: tuple[tuple[str, str], ...]         # 设备身份:USB 号、序列号、IP …
    topic: str
    msg_type: str
    frame_id: str
    rate_hz: tuple[float, float]
    per_rev: tuple[int, int]                    # 2D:每圈束数;3D:每帧点数
    rings: tuple[int, int]                      # 2D 必须 (1, 1)
    mount: tuple[float, float, float, float, float, float]   # x y z roll pitch yaw(机身系)
    calibration_id: str | None                  # 这台雷达在这台机器人上的标定;2D / 3D 各自标
    #: D81:设备身份从哪来。``device`` = 设备 / 驱动自报序列号(档案里要有 ``serial``);
    #: ``install_registration`` = 设备报不出可靠序列号(M10),用装机登记的 USB 口路径 + VID:PID 组合,
    #: **不冒充**自动读到了序列号(状态里照实写身份来源)
    identity_source: str = "device"


@dataclass(frozen=True)
class SupportedConfig:
    name: str
    sensors: frozenset[tuple[str, str]]         # {(sensor_id, model)}
    backend: str                                # "nav2d" / "nav3d"
    validated: bool                             # 有独立验证档案才算 True
    odd: str = ""


@dataclass(frozen=True)
class RobotProfile:
    model: str
    configs: tuple[SupportedConfig, ...]


@dataclass(frozen=True)
class MapInfo:
    map_id: str
    version: str
    sensor_kind: str                            # 这张图是用哪种雷达建的
    digest: str


@dataclass(frozen=True)
class Observation:
    """运行时看到的一台雷达(驱动自报 + 数据统计 + TF)。拿不到的填 ``None``。"""
    sensor_id: str
    driver: str | None
    device: tuple[tuple[str, str], ...]
    topic: str
    msg_type: str
    frame_id: str
    rate_hz: float | None
    per_rev: int | None
    rings: int | None
    z_spread_m: float | None                    # 雷达系里点的高度跨度(2D 几乎是 0)
    tf_mount: tuple[float, float, float, float, float, float] | None
    last_rx: float                              # 代理单调钟


@dataclass(frozen=True)
class BackendEvidence:
    """后端交给公共核心的证据(两种后端同一个格式)。"""
    backend: str
    gen: int
    map_id: str
    map_version: str
    loc_session: str
    xy_sigma_m: float
    yaw_sigma_rad: float
    height_m: float | None                      # 2D:必须 None
    input_identity: str                         # "native" / "derived" / "unknown"
    observed_at: float
    healthy: bool


@dataclass
class Decision:
    state: str
    reason: str = ""
    config: SupportedConfig | None = None
    backend: str | None = None
    gen: int = 0
    actions: tuple[str, ...] = ()


TF_TOL_M, TF_TOL_RAD = 0.03, math.radians(2.0)
STALE_S = 1.0


def _kind_from_data(o: Observation) -> str | None:
    """只凭数据语义猜「像 2D 还是像 3D」;说不准 → None。不单独作结论。"""
    if o.rings is not None and o.rings > 1:
        return KIND_3D
    if o.z_spread_m is not None and o.rings is not None and o.rings <= 1:
        return KIND_2D if o.z_spread_m < 0.02 else None
    return None


def identify(o: Observation, p: SensorProfile | None) -> str:
    """一台雷达对不对得上它的登记档案;对上了回 ``""``,对不上回原因。"""
    if p is None:
        return f"{o.sensor_id}:没有登记档案(未知设备,不猜型号)"
    if not o.driver:
        return f"{o.sensor_id}:驱动没报身份"
    if o.driver in PROJECTION_DRIVERS or o.driver != p.driver:
        return f"{o.sensor_id}:驱动是 {o.driver},档案要 {p.driver}(驱动 / 档案冲突)"
    have = dict(o.device)
    reg = dict(p.device)
    if p.identity_source == "device" and "serial" not in reg:
        return f"{o.sensor_id}:档案说设备自报身份,但没登记序列号(档案不完整)"
    if p.identity_source == "install_registration":
        if not {"usb_path", "vid_pid"} <= set(reg):
            return f"{o.sensor_id}:装机登记身份要有 USB 口路径和 VID:PID"
    elif p.identity_source != "device":
        return f"{o.sensor_id}:身份来源 {p.identity_source!r} 不认识"
    for k, v in p.device:
        if have.get(k) != v:
            return f"{o.sensor_id}:设备 {k}={have.get(k)!r},档案登记 {v!r}(换过雷达?)"
    if o.msg_type != p.msg_type or o.topic != p.topic:
        return f"{o.sensor_id}:话题 / 报文类型 {o.topic} {o.msg_type} 跟档案不一样"
    k = _kind_from_data(o)
    if k is not None and k != p.kind:
        return f"{o.sensor_id}:数据看着是 {k},档案登记 {p.kind}(报文类型会骗人)"
    return ""


def validate(o: Observation, p: SensorProfile, now: float) -> str:
    if now - o.last_rx > STALE_S:
        return f"{o.sensor_id}:数据断了 {now - o.last_rx:.1f} s"
    if p.calibration_id is None:
        return f"{o.sensor_id}:没有标定({p.kind} 要单独标)"
    if o.rate_hz is None or not p.rate_hz[0] <= o.rate_hz <= p.rate_hz[1]:
        return f"{o.sensor_id}:频率 {o.rate_hz} 不在 {p.rate_hz}"
    if o.per_rev is None or not p.per_rev[0] <= o.per_rev <= p.per_rev[1]:
        return f"{o.sensor_id}:每圈 / 每帧点数 {o.per_rev} 不在 {p.per_rev}"
    if o.rings is None or not p.rings[0] <= o.rings <= p.rings[1]:
        return f"{o.sensor_id}:线数 {o.rings} 不在 {p.rings}"
    if o.frame_id != p.frame_id:
        return f"{o.sensor_id}:坐标系 {o.frame_id},档案 {p.frame_id}"
    if o.tf_mount is None:
        return f"{o.sensor_id}:查不到 TF"
    dp = math.dist(o.tf_mount[:3], p.mount[:3])
    da = max(abs(math.remainder(a - b, math.tau)) for a, b in zip(o.tf_mount[3:], p.mount[3:],
                                                                  strict=True))
    if dp > TF_TOL_M or da > TF_TOL_RAD:
        return f"{o.sensor_id}:TF 跟登记的安装位置差 {dp:.3f} m / {math.degrees(da):.1f}°"
    return ""


@dataclass
class BackendSelector:
    robot: RobotProfile
    sensors: dict[str, SensorProfile]
    state: str = DISCOVER
    gen: int = 0
    decision: Decision = field(default_factory=lambda: Decision(DISCOVER))
    ignored_late: int = 0
    _seen: dict[str, Observation] = field(default_factory=dict)
    _map: MapInfo | None = None

    # ---------------------------------------------------------------- 选

    def evaluate(self, obs: list[Observation], map_info: MapInfo | None, now: float) -> Decision:
        """DISCOVER → IDENTIFY → VALIDATE → 选出配置。撤销没停稳之前不重新选。"""
        if self.state == REVOKE_AND_STOP:
            return self.decision
        if not obs:
            return self._block("没发现雷达")
        ids = [o.sensor_id for o in obs]
        if len(set(ids)) != len(ids):
            return self._block(f"同一个雷达号出现多次 {sorted(ids)}(多候选冲突)")
        devs = [tuple(sorted(o.device)) for o in obs if o.device]
        if len(set(devs)) != len(devs):
            return self._block("两个雷达报了同一个设备身份(多候选冲突)")
        for o in obs:
            why = identify(o, self.sensors.get(o.sensor_id))
            if why:
                return self._block(why)
        for o in obs:
            why = validate(o, self.sensors[o.sensor_id], now)
            if why:
                return self._block(why)
        have = frozenset((o.sensor_id, self.sensors[o.sensor_id].model) for o in obs)
        match = [c for c in self.robot.configs if c.sensors == have]
        kinds = {self.sensors[o.sensor_id].kind for o in obs}
        if not match:
            if len(kinds) > 1:
                return self._block(f"2D + 3D 混合配置 {sorted(have)} 没有登记")
            return self._block(f"这组雷达 {sorted(have)} 机器人档案里没有")
        cfg = match[0]
        if not cfg.validated:
            return self._block(f"配置 {cfg.name} 没有独立验证档案")
        kind = KIND_3D if cfg.backend == "nav3d" else KIND_2D
        if map_info is None:
            return self._block("没有在用的地图")
        if map_info.sensor_kind != kind:
            m = map_info
            return self._block(f"地图 {m.map_id}@{m.version} 是 {m.sensor_kind} 建的,"
                               f"这套后端是 {kind}")
        self.gen += 1
        self._seen = {o.sensor_id: o for o in obs}
        self._map = map_info
        self.state = START_BACKEND
        self.decision = Decision(START_BACKEND, "", cfg, cfg.backend, self.gen)
        return self.decision

    def backend_started(self, backend: str, gen: int) -> Decision:
        if gen != self.gen or self.state != START_BACKEND:
            self.ignored_late += 1
            return self.decision
        if backend != self.decision.backend:
            return self._block(f"起来的后端是 {backend},选的是 {self.decision.backend}")
        self.state = VERIFY_LOCALIZATION
        self.decision = Decision(VERIFY_LOCALIZATION, "", self.decision.config, backend, gen)
        return self.decision

    def localization_verified(self, ev: BackendEvidence) -> Decision:
        """后端交来的「定位核过了」;旧一代的 / 不是这套后端的 / 证据不合规矩的,不认。"""
        if ev.gen != self.gen or self.state != VERIFY_LOCALIZATION:
            self.ignored_late += 1
            return self.decision
        why = check_evidence(ev, self.decision.backend, self._map)
        if why:
            return self._block(why)
        self.state = READY
        self.decision = Decision(READY, "", self.decision.config, ev.backend, self.gen)
        return self.decision

    # ---------------------------------------------------------------- 运行中

    def watch(self, obs: list[Observation], now: float, backend: str | None) -> Decision:
        """READY(或在起)的时候盯着:断流、换雷达、多了少了设备、后端变了 → 撤销并停。"""
        if self.state not in (START_BACKEND, VERIFY_LOCALIZATION, READY):
            return self.decision
        cur = {o.sensor_id: o for o in obs}
        why = ""
        if set(cur) != set(self._seen):
            why = f"雷达变了:{sorted(self._seen)} → {sorted(cur)}"
        else:
            for sid, o in cur.items():
                was = self._seen[sid]
                if dict(o.device) != dict(was.device) or o.driver != was.driver:
                    why = f"{sid}:设备 / 驱动换了"
                    break
                if now - o.last_rx > STALE_S:
                    why = f"{sid}:数据断了 {now - o.last_rx:.1f} s"
                    break
        if (not why and backend is not None and self.state == READY
                and backend != self.decision.backend):
            why = f"后端变成 {backend}"
        if why:
            self.force_revoke(why)
        return self.decision

    def force_revoke(self, why: str) -> Decision:
        """D81:外面发现的变化(地图 / 定位会话 / TF / 后端握手)也走同一条撤销路。"""
        self.gen += 1                                   # 旧一代的结果从此一律不认
        self.state = REVOKE_AND_STOP
        self.decision = Decision(REVOKE_AND_STOP, why, None, None, self.gen, REVOKE_ACTIONS)
        return self.decision

    def stopped_confirmed(self, *, measured_still: bool) -> Decision:
        """撤销以后:**实测**停稳了才回到 DISCOVER 重新核(取消回执、零速指令都不算停稳)。"""
        if self.state == REVOKE_AND_STOP and measured_still:
            self.state = DISCOVER
            self._seen, self._map = {}, None
            self.decision = Decision(DISCOVER, self.decision.reason, gen=self.gen)
        return self.decision

    @property
    def autonomy_eligible(self) -> bool:
        """只说「可以拿去申请许可」,不是许可本身。"""
        return self.state == READY

    def status(self) -> dict[str, Any]:
        """给站点 / App / 网页看:实际设备、后端、拒绝原因。"""
        return {"state": self.state, "reason": self.decision.reason, "gen": self.gen,
                "backend": self.decision.backend,
                "config": self.decision.config.name if self.decision.config else None,
                "sensors": [{"id": sid, "model": self.sensors[sid].model,
                             "kind": self.sensors[sid].kind} for sid in sorted(self._seen)]}

    def _block(self, why: str) -> Decision:
        self.state = BLOCKED
        self.decision = Decision(BLOCKED, why, gen=self.gen)
        return self.decision


def check_evidence(ev: BackendEvidence, backend: str | None, m: MapInfo | None) -> str:
    if ev.backend != backend:
        return f"证据来自 {ev.backend},选的是 {backend}"
    if m is None or (ev.map_id, ev.map_version) != (m.map_id, m.version):
        return "证据的地图跟在用的不是一张"
    if backend == "nav2d" and ev.height_m is not None:
        return "2D 后端没有高度证据,证据里不能有高度"
    if ev.input_identity not in ("native", "derived", "unknown"):
        return f"输入身份 {ev.input_identity!r} 不认识"
    if not ev.healthy:
        return "后端报不健康"
    if not (math.isfinite(ev.xy_sigma_m) and math.isfinite(ev.yaw_sigma_rad)):
        return "误差不是有限数"
    return ""
