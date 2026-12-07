"""D81(第 7A.1 阶段):把 D71 选择器接进代理的启动 / 激活流程 —— 隔离,默认关。

``NEXWAR_D81_SELECT=isolated`` 才开(``AgentRuntime.attach_backend_activation``)。开了以后:

- 代理每拍从 :class:`DiscoverySource`(真机上是设备 / 驱动 / TF / 数据统计的采集;本轮只有**替身**
  和合成输入)取一份快照,按 ``DISCOVER → IDENTIFY → VALIDATE → START → VERIFY → READY`` 走。
- 选上以后由 :class:`Launcher` 起对应后端(2D / 3D);后端握手 :class:`BackendHello` 的代次、种类、
  标定身份都要对上;地图清单(:class:`MapManifest`)的种类、标定要跟选上的配置对上。
- ``READY`` 只代表「后端可用」,**不签运动许可**。没到 ``READY``,代理拒一切非零自主速度(停车照发)。
- 运行中断流 / 拔插 / 设备身份 / 地图 / TF / 定位会话 / 后端握手变了 → 撤销:撤所有来源授权
  (D74 闸)、停车、清候选与自由空间证据、拆后端;**实测停稳**以后才重新从 DISCOVER 核。
  **不**自动 3D → 2D,**不**续旧任务。

本模块不碰 ROS、不起进程;真实设备发现没做(没有 M10 实物),所以 D81 仍是 PROTOTYPE。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from nexwar_agent import backend_select as BS
from nexwar_contract.backend_manifest import (
    BackendCapability,
    BackendHello,
    MapManifest,
    same_map,
)

INSTALL_SCHEMA = "nexwar.install/1"


# ---------------------------------------------------------------------------- 装机登记


class RegistryError(ValueError):
    pass


def load_registry(raw: str | dict[str, Any]) -> tuple[BS.RobotProfile, dict[str, BS.SensorProfile]]:
    """装机登记(装机人员核验后写的 JSON)→ 机器人档案 + 雷达档案。格式不对 / 冲突一律抛。"""
    d = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(d, dict) or d.get("schema") != INSTALL_SCHEMA:
        raise RegistryError(f"装机登记 schema 要是 {INSTALL_SCHEMA}")
    sensors: dict[str, BS.SensorProfile] = {}
    seen_dev: dict[tuple[tuple[str, str], ...], str] = {}
    for s in d.get("sensors") or []:
        try:
            p = BS.SensorProfile(
                sensor_id=s["sensor_id"], model=s["model"], kind=s["kind"], driver=s["driver"],
                device=tuple(sorted((str(k), str(v)) for k, v in s["device"].items())),
                topic=s["topic"], msg_type=s["msg_type"], frame_id=s["frame_id"],
                rate_hz=tuple(s["rate_hz"]), per_rev=tuple(s["per_rev"]), rings=tuple(s["rings"]),
                mount=tuple(s["mount"]), calibration_id=s.get("calibration_id"),
                identity_source=s.get("identity_source", "device"))
        except (KeyError, TypeError) as e:
            raise RegistryError(f"雷达登记缺字段 / 类型不对:{e}") from e
        if p.kind not in (BS.KIND_2D, BS.KIND_3D):
            raise RegistryError(f"{p.sensor_id}:kind {p.kind!r} 不认识")
        if p.kind == BS.KIND_2D and p.rings != (1, 1):
            raise RegistryError(f"{p.sensor_id}:2D 雷达线数只能是 1")
        if p.sensor_id in sensors:
            raise RegistryError(f"雷达号 {p.sensor_id} 登记了两次")
        if p.device in seen_dev:
            raise RegistryError(f"{p.sensor_id} 跟 {seen_dev[p.device]} 登记了同一个设备身份")
        if p.identity_source == "install_registration" and "serial" in dict(p.device):
            raise RegistryError(f"{p.sensor_id}:装机登记身份不能同时声称有设备序列号")
        if not all(math.isfinite(x) for x in p.mount):
            raise RegistryError(f"{p.sensor_id}:安装位置不是有限数")
        seen_dev[p.device] = p.sensor_id
        sensors[p.sensor_id] = p
    configs = []
    for c in d.get("configs") or []:
        ids = frozenset((sid, sensors[sid].model) for sid in c["sensors"] if sid in sensors)
        if len(ids) != len(c["sensors"]):
            raise RegistryError(f"配置 {c['name']} 引用了没登记的雷达")
        configs.append(BS.SupportedConfig(c["name"], ids, c["backend"], bool(c["validated"]),
                                          c.get("odd", "")))
    if not sensors or not configs:
        raise RegistryError("装机登记里没有雷达或没有配置")
    return BS.RobotProfile(d.get("robot_model", ""), tuple(configs)), sensors


# ---------------------------------------------------------------------------- 外部接口


@dataclass(frozen=True)
class Snapshot:
    """这一拍看到的东西(拿不到的填 None)。"""
    obs: tuple[BS.Observation, ...]
    manifest: MapManifest | None                  # None = 没有在用的地图,或者是旧图(没清单)
    manifest_legacy: bool = False                 # 有图但没清单(旧格式)
    hello: BackendHello | None = None
    evidence: BS.BackendEvidence | None = None
    loc_session: str | None = None
    tf_signature: tuple[Any, ...] | None = None   # 雷达 TF 链(父子 + 来源 + 数值)的签名
    measured_still: bool = False                  # 实测停稳(里程 / 速度反馈,不是零速指令)


class DiscoverySource(Protocol):
    def snapshot(self, now: float) -> Snapshot: ...


class Launcher(Protocol):
    def start(self, backend: str, gen: int, calibration_ids: tuple[str, ...]) -> None: ...

    def stop_all(self) -> None: ...


# ---------------------------------------------------------------------------- 控制器


@dataclass
class ActivationController:
    selector: BS.BackendSelector
    source: DiscoverySource
    launcher: Launcher
    on_revoke: Callable[[str, tuple[str, ...]], None]
    events: list[dict[str, Any]] = field(default_factory=list)
    _bound: dict[str, Any] = field(default_factory=dict)
    #: 后端起来以后才失败的 BLOCKED:设备 / 地图没变之前不重起(不来回重启后端)
    _hold: tuple[Any, ...] | None = None

    def _ev(self, now: float, kind: str, **kw: Any) -> None:
        self.events.append({"t": now, "kind": kind, "gen": self.selector.gen, **kw})
        if len(self.events) > 5000:
            del self.events[:2500]

    def _revoke(self, now: float, why: str) -> BS.Decision:
        d = self.selector.force_revoke(why)
        self.launcher.stop_all()
        self._bound = {}
        self.on_revoke(why, d.actions)
        self._ev(now, "revoke", why=why)
        return d

    def tick(self, now: float) -> BS.Decision:
        sel = self.selector
        snap = self.source.snapshot(now)
        st = sel.state
        if st == BS.REVOKE_AND_STOP:
            d = sel.stopped_confirmed(measured_still=snap.measured_still)
            if d.state == BS.DISCOVER:
                self._ev(now, "still_confirmed")
            return d
        if st in (BS.DISCOVER, BS.BLOCKED):
            if st == BS.BLOCKED and self._hold is not None:
                if self._hold == self._key(snap):
                    return sel.decision
                self._hold = None
            if snap.manifest is None:
                why = ("地图是旧格式(没有清单),不知道是哪种雷达建的" if snap.manifest_legacy
                       else "没有在用的地图")
                if sel.state != BS.BLOCKED or sel.decision.reason != why:
                    self._ev(now, "blocked", why=why)
                return sel._block(why)
            m = snap.manifest
            mi = BS.MapInfo(m.map_id, m.version, m.sensor_kind, f"{m.digest_alg}:{m.digest}")
            d = sel.evaluate(list(snap.obs), mi, now)
            if d.state == BS.START_BACKEND:
                cal = tuple(sorted(sel.sensors[sid].calibration_id or "" for sid, _ in
                                   d.config.sensors)) if d.config else ()
                if not set(cal) <= set(m.calibration_ids):
                    return self._block_ev(now, f"地图的标定 {list(m.calibration_ids)} 跟这台机器人"
                                               f"现在的雷达标定 {list(cal)} 对不上")
                self._bound = {"manifest": m, "loc_session": None,
                               "tf": snap.tf_signature, "cal": cal}
                self.launcher.start(d.backend or "", d.gen, cal)
                self._ev(now, "start_backend", backend=d.backend, config=d.config.name
                         if d.config else None)
            elif d.state == BS.BLOCKED:
                self._ev(now, "blocked", why=d.reason)
            return d
        # ---- 在起 / 在核 / 已就绪:先查外部变化
        why = self._changed(snap)
        if why:
            return self._revoke(now, why)
        d = sel.watch(list(snap.obs), now, snap.hello.backend if snap.hello else None)
        if d.state == BS.REVOKE_AND_STOP:
            self.launcher.stop_all()
            self._bound = {}
            self.on_revoke(d.reason, d.actions)
            self._ev(now, "revoke", why=d.reason)
            return d
        if st == BS.START_BACKEND and snap.hello is not None:
            h = snap.hello
            if h.gen != sel.gen:
                sel.ignored_late += 1
                return sel.decision
            if h.calibration_id not in self._bound.get("cal", ()):
                return self._block_ev(now, f"后端用的标定 {h.calibration_id} 不是选上的", snap)
            d = sel.backend_started(h.backend, h.gen)
            if d.state == BS.BLOCKED:
                return self._block_ev(now, d.reason, snap)
            return d
        if st == BS.VERIFY_LOCALIZATION and snap.evidence is not None:
            d = sel.localization_verified(snap.evidence)
            if d.state == BS.READY:
                self._bound["loc_session"] = snap.evidence.loc_session
                self._ev(now, "ready", backend=d.backend)
            elif d.state == BS.BLOCKED:
                return self._block_ev(now, d.reason, snap)
            return d
        return sel.decision

    @staticmethod
    def _key(snap: Snapshot) -> tuple[Any, ...]:
        return (tuple((o.sensor_id, o.driver, o.device) for o in snap.obs), snap.manifest,
                snap.tf_signature)

    def _block_ev(self, now: float, why: str, snap: Snapshot | None = None) -> BS.Decision:
        if snap is not None:
            self._hold = self._key(snap)
        self.launcher.stop_all()
        self._ev(now, "blocked", why=why)
        return self.selector._block(why)

    def _changed(self, snap: Snapshot) -> str:
        b = self._bound
        if not b:
            return ""
        m0: MapManifest = b["manifest"]
        if snap.manifest is None:
            return "地图没了 / 变成旧格式"
        same = same_map(m0, snap.manifest)
        if same is None:
            return "地图摘要算法变了,比不了 → 按换图处理"
        if not same:
            return f"换图:{m0.map_id}@{m0.version} → {snap.manifest.map_id}@{snap.manifest.version}"
        if b.get("tf") != snap.tf_signature:
            return "雷达 TF 变了"
        if b.get("loc_session") is not None and snap.evidence is not None \
                and snap.evidence.loc_session != b["loc_session"]:
            return "定位会话变了"
        if self.selector.state == BS.READY and snap.hello is None:
            return "后端握手没了(后端退出?)"
        if self.selector.state == BS.READY and snap.hello is not None \
                and snap.hello.gen != self.selector.gen:
            return "后端代次变了(后端重启?)"
        return ""

    # ------------------------------------------------------------------ 对外

    @property
    def allows_autonomy(self) -> bool:
        """只说后端可以拿去申请许可;许可本身还在运动许可那一层。"""
        return self.selector.state == BS.READY

    def capability(self) -> BackendCapability:
        sel = self.selector
        m: MapManifest | None = self._bound.get("manifest")
        sensors = tuple((sid, sel.sensors[sid].model, sel.sensors[sid].kind)
                        for sid in sorted(sel._seen))
        return BackendCapability(
            state=sel.state, reason=sel.decision.reason, gen=sel.gen, backend=sel.decision.backend,
            map_kind=None if m is None else m.sensor_kind,
            map_id=None if m is None else m.map_id, map_version=None if m is None else m.version,
            calibration_ids=tuple(self._bound.get("cal", ())), sensors=sensors,
            identity_sources=tuple(sel.sensors[s[0]].identity_source for s in sensors))
