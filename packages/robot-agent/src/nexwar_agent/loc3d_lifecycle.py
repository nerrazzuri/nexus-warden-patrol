"""3D-D05:四级定位生命周期(只决定**影子**要不要问三维、怎么问;不改生产定位)。

1. **known** 已知位置(已提交、可信):默认,不问三维;
2. **tracking** 连续跟踪:保留 Super-LIO,不问三维;
3. **local** 局部重定位(优先):有候选 / 先验 / 最近可信位姿 → 三维只在它附近筛候选、先验本身当种子;
4. **global** 全局(最后手段):什么都没有时才全图搜。

三维的结果只是 Super-LIO 的候选初值 / Shadow 证据:仍要 Super-LIO 收敛、MapFit、生产核对;不覆盖
权威位姿、不签发许可(worker 回的 ``seed.authoritative`` 永远是 False)。半径、时限是影子用的搜索
范围,不是生产阈值。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

LEVELS = ("known", "tracking", "local", "global")
#: 影子搜索范围(不是生产阈值)
LOCAL_BASE_M = 3.0
LAST_TRUSTED_MAX_AGE_S = 30.0
LAST_TRUSTED_MAX_MOVED_M = 5.0
LOCAL_MAX_M = 10.0


@dataclass(frozen=True)
class Plan:
    level: str
    query_3d: bool
    prior_deg: tuple[float, float, float] | None   # x, y, 航向(度)
    radius_m: float | None
    why: str


def classify(*, committed: bool, tracking: bool,
             candidate: tuple[float, float, float] | None = None,
             last_trusted: tuple[tuple[float, float, float], float, float] | None = None
             ) -> Plan:
    """``candidate`` / ``last_trusted`` 的位姿是 (x, y, 航向弧度);
    ``last_trusted`` = (位姿, 多久前 s, 之后里程走了多远 m)。"""
    if committed and tracking:
        return Plan("tracking", False, None, None, "连续跟踪:保留 Super-LIO,不问三维")
    if committed:
        return Plan("known", False, None, None, "位置已知(已提交):不问三维")
    if candidate is not None and all(math.isfinite(v) for v in candidate):
        x, y, w = candidate
        return Plan("local", True, (x, y, math.degrees(w)), LOCAL_BASE_M,
                    "有候选:局部优先,三维只在候选附近筛")
    if last_trusted is not None:
        (x, y, w), age, moved = last_trusted
        if (math.isfinite(age) and math.isfinite(moved) and 0 <= age <= LAST_TRUSTED_MAX_AGE_S
                and 0 <= moved <= LAST_TRUSTED_MAX_MOVED_M):
            return Plan("local", True, (x, y, math.degrees(w)),
                        min(LOCAL_MAX_M, LOCAL_BASE_M + moved),
                        f"最近可信位姿 {age:.0f} s 前、之后走了 {moved:.1f} m:局部")
    return Plan("global", True, None, None, "没有候选 / 先验 / 新近可信位姿:全局(最后手段)")


# ================================================================ 第 3 轮(P3D-B):真正的局部重定位
#: 预测的不确定度模型(影子参数,**未在 CAL 上标定**;只决定窗口多大,不是生产阈值)
SIGMA_POS_BASE_M = 0.3
SIGMA_POS_PER_M = 0.05          # 每走 1 m 位置不确定度增加
SIGMA_YAW_BASE_DEG = 3.0
SIGMA_YAW_PER_RAD = 5.0         # 每累计转 1 rad 航向不确定度增加(度)
WINDOW_K = 3.0                  # 窗口 = 基础半径 + k·σ
YAW_HALF_BASE_DEG = 10.0
YAW_HALF_MAX_DEG = 180.0


@dataclass(frozen=True)
class TrustedPose:
    """最近一次**真的通过核对**的位姿(已提交不等于可信)和当时那段连续里程的状态。"""
    pose: tuple[float, float, float]           # 地图系 x, y, 航向(弧度)
    odom: tuple[float, float, float]           # 核对那一刻的里程 x, y, 航向(弧度)
    segment: int                               # 连续里程段号(定位器 ``_epoch``:断流 / 跳变就变)
    path: float                                # 当时累计里程(m)
    turned: float                              # 当时累计转角(rad)
    at: float                                  # 单调钟(s)
    map_key: tuple[str, ...]                   # 地图身份(map_ref + D81 摘要)
    session: int | None
    how: str                                   # verify / renew


@dataclass(frozen=True)
class Prediction:
    pose: tuple[float, float, float]           # 预测的当前位姿(地图系,弧度)
    sigma_pos_m: float
    sigma_yaw_deg: float
    age_s: float
    moved_m: float
    turned_rad: float
    trust: dict


def _se2(a: tuple[float, float, float], b: tuple[float, float, float]
         ) -> tuple[float, float, float]:
    """a ⊕ b"""
    c, s = math.cos(a[2]), math.sin(a[2])
    return (a[0] + c * b[0] - s * b[1], a[1] + s * b[0] + c * b[1],
            math.atan2(math.sin(a[2] + b[2]), math.cos(a[2] + b[2])))


def _inv(a: tuple[float, float, float]) -> tuple[float, float, float]:
    c, s = math.cos(a[2]), math.sin(a[2])
    return (-c * a[0] - s * a[1], s * a[0] - c * a[1], -a[2])


def predict(t: TrustedPose | None, *, odom: tuple[float, float, float] | None, segment: int,
            path: float, turned: float, now: float, map_key: tuple[str, ...]
            ) -> tuple[Prediction | None, str]:
    """可信位姿 ⊕ (当时里程⁻¹ ⊕ 现在里程):**同一段连续里程**才算。→ (预测, 不能预测的原因)。"""
    if t is None:
        return None, "没有核过的可信位姿"
    if t.map_key != map_key:
        return None, "可信位姿是别的图 / 别的地图内容的"
    if odom is None or segment != t.segment:
        return None, "里程断过(不是同一段连续里程):相对变换不可信"
    age = now - t.at
    moved, rot = path - t.path, turned - t.turned
    if not (math.isfinite(age) and 0 <= age <= LAST_TRUSTED_MAX_AGE_S):
        return None, f"可信位姿太旧({age:.0f} s)"
    if not (math.isfinite(moved) and 0 <= moved <= LAST_TRUSTED_MAX_MOVED_M):
        return None, f"之后走得太远({moved:.1f} m)"
    rel = _se2(_inv(t.odom), odom)
    p = _se2(t.pose, rel)
    sp = SIGMA_POS_BASE_M + SIGMA_POS_PER_M * moved
    sy = SIGMA_YAW_BASE_DEG + SIGMA_YAW_PER_RAD * max(0.0, rot)
    return Prediction(p, round(sp, 3), round(sy, 2), round(age, 2), round(moved, 3),
                      round(rot, 3),
                      {"verified": True, "source": f"trusted_{t.how}", "age_s": round(age, 2),
                       "moved_m": round(moved, 3), "turned_rad": round(rot, 3),
                       "sigma_pos_m": round(sp, 3), "sigma_yaw_deg": round(sy, 2),
                       "segment": segment, "session": t.session,
                       "model": "SE2 odom delta; sigma uncalibrated (shadow)"}), ""


@dataclass(frozen=True)
class Plan3:
    level: str
    op: str                                    # query / check / none
    window: tuple[float, float, float, float, float] | None   # x, y, 航向度, 半径, 航向半宽度
    trust: dict
    pose_deg: tuple[float, float, float] | None                # check 用
    hint_deg: tuple[float, float, float] | None                # 没核过的二维候选:只记
    why: str


def classify3(*, committed: bool, tracking: bool, last_trusted: Prediction | None,
              current: tuple[float, float, float] | None = None,
              candidate: tuple[float, float, float] | None = None, why_no_pred: str = ""
              ) -> Plan3:
    """四级(工程模式):

    - known / tracking → 轻量三维核验(``op = check``,在当前位姿上),**不搜候选**;
    - local → 只有**预测的可信先验**能开窗口(位置半径、航向半宽分开);没核过的候选只当提示;
    - global → 其余(最后手段)。"""
    hint = None
    if candidate is not None and all(math.isfinite(v) for v in candidate):
        hint = (candidate[0], candidate[1], math.degrees(candidate[2]))
    if committed and current is not None and all(math.isfinite(v) for v in current):
        cur = (current[0], current[1], math.degrees(current[2]))
        lvl = "tracking" if tracking else "known"
        return Plan3(lvl, "check", None, {}, cur, hint, f"{lvl}:只做轻量三维核验,不搜候选")
    prediction = last_trusted
    if prediction is not None:
        x, y, w = prediction.pose
        r = min(LOCAL_MAX_M, LOCAL_BASE_M + WINDOW_K * prediction.sigma_pos_m)
        yh = min(YAW_HALF_MAX_DEG, YAW_HALF_BASE_DEG + WINDOW_K * prediction.sigma_yaw_deg)
        return Plan3("local", "query", (x, y, math.degrees(w), round(r, 3), round(yh, 2)),
                     prediction.trust, None, hint,
                     "预测的可信先验(同一段连续里程):局部窗口")
    return Plan3("global", "query", None, {}, None, hint,
                 "没有可用的可信先验:全局(最后手段)" + (f";{why_no_pred}" if why_no_pred else "")
                 + (";没核过的候选只当提示" if hint else ""))
