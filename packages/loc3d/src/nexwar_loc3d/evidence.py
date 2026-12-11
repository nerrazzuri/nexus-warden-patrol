"""分项证据(D03):每一项都有自己的状态,**不合成一个新的可信度**。

状态:``VALID`` 有效 / ``UNKNOWN`` 不知道 / ``INCOMPLETE`` 不完整 / ``TIMEOUT`` 超时 /
``STALE`` 陈旧 /
``INVALID`` 不对 / ``NOT_RUN`` 没跑 / ``NOT_APPLICABLE`` 不适用。规矩:

- 只有 ``VALID`` 是有效;未知、超时、不完整、陈旧**一律不能冒充有效**(:func:`is_valid` 只认 VALID);
- 输入身份、输入完整、新鲜度、位姿正确性四类分开;位姿正确性这里**永远不是 VALID**:没有独立
  真值,worker 只能给位置 / 朝向的分项证据,不能证明位姿对;
- 搜索充分性(按范围搜完没有)与候选召回(正确位置在不在候选里)分开;召回没有真值 → UNKNOWN;
- 全局歧义、方向退化、地图 / 场景覆盖、候选一致性分别报告,只描述;没有在新 CAL 上定过的门槛,
  这些项给数值和 ``threshold: None``,状态是 ``VALID``(指「量出来了」)或 ``UNKNOWN``。
"""
from __future__ import annotations

import math
from typing import Any

STATUSES = ("VALID", "UNKNOWN", "INCOMPLETE", "TIMEOUT", "STALE", "INVALID", "NOT_RUN",
            "NOT_APPLICABLE")
#: 研究线 / D63 的输入门限(复现用,不是生产阈值)
MAX_FRAME_GAP_S = 0.25


def item(status: str, why: str = "", **value: Any) -> dict[str, Any]:
    assert status in STATUSES, status
    return {"status": status, "why": why, **value}


def is_valid(it: dict[str, Any] | None) -> bool:
    return isinstance(it, dict) and it.get("status") == "VALID"


def identity(req: Any, actual_digest: str | None, cap: Any, worker: dict[str, Any]
             ) -> dict[str, Any]:
    """输入身份:地图摘要对上、采集身份精确对齐、定位会话 / 后端代次原样带上。"""
    ids = {"req_id": req.req_id, "attempt_id": req.attempt_id, "query_id": req.query_id,
           "stage": req.stage, "map_ref": req.map_ref, "map_digest_req": req.map_digest,
           "map_digest_actual": actual_digest, "loc_session": req.loc_session,
           "backend_epoch": req.backend_epoch, "src_seq": req.src_seq,
           "capture_source": getattr(cap, "source", req.capture_source),
           "capture_t_ns": req.t_ns, "capture_t_kind": req.t_kind,
           "worker_boot": worker.get("boot"), "code": worker.get("code")}
    if actual_digest is None:
        return item("UNKNOWN", "地图摘要没算出来", **ids)
    if actual_digest != req.map_digest:
        return item("INVALID", "地图清单摘要跟请求不一样(换图 / 错图)", **ids)
    if cap is None:
        return item("INVALID", "采集身份对不上", **ids)
    if req.loc_session is None or req.backend_epoch is None:
        return item("INCOMPLETE", "缺定位会话或后端代次:不能把结果绑到哪一次定位", **ids)
    return item("VALID", **ids)


def integrity(cap: Any, form: str, motion_ok: bool, motion_why: str, motion: dict[str, Any],
              max_gap_s: float = MAX_FRAME_GAP_S, *, check_content: bool = True
              ) -> dict[str, Any]:
    """输入完整:帧数、断档、跳号、负时间戳、重发、乱序;L 形式另要求站定证明。"""
    if cap is None:
        return item("NOT_RUN", "没有采集")
    g = dict(cap.integrity)
    g["form"] = form
    g["motion"] = motion
    probs = []
    if not cap.frames:
        return item("INVALID", "窗口里没有雷达帧", **g)
    if g.get("neg_stamps"):
        probs.append(f"负时间戳 {g['neg_stamps']} 帧")
    if g.get("resends"):
        probs.append(f"重发 {g['resends']} 帧")
    if g.get("reordered"):
        probs.append(f"乱序 {g['reordered']} 帧")
    if g.get("seq_gaps"):
        probs.append(f"序号跳 {g['seq_gaps']}")
    if check_content and g.get("content_repeats"):
        # 同内容、新时间戳:可能是驱动冻结 / 旧扫描重打时间戳,也可能不是 —— 不能确认是独立采集
        probs.append(f"同内容重复 {g['content_repeats']} 帧(不能确认是独立采集)")
    if form == "L":
        if (g.get("max_gap_s") or 0) > max_gap_s:
            probs.append(f"帧间断档 {g['max_gap_s']} s > {max_gap_s} s")
        if not motion_ok:
            # 没有可信运动补偿:跨运动 / 断档的窗口不能拼成可信局部图
            return item("INVALID" if motion_why == "moving" else "INCOMPLETE",
                        "L 要站定证明(这里不做运动补偿):" + (motion_why or "?"), **g)
    if probs:
        return item("INCOMPLETE", ";".join(probs), **g)
    return item("VALID", **g)


def freshness(req: Any, cap: Any, t_start_mono: float, t_end_mono: float,
              deadline_s: float) -> dict[str, Any]:
    """新鲜度:结果算完时距请求多久;在线来源还看缓冲里最新数据离采集时刻多远。"""
    took = t_end_mono - t_start_mono
    v: dict[str, Any] = {"compute_s": round(took, 3), "deadline_s": deadline_s}
    if cap is not None and "lag_s" in cap.integrity:
        v["lag_at_capture_s"] = cap.integrity["lag_s"]
    if took > deadline_s:
        return item("STALE", "算完已经超过截止", **v)
    if cap is None:
        return item("NOT_RUN", "没有采集", **v)
    if req.capture_source == "bag":
        return item("NOT_APPLICABLE", "录包回放:没有在线新鲜度(只记计算耗时)", **v)
    return item("VALID", **v)


def search(runs: dict[str, Any], level: str, local: dict[str, Any] | None) -> dict[str, Any]:
    """搜索充分性:每个源按自己的范围搜完没有(**不是**召回)。"""
    per = {}
    for k, r in runs.items():
        per[k] = {"status": r.status, "complete": r.complete, "reason": r.reason,
                  "n_cands": len(r.cands), "t_s": round(r.t_s, 3), "range": r.search_range,
                  "proxy": r.proxy, "native": r.native}
    done = [k for k, r in runs.items() if r.ran]
    complete = [k for k, r in runs.items() if r.complete]
    v = {"level": level, "local": local, "per_source": per, "complete_sources": complete}
    if not done:
        return item("NOT_RUN", "一个源都没跑", **v)
    if any(r.status == "TIMEOUT" for r in runs.values()):
        return item("TIMEOUT", "有源超时没搜完", **v)
    if len(complete) < len(runs):
        return item("INCOMPLETE", "有源没跑完 / 出错", **v)
    return item("VALID", **v)


def recall() -> dict[str, Any]:
    return item("UNKNOWN", "没有独立真值:不知道正确位置在不在候选里(与搜索是否搜完是两回事)")


def pose_correctness() -> dict[str, Any]:
    return item("UNKNOWN", "worker 不能证明位姿正确(没有独立真值);下面只给位置 / 朝向的分项证据")


def position(best: list[float] | None, inl: float | None, degen: dict[str, Any] | None,
             cov: dict[str, Any] | None) -> dict[str, Any]:
    if best is None:
        return item("NOT_RUN", "没有解")
    v = {"x": round(best[0], 3), "y": round(best[1], 3), "inlier": inl,
         "degeneracy": degen, "coverage": cov}
    return item("VALID" if degen and cov else "UNKNOWN",
                "" if degen and cov else "退化 / 覆盖没量出来", **v)


def heading(best: list[float] | None, rivals: list[list[float]] | None,
            degen: dict[str, Any] | None) -> dict[str, Any]:
    if best is None:
        return item("NOT_RUN", "没有解")
    return item("VALID", yaw_deg=round(best[2], 2), same_place_other_heading=rivals or [],
                yaw_info=(degen or {}).get("yaw_info"), threshold=None)


def ambiguity(amb: float | None, alt: list[list[float]], n_sols: int) -> dict[str, Any]:
    v = {"amb_ratio": amb, "rivals": alt[:5], "n_sols": n_sols, "threshold": None,
         "rival_rule": "离最好解 > 2 m 或 > 20°"}
    if n_sols < 2:
        return item("UNKNOWN", "只有一个解:看不出有没有对手(不是「没有歧义」)", **v)
    return item("VALID", **v)


def direction_degeneracy(degen: dict[str, Any] | None, why: str = "") -> dict[str, Any]:
    if degen is None:
        return item("NOT_RUN", why or "没算")
    return item("VALID", **degen)


def map_coverage(cov: dict[str, Any] | None) -> dict[str, Any]:
    if cov is None:
        return item("NOT_RUN", "没解,不知道看哪里")
    return item("VALID", threshold=None, **cov)


def candidate_consistency(cons: dict[str, Any] | None) -> dict[str, Any]:
    if cons is None:
        return item("NOT_RUN", "没解")
    return item("VALID", threshold=None, **cons)


def finite(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else None


# ---------------------------------------------------------------- 第 3 轮:分开记的三项
def capture_physical(cap: Any) -> dict[str, Any]:
    """物理采集可信性(和完整性、新鲜度分开):要**原生采集身份**才能判;没有 → UNKNOWN。

    内容相同**单独**不当冻结证明(静止场景、量化都可能);它只让完整性不是 VALID。"""
    if cap is None:
        return item("NOT_RUN", "没有采集")
    g = cap.integrity
    nat = g.get("native") or {"available": False}
    v = {"native": nat, "content_repeats": g.get("content_repeats", 0),
         "observed": g.get("observed") or {"available": False}}
    if not nat.get("available"):
        # SRC-02:旁听节点的 observed 级身份只说明「话题上帧在前进」,不是物理采集证明
        return item("UNKNOWN", "驱动没给原生采集身份(传感器序号 / 硬件时间 / 驱动启动号):"
                               "判不了是不是真的新采集", **v)
    if nat.get("restamped") or nat.get("sensor_seq_not_increasing"):
        return item("INVALID", "原生身份显示旧扫描被重新打了时间戳 / 传感器序号没前进", **v)
    if nat.get("driver_boots", 1) > 1 or nat.get("fields_missing"):
        return item("INCOMPLETE", "窗口里驱动重启过 / 原生身份字段不全", **v)
    if not nat.get("clock_verified"):
        # SRC-02:驱动级身份齐了,但雷达时钟的时间语义 / 偏移 / 漂移 / 同步误差界没核实
        return item("UNKNOWN", "驱动级身份齐全,但雷达时钟没核实:物理采集时刻判不了", **v)
    return item("VALID", **v)


def freshness_eng(req: Any, cap: Any, budget: Any) -> dict[str, Any]:
    """工程模式新鲜度:截止剩余 + 在线缓冲滞后。滞后门槛没有 CAL 数据 → 只记、判 UNKNOWN。"""
    v: dict[str, Any] = {"deadline_left_s": round(budget.left_s(), 3),
                         "elapsed_s": round(budget.elapsed_s(), 3), "max_lag_s": req.max_lag_s}
    if cap is None:
        return item("NOT_RUN", "没有采集", **v)
    for k in ("lag_s", "recv_age_s"):
        if k in cap.integrity:
            v[k] = cap.integrity[k]
    if budget.expired():
        return item("STALE", "已过截止", **v)
    if req.capture_source == "bag":
        return item("NOT_APPLICABLE", "录包回放:没有在线新鲜度", **v)
    if req.max_lag_s is None:
        return item("UNKNOWN", "在线滞后只记录:生产年龄门槛等 CAL 数据", **v)
    lag = max(float(v.get("lag_s") or 0.0), float(v.get("recv_age_s") or 0.0))
    if lag > req.max_lag_s:
        return item("STALE", f"缓冲滞后 {lag:.2f} s > {req.max_lag_s} s", **v)
    return item("VALID", **v)


def search_eng(runs: dict[str, Any], level: str, applicable: tuple[str, ...],
               window: Any, window_stats: dict[str, Any]) -> dict[str, Any]:
    """工程模式搜索充分性:**分母 = 这一级别该跑的源**(全局 T1 / T3 / T5;局部 T3 / T5),
    没跑 / 超时 / 出错都算没搜完,不从分母里拿掉。局部只说「窗口里搜完没有」。"""
    per = {}
    for k, r in runs.items():
        per[k] = {"status": r.status, "complete": r.complete, "reason": r.reason,
                  "n_cands": len(r.cands), "t_s": round(r.t_s, 3), "range": r.search_range,
                  "proxy": r.proxy, "native": r.native, "applicable": k in applicable,
                  "window_check": window_stats.get(k)}
    complete = [k for k in applicable if k in runs and runs[k].complete]
    v = {"level": level, "per_source": per, "applicable": list(applicable),
         "complete_sources": complete, "denominator": len(applicable),
         "window": None if window is None else {
             "x": window.x, "y": window.y, "yaw_deg": window.yaw_deg,
             "radius_m": window.radius_m, "yaw_half_deg": window.yaw_half_deg},
         "scope": "window" if window is not None else "whole_map"}
    if not any(k in runs and runs[k].ran for k in applicable):
        return item("NOT_RUN", "该跑的源一个都没跑", **v)
    if any(k in runs and runs[k].status == "TIMEOUT" for k in applicable):
        return item("TIMEOUT", "有源超时没搜完", **v)
    if len(complete) < len(applicable):
        return item("INCOMPLETE", "有源没跑 / 出错", **v)
    return item("VALID", **v)
