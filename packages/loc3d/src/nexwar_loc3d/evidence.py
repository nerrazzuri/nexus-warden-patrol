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
              max_gap_s: float = MAX_FRAME_GAP_S) -> dict[str, Any]:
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
