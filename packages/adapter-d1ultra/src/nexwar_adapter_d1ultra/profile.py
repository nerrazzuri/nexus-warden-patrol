"""D1 Ultra 能力档案:**全部 UNKNOWN**。不猜、不抄 D1 Max(车身、制动、外参、时钟域都从零开始)。

拿到厂家资料(:mod:`nexwar_adapter_d1ultra.info`)并核实后,逐项升 ``vendor_spec`` / ``measured`` /
``calibrated``,每次改档案单独评审。
"""
from __future__ import annotations

from nexwar_contract.robot_profile import UNKNOWN, RobotCapabilityProfile, profile_for, register

_ENVELOPE = ("body_len", "body_wid", "body_hgt", "payload_envelope")
_MARGIN = ("base_margin", "route_margin", "route_margin_min")
_MOTION = ("kinematics", "lateral", "teleop_max_vx", "teleop_max_wz", "max_vx", "max_wz")
_BRAKING = ("teleop_stop_on_link_loss", "stop_confirm_s", "stop_settle_s", "stop_latency_s",
            "brake_decel_mps2")
_SENSING = ("obstacle_h_lo", "obstacle_h_hi", "obstacle_drop", "nose_half_w",
            "perception_latency_s")
_TERRAIN = ("max_step_m", "max_slope_deg", "stairs")

D1ULTRA = RobotCapabilityProfile(
    model="d1ultra", profile_version="d1ultra-2026.12.11-unknown", adapter_family="d1ultra",
    envelope=dict.fromkeys(_ENVELOPE, UNKNOWN), margin_policy=dict.fromkeys(_MARGIN, UNKNOWN),
    motion=dict.fromkeys(_MOTION, UNKNOWN), braking=dict.fromkeys(_BRAKING, UNKNOWN),
    sensing=dict.fromkeys(_SENSING, UNKNOWN), terrain=dict.fromkeys(_TERRAIN, UNKNOWN),
    notes="MP-ULTRA-01 骨架:没有厂家资料,全部 UNKNOWN;不给默认遥控,不签自主运动。")


def register_profile() -> None:
    if profile_for("d1ultra") is None:
        register(D1ULTRA)
