"""D1 Ultra(W)能力档案。不猜、不抄 D1 Max(车身、制动、外参、时钟域都从零开始)。

MP-ULTRA-02(12-11 收到厂家资料后):只把**厂家文档里白纸黑字写着的**几项填成 ``vendor_spec``,证据写到
文档名 + 章节;其余照旧 UNKNOWN。特别是:

- **遥控和停车一项都没填**(``teleop_max_vx`` / ``teleop_max_wz`` / ``teleop_stop_on_link_loss`` /
  停车时间):厂家只写了「3 秒收不到 SDK 数据 → 阻尼趴下」(FAQ 6.9),那是**倒下**不是停车,也没实测。
  所以代理照旧**不给默认遥控**。
- 余量(``margin_policy``)是站点策略,不从厂家规格来;障碍高度等感知项本体没有雷达,等 U08。
- 厂家两份文档对不上的地方(SDK 包里旧文档 D1 Ultra 16 kg / 宽 360 mm,新指南 Ultra-W 22 kg /
  宽 430 mm),按**新指南 V2.0.7(Ultra-W)**填 —— 我们买的是 Ultra-W(轮足)。
"""
from __future__ import annotations

from nexwar_contract.robot_profile import (
    UNKNOWN,
    RobotCapabilityProfile,
    Val,
    profile_for,
    register,
)

#: 证据:厂家指南(sha256 登记在 received.jsonl)
GUIDE = "智元四足机器人D1 Ultra-W SDK开发指南V2.0.7_20260717.pdf"
_S13 = f"{GUIDE} §1.3 产品参数"
_S416 = f"{GUIDE} §4.1.6 move 参数范围"
V = "vendor_spec"

_MARGIN = ("base_margin", "route_margin", "route_margin_min")
_SENSING = ("obstacle_h_lo", "obstacle_h_hi", "obstacle_drop", "nose_half_w",
            "perception_latency_s")

D1ULTRA = RobotCapabilityProfile(
    model="d1ultra", profile_version="d1ultra-2026.12.11-vendor-v2.0.7", adapter_family="d1ultra",
    envelope={"body_len": Val(0.630, V, _S13 + " 站立尺寸 630 mm"),
              "body_wid": Val(0.430, V, _S13 + " 站立尺寸 430 mm"),
              "body_hgt": Val(0.485, V, _S13 + " 站立尺寸 485 mm"),
              "payload_envelope": UNKNOWN},
    margin_policy=dict.fromkeys(_MARGIN, UNKNOWN),
    motion={"kinematics": Val("legged_wheel_omni", V,
                              f"{GUIDE} §1.1 16 自由度;URDF ultra_w.urdf 四个 FOOT 关节为轮"),
            "lateral": Val(True, V, _S416 + " vy 0.1–1.0 m/s"),
            "teleop_max_vx": UNKNOWN, "teleop_max_wz": UNKNOWN,
            "max_vx": Val(3.7, V, _S416 + " vx 0.05–3.7 m/s;§1.3 最大速度 3.7 m/s"),
            "max_wz": Val(3.0, V, _S416 + " yaw_rate 0.1–3.0 rad/s")},
    braking={"teleop_stop_on_link_loss": UNKNOWN, "stop_confirm_s": UNKNOWN,
             "stop_settle_s": UNKNOWN, "stop_latency_s": UNKNOWN, "brake_decel_mps2": UNKNOWN},
    sensing=dict.fromkeys(_SENSING, UNKNOWN),
    terrain={"max_step_m": Val(0.16, V, _S13 + " 连续攀爬楼梯高度 16 cm"),
             "max_slope_deg": Val(30, V, _S13 + " 最大爬坡角度 标准环境 30°(极限 40°不用)"),
             "stairs": Val(True, V, _S13 + " 连续攀爬楼梯高度 16 cm")},
    notes="MP-ULTRA-02:只填厂家指南 V2.0.7 明写的规格;遥控 / 停车 / 余量 / 感知仍 UNKNOWN,"
          "不给默认遥控、不签自主运动。厂家规格 ≠ 我们这台实测,上真机后逐项核。")


def register_profile() -> None:
    if profile_for("d1ultra") is None:
        register(D1ULTRA)
