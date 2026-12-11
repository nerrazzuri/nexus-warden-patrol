"""MP-CORE-01:机器人能力档案(``nexwar.robot_profile/1``)。

P0 + P1:契约 + D1 Max 档案数据 + 取档案规则。

设计:``docs/MP-CORE-01-机器人能力档案-设计与影响审计-20261211.md``。要点:

- 三类东西分开放:**硬件能力**(``envelope`` / ``motion`` / ``braking`` / ``sensing`` /
  ``terrain``,跟机型走)、**标定参数**(``calibration``,跟这一台走)、**站点业务策略**(余量、跟人距离 …
  **不在档案里**,站点配置另管;``margin_policy`` 只是 D1 Max 今天的默认值,站点能收紧不能放宽)。
- 每个数都是 :class:`Val`:写清来源(厂家规格 / 实测 / 标定 / 暂定 / 不知道)和证据。
- **没有档案 → 没有档案**::func:`profile_for` 取不到就返回 ``None``,没有任何路径回落到 D1 Max 数值。
- 运动和停车能力没核实的机型**不给默认遥控**(:func:`teleop_default`)。
- D1 Max 档案的数一个不变:跟 ``footprint`` 常数逐位相等,黄金表测试锁住。P2–P5(生产模块换参数来源)
  每批单独评审,这里**不动**任何生产模块的取值。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nexwar_contract import footprint as FP
from nexwar_contract.errors import ContractError

SCHEMA = "nexwar.robot_profile/1"
SOURCES = ("vendor_spec", "measured", "calibrated", "provisional", "unknown")
#: 能当「核实过」用的来源(暂定 / 不知道都不算)
VERIFIED_SOURCES = ("vendor_spec", "measured", "calibrated")
#: 产品范围:D1 Max、D1 Ultra(D1 EDU 展厅另管;Unitree / PUDU 下一版)
MODELS = ("d1max", "d1ultra")
#: 遥控默认放开要核实过的项
TELEOP_REQUIRED = (("motion", "teleop_max_vx"), ("motion", "teleop_max_wz"),
                   ("braking", "teleop_stop_on_link_loss"))
#: 自主运动要的项(P4 才会拦;P1 只报)
AUTONOMY_REQUIRED = (("envelope", "body_len"), ("envelope", "body_wid"),
                     ("braking", "stop_confirm_s"), ("braking", "stop_settle_s"),
                     ("sensing", "obstacle_h_lo"), ("sensing", "obstacle_h_hi"))


@dataclass(frozen=True)
class Val:
    value: Any
    source: str
    evidence: str = ""

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ContractError(f"档案值:source 只能是 {SOURCES}")
        if self.source == "unknown" and self.value is not None:
            raise ContractError("档案值:unknown 不能带数(不许猜)")
        if self.source != "unknown" and self.value is None:
            raise ContractError("档案值:有来源就要有数")
        if self.source in VERIFIED_SOURCES and not self.evidence.strip():
            raise ContractError(f"档案值:{self.source} 要写证据(文档 / 记录)")

    @property
    def known(self) -> bool:
        return self.source != "unknown"

    @property
    def verified(self) -> bool:
        return self.source in VERIFIED_SOURCES


UNKNOWN = Val(None, "unknown")
#: 档案里按项列的几节(``calibration`` 是记录列表,另放)
SECTIONS = ("envelope", "margin_policy", "motion", "braking", "sensing", "terrain")


@dataclass(frozen=True)
class RobotCapabilityProfile:
    model: str
    profile_version: str
    adapter_family: str                       # 适配器 ID 的前缀(``nexwar`` / ``d1ultra`` …)
    envelope: dict[str, Val]
    margin_policy: dict[str, Val]
    motion: dict[str, Val]
    braking: dict[str, Val]
    sensing: dict[str, Val]
    terrain: dict[str, Val]
    calibration: tuple[dict[str, Any], ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        if self.model not in MODELS:
            raise ContractError(f"档案:model 只能是 {MODELS}")
        if not self.profile_version or not self.adapter_family:
            raise ContractError("档案:要写版本和适配器")
        for s in SECTIONS:
            d = getattr(self, s)
            if not isinstance(d, dict) or any(not isinstance(v, Val) for v in d.values()):
                raise ContractError(f"档案:{s} 每项都要是 Val")

    def get(self, section: str, key: str) -> Val:
        return getattr(self, section).get(key, UNKNOWN)

    def missing(self, items: tuple[tuple[str, str], ...], *, verified: bool) -> list[str]:
        out = []
        for s, k in items:
            v = self.get(s, k)
            if not (v.verified if verified else v.known):
                out.append(f"{s}.{k}")
        return out

    def to_wire(self) -> dict[str, Any]:
        d: dict[str, Any] = {"schema": SCHEMA, "model": self.model,
                             "profile_version": self.profile_version,
                             "adapter_family": self.adapter_family,
                             "calibration": [dict(c) for c in self.calibration],
                             "notes": self.notes}
        for s in SECTIONS:
            d[s] = {k: {"value": v.value, "source": v.source, "evidence": v.evidence}
                    for k, v in getattr(self, s).items()}
        return d


def parse_profile(d: Any) -> RobotCapabilityProfile:
    if not isinstance(d, dict) or d.get("schema") != SCHEMA:
        raise ContractError(f"档案:不是 {SCHEMA}")
    try:
        secs = {s: {k: Val(v.get("value"), v["source"], v.get("evidence", ""))
                    for k, v in d[s].items()}
                for s in SECTIONS}
        return RobotCapabilityProfile(model=d["model"], profile_version=d["profile_version"],
                                      adapter_family=d["adapter_family"],
                                      calibration=tuple(d.get("calibration", ())),
                                      notes=d.get("notes", ""), **secs)
    except (KeyError, TypeError, AttributeError) as e:
        raise ContractError(f"档案:格式不对({e})") from None


# ----------------------------------------------------------------------------- D1 Max

_FP = "nexwar_contract/footprint.py(导航 V1 车身口径;尺寸量过但没留证据记录 → 暂定)"
_OBS = "nexwar_localizer/obstacles.py ObstacleParams 默认值(现场经验)"
_MP = "nexwar_agent/motion_permit.py 常数(现场经验)"
_C06 = ("docs/真机验证.md C06:遥控时断网 / 飞行模式 / 画面卡住,机器人都停、摇杆变灰"
        "(11-20,C40221,build 27)")
_HAL = "nexwar_adapter_d1max/hal.py:遥控档位由适配器按 SDK 单位换算并经 HalCapabilities 上报"


def _d1max() -> RobotCapabilityProfile:
    P = "provisional"
    return RobotCapabilityProfile(
        model="d1max", profile_version="d1max-2026.12.11-p0", adapter_family="nexwar",
        # P0:尺寸仍以 footprint 为唯一来源(单一来源测试守着),档案引用它;P3 再翻过来
        envelope={"body_len": Val(FP.BODY_LEN, P, _FP), "body_wid": Val(FP.BODY_WID, P, _FP),
                  "body_hgt": UNKNOWN, "payload_envelope": UNKNOWN},
        margin_policy={"base_margin": Val(FP.BASE_MARGIN, P, _FP),
                       "route_margin": Val(FP.ROUTE_MARGIN, P, _FP),
                       "route_margin_min": Val(FP.ROUTE_MARGIN_MIN, P, _FP)},
        motion={"kinematics": Val("legged_diff", P, "D1 Max 不横移(导航外审 11-14 / 11-21)"),
                "lateral": Val(False, P, "同上"),
                # 遥控:上限由适配器上报(HalCapabilities),档案只记「遥控已核实」这件事
                "teleop_max_vx": Val("hal_reported", "measured", _HAL + ";" + _C06),
                "teleop_max_wz": Val("hal_reported", "measured", _HAL + ";" + _C06)},
        braking={"teleop_stop_on_link_loss": Val(True, "measured", _C06),
                 "stop_confirm_s": Val(2.0, P, _MP), "stop_settle_s": Val(0.2, P, _MP),
                 "stop_latency_s": UNKNOWN, "brake_decel_mps2": UNKNOWN},
        sensing={"obstacle_h_lo": Val(0.15, P, _OBS), "obstacle_h_hi": Val(1.30, P, _OBS),
                 "obstacle_drop": Val(0.15, P, _OBS), "nose_half_w": Val(0.10, P, _OBS),
                 "perception_latency_s": Val(0.15, P, "nexwar_agent/obstacles.py(现场经验)")},
        terrain={"max_step_m": UNKNOWN, "max_slope_deg": UNKNOWN, "stairs": UNKNOWN},
        notes="P0:数值照抄今天的常数,一个不变;生产模块还没改从档案取(P2 起逐批评审)。")


D1MAX = _d1max()
_REGISTRY: dict[str, RobotCapabilityProfile] = {"d1max": D1MAX}


def register(p: RobotCapabilityProfile) -> None:
    """登记一个机型档案(D1 Ultra 的适配器在导入时登记它自己的全 UNKNOWN 档案)。"""
    if p.model in _REGISTRY and _REGISTRY[p.model] is not p:
        raise ContractError(f"档案:{p.model} 已经登记过")
    _REGISTRY[p.model] = p


def profile_for(model: str | None) -> RobotCapabilityProfile | None:
    """按机型取档案;**取不到就是 None**,不回落 D1 Max。"""
    if not model:
        return None
    return _REGISTRY.get(model)


def derived(p: RobotCapabilityProfile) -> dict[str, float]:
    """由档案算派生尺寸(跟 ``footprint`` 同一算法);缺项直接抛错,不拿别的机型补。"""
    need = [("envelope", "body_len"), ("envelope", "body_wid"), ("margin_policy", "base_margin"),
            ("margin_policy", "route_margin"), ("margin_policy", "route_margin_min")]
    miss = p.missing(tuple(need), verified=False)
    if miss:
        raise ContractError(f"档案 {p.model}:缺 {', '.join(miss)},算不了车身尺寸")
    L, W = p.get("envelope", "body_len").value, p.get("envelope", "body_wid").value
    bm = p.get("margin_policy", "base_margin").value
    rm = p.get("margin_policy", "route_margin").value
    rmin = p.get("margin_policy", "route_margin_min").value
    hl, hw = L / 2 + bm, W / 2 + bm
    return {"BODY_LEN": L, "BODY_WID": W, "BASE_MARGIN": bm, "ROUTE_MARGIN": rm,
            "ROUTE_MARGIN_MIN": rmin, "BASE_HALF_LEN": hl, "BASE_HALF_WID": hw,
            "ROUTE_MIN_WIDTH": 2 * (hw + rm), "ROUTE_FLOOR_WIDTH": 2 * (hw + rmin)}


@dataclass(frozen=True)
class ProfileStatus:
    model: str | None
    present: bool
    teleop_ok: bool
    teleop_why: str
    autonomy_missing: tuple[str, ...]

    @property
    def warnings(self) -> list[str]:
        w = []
        if not self.present:
            w.append(f"profile_missing:{self.model or 'undeclared'}")
        elif self.autonomy_missing:
            w.append("profile_unknown:" + ",".join(self.autonomy_missing))
        if not self.teleop_ok:
            w.append(f"teleop_blocked:{self.teleop_why}")
        return w


def teleop_default(p: RobotCapabilityProfile | None) -> tuple[bool, str]:
    """默认遥控放不放:没有档案、或运动 / 停车能力没核实 → 不放。"""
    if p is None:
        return False, "没有能力档案"
    miss = p.missing(TELEOP_REQUIRED, verified=True)
    if miss:
        return False, "运动 / 停车能力没核实:" + ",".join(miss)
    return True, ""


def status_for(model: str | None) -> ProfileStatus:
    p = profile_for(model)
    ok, why = teleop_default(p)
    miss = tuple(p.missing(AUTONOMY_REQUIRED, verified=False)) if p is not None else ()
    return ProfileStatus(model, p is not None, ok, why, miss)
