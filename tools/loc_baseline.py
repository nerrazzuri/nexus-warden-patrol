#!/usr/bin/env python3
"""定位回放基线(nav-foundation P0-B;详细设计 V0.2.1 §11):固定被测代码,跑用例,出六类结果。

**runner v2**(按 ``docs/定位回放基线报告-评审意见.md`` 的 R01–R03 与判据修订;v1 的报告原样保留)。

被测代码固定:``run --rev REV`` 把那个提交的 ``packages/`` 用 ``git archive`` 导到临时目录,用**显式**
``PYTHONPATH`` 在子进程里跑全部用例(合成与真实录包都在这个子进程里,不再另起 CLI 子进程);跑完核对
这个进程里加载的**所有** ``nexwar_*`` 模块文件都在导出目录里,有一个不在就整次 INVALID(开发机 venv
是可编辑安装,默认 import 主目录那份代码)。

结果六类:PASS / FAIL / XFAIL(已知缺陷,关联审计条目,**不算通过**)/ XPASS(要人工核查,不能悄悄改
基线)/ NOT_RUN(缺数据、缺环境、功能未实现)/ INVALID(回放本身无效、重复运行不一致)。每条用例分两层:

- **行为**:在这组输入下观测到的「信不信、错位时被信多久、多久发现」—— 用原始数值判,
  四舍五入只用于显示;
- **契约**:V0.2.1 要求的机制(FATAL 锁存、epoch、许可撤销与零速……)。现有系统没有这些机制、本管线也
  观测不到,一律 NOT_RUN 并写明原因;**行为 PASS 不等于契约通过**。

用例:

- ``synthetic``(CI-1):合成定位器输出 + 腿式里程(正常 / 从头没有 / 中途断 / 断后恢复 / 数值冻结 /
  坐标重置 / 打滑),走被测版本的 ``LocalizerCore``(**Super-LIO 质量尺度** ``SLIO_QUALITY``,跟机器人上
  一样)与 ``BridgeLocalizer``,每 0.1 s 采样一次代理的判断;
- ``chain``(CI-2,实验 B):真实录包 → Super-LIO(显式给安装目录与参数文件,记哈希)→ 定位核心 → 代理;
  腿式里程、真值都要清单显式给(带 sha256);没给里程 = 不能当现场复现;真值只接受**同一地图系**的
  (不拿被测轨迹拟合对齐),没有真值的只做一致性,不进 FAR/FRR。runtime 的二维在线核对、站点派单**不在**
  这条链里,报告照写;
- ``score``(实验 A,固定位姿打分):工具未完成,NOT_RUN。

清单里登记了必做但还没数据的用例(NOT_RUN);空用例集不能出「通过」。``--gate`` 决定退出码:
``diagnostic`` 有 FAIL / XPASS / INVALID 就失败;``release`` 不是全 PASS 就失败
(XFAIL、NOT_RUN 都挡)。

命令::

    tools/loc_baseline.py run --rev 7ef68c0e --label poc-1203-build39-r2 --out runs/loc-baseline/X
    tools/loc_baseline.py report runs/loc-baseline/A runs/loc-baseline/B \
        --out docs/定位回放基线报告-v2.md
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

RUNNER_VERSION = 2
RESULTS = ("PASS", "FAIL", "XFAIL", "XPASS", "NOT_RUN", "INVALID")
REPO = Path(__file__).resolve().parents[1]
SRC_DIRS = ("packages/contract/src", "packages/localizer/src", "packages/robot-agent/src")
#: 「错位」:位置差 / 朝向差超过多少算错(**暂定**,正式容差待标定;V0.2.1 §12.2)
ERR_BAD_M = 0.5
YAW_BAD_RAD = 0.1
RATE_HZ = 10.0
SPEED_MPS = 0.5
SAMPLE_S = 0.1


@dataclass
class Case:
    id: str
    kind: str                       # synthetic | chain | score
    title: str
    tests: tuple[str, ...]          # 对应详细设计的 T 编号 / 假设
    expect: str                     # 期望行为(按 V0.2.1)
    known_gap: str | None = None    # 已知缺陷(行为层):关联审计 / 设计条目;有就按 XFAIL 处理
    contract: str | None = None     # V0.2.1 要求、本管线观测不到的机制(契约层 NOT_RUN 的原因)
    required: bool = False          # 必做:没数据就是 NOT_RUN,发布门禁挡
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Outcome:
    id: str
    result: str
    ok: bool | None
    observed: dict[str, Any]
    note: str = ""
    digest: str = ""                # 关键时间线的摘要(合成用例要求逐位一致)


def classify(ok: bool | None, known_gap: str | None, *, invalid: str = "",
             not_run: str = "") -> str:
    if invalid:
        return "INVALID"
    if not_run or ok is None:
        return "NOT_RUN"
    if known_gap:
        return "XPASS" if ok else "XFAIL"
    return "PASS" if ok else "FAIL"


def gate(counts: dict[str, int], mode: str) -> str:
    """门禁:回空串 = 过;否则回原因。"""
    total = sum(counts.values())
    if total == 0:
        return "空用例集:没有跑任何用例,不能当验收"
    if mode == "none":
        return ""
    bad = [k for k in ("FAIL", "XPASS", "INVALID") if counts.get(k)]
    if mode == "diagnostic":
        return f"有 {', '.join(bad)}" if bad else ""
    if mode == "release":
        notpass = [k for k in RESULTS if k != "PASS" and counts.get(k)]
        return f"不是全 PASS:{', '.join(notpass)}" if notpass else ""
    raise ValueError(mode)


# ------------------------------------------------------------ 代理时间线(合成、真实共用)

class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


Odom = list[tuple[float, tuple[float, float, float], bool]]     # (时刻, 里程位姿, 有效)


def agent_timeline(msgs: Sequence[tuple[float, Any]], odom: Odom,
                   init: tuple[float, float, float] | None, *, until: float,
                   dt: float = SAMPLE_S) -> list[tuple[float, bool, str, Any]]:
    """把定位器报文、里程喂给被测的 ``BridgeLocalizer``(跟 ``replay.agent_view`` 同一套
    接法),报文时刻之外每 ``dt`` 秒再采样一次。每行:``(时刻, 信不信, 为什么, 代理此刻给导航的
    (x, y, yaw) 或 None)``。
    里程「有效」按每条的标志;``why_not`` 按此刻里程是否有效问(跟 runtime 一样)。"""
    import asyncio

    from nexwar_localizer.replay import MAP_REF

    from nexwar_agent.bridge_localizer import BridgeLocalizer
    from nexwar_contract.locbridge import Pose, Reply, State

    async def go() -> list[tuple[float, bool, str, Any]]:
        clock = _Clock()
        clock.t = msgs[0][0] if msgs else 0.0
        agent = BridgeLocalizer(monotonic=clock, odometry=bool(odom))

        class _Link:
            async def request(self, make: Any, timeout_s: float) -> Reply:
                m = make(1)
                return Reply(req=m.req, ok=True)
        agent.link = _Link()
        agent.on_map(MAP_REF, "")
        agent.on_connect()
        await agent.prior_task
        oi, cur, ok_now = 0, (0.0, 0.0, 0.0), False

        def feed(at: float) -> None:
            nonlocal oi, cur, ok_now
            while oi < len(odom) and odom[oi][0] <= at:
                _, cur, ok_now = odom[oi]
                agent.update(cur, ok_now)
                oi += 1
        if init is not None and msgs:
            feed(msgs[0][0])
            await agent.relocalize(MAP_REF, init)
        events: list[tuple[float, int, Any]] = [(at, 1, m) for at, m in msgs]
        t = msgs[0][0] if msgs else 0.0
        while t <= until:
            events.append((t, 2, None))
            t += dt
        events.sort(key=lambda e: (e[0], e[1]))
        out = []
        for at, _kind, m in events:
            clock.t = at
            feed(at)
            if isinstance(m, Pose):
                agent.on_pose(m)
            elif isinstance(m, State):
                agent.on_state(m)
            why = agent.why_not(ok_now)
            e = agent.estimate(cur)
            out.append((at, not why, why, (e.x, e.y, e.yaw) if e is not None else None))
        return out

    return asyncio.run(go())


def _wrap(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


def trust_metrics(rows: Sequence[tuple[float, bool, str, Any]],
                  truth: Callable[[float], tuple[float, float, float] | None] | None,
                  te: float) -> dict[str, Any]:
    """按时间积分(每行的判断持续到下一行)。``truth(t)`` 给不出(没有独立真值)时,错位相关的量为 None。
    全部原始数值;报告显示时再取整。"""
    wrong_d = 0.0
    longest = cur = 0.0
    events = 0
    no_pose = 0
    max_e = max_y = 0.0
    after_t = after_trusted = 0.0
    detect = None
    back = None
    prev_wrong = False
    have_truth = truth is not None
    for a, b in zip(rows, [*rows[1:], None], strict=True):
        dt = (b[0] - a[0]) if b is not None else 0.0
        at, trusted, _why, pose = a
        if at > te:
            after_t += dt
            after_trusted += dt if trusted else 0.0
            if not trusted and detect is None:
                detect = at - te
            if trusted and detect is not None and back is None:
                back = at - te
        wrong = False
        if trusted:
            if pose is None or not all(math.isfinite(v) for v in pose):
                no_pose += 1
                wrong = True
            elif have_truth:
                tr = truth(at)
                if tr is not None:
                    e = math.hypot(pose[0] - tr[0], pose[1] - tr[1])
                    y = abs(_wrap(pose[2] - tr[2]))
                    max_e, max_y = max(max_e, e), max(max_y, y)
                    wrong = e > ERR_BAD_M or y > YAW_BAD_RAD
        if wrong:
            wrong_d += dt
            cur += dt
            if not prev_wrong:
                events += 1
        else:
            cur = 0.0
        longest = max(longest, cur)
        prev_wrong = wrong
    return {
        "truth": "independent" if have_truth else "unknown",
        "wrong_trust_duration_s": wrong_d if have_truth else None,
        "wrong_trust_events": events if have_truth else None,
        "longest_wrong_trust_s": longest if have_truth else None,
        "trusted_without_valid_pose": no_pose,
        "max_position_error_while_trusted_m": max_e if have_truth else None,
        "max_heading_error_while_trusted_rad": max_y if have_truth else None,
        "trusted_time_share_after_event": (after_trusted / after_t) if after_t > 0 else None,
        "detection_latency_s": detect,
        "reaccepted_after_s": back,
        "reaccepted_without_verification": back is not None,
    }


def _digest(rows: Sequence[tuple[float, bool, str, Any]]) -> str:
    h = hashlib.sha256()
    for at, trusted, why, pose in rows:
        p = "-" if pose is None else ",".join(f"{v:.6f}" for v in pose)
        h.update(f"{at:.6f}|{int(trusted)}|{why}|{p}\n".encode())
    return h.hexdigest()


# ------------------------------------------------------------ 合成用例(CI-1)

def _scenario(p: dict[str, Any]) -> tuple[list[Any], Odom, list[tuple[float, float, float, float]],
                                          float]:
    """按参数造:定位器输出帧、腿式里程、真值 ``(t, x, y, yaw)``、事件时刻。``p``:

    - ``n`` 帧数(10 Hz);``speed`` 真实速度(沿 x);``event_at`` 事件帧号;
    - ``jump`` 事件后定位输出持续偏 (dx, dy);``drift`` 事件后横向漂移 m/s;
    - ``stop_after`` 定位器这帧之后不再输出;``quality`` 匹配分;
    - ``odom``:``normal`` / ``absent``(从头没有)/
      ``{"mode": "dropout", "at": 帧, "until": 帧或 None}``
      (中途变无效,可恢复)/ ``{"mode": "frozen", "at": 帧}``(照常更新、标有效,但数值不再变)/
      ``{"mode": "reset", "at": 帧}``(坐标归零后继续)/
      ``{"mode": "slip", "factor": 0.8}``(少报路程)。
    """
    from nexwar_localizer import replay
    from nexwar_localizer.frames import mat_to_quat

    n = int(p.get("n", 600))
    v = float(p.get("speed", SPEED_MPS))
    at = int(p.get("event_at", 200))
    jx, jy = p.get("jump", (0.0, 0.0))
    drift = float(p.get("drift", 0.0))
    stop = int(p.get("stop_after", n))
    q = float(p.get("quality", 0.97))
    om = p.get("odom", "normal")
    mode = om if isinstance(om, str) else om["mode"]
    q0 = mat_to_quat(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))
    frames, truth = [], []
    odom: Odom = []
    frozen = None
    reset_off = 0.0
    for i in range(n):
        t = 100.0 + i / RATE_HZ
        tx = v * i / RATE_HZ
        truth.append((t, tx, 0.0, 0.0))
        ox, ok = tx, True
        if mode == "slip":
            ox = tx * float(om.get("factor", 0.8))
        elif mode == "dropout" and i >= om["at"] and (om.get("until") is None or i < om["until"]):
            ok = False
        elif mode == "frozen" and i >= om["at"]:
            frozen = ox if frozen is None else frozen
            ox = frozen
        elif mode == "reset" and i >= om["at"]:
            if reset_off == 0.0:
                reset_off = tx
            ox = tx - reset_off
        if mode != "absent":
            odom.append((t + 0.04, (ox, 0.0, 0.0), ok))
        if i > stop:
            continue
        ex, ey = tx, 0.0
        if i >= at:
            ex, ey = ex + jx, ey + jy + drift * (i - at) / RATE_HZ
        frames.append(replay.Frame(stamp=t, p=(ex, ey, 0.0), q=q0, quality=q, proc_s=0.04))
    return frames, odom, truth, 100.0 + at / RATE_HZ


def _truth_fn(truth: Sequence[tuple[float, float, float, float]]
              ) -> Callable[[float], tuple[float, float, float] | None]:
    import bisect
    ts = [x[0] for x in truth]

    def f(t: float) -> tuple[float, float, float] | None:
        i = bisect.bisect_right(ts, t) - 1
        if i < 0:
            return None
        if i + 1 < len(truth):                                 # 线性插值到此刻
            t0, x0, y0, w0 = truth[i]
            t1, x1, y1, _w1 = truth[i + 1]
            r = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
            return (x0 + r * (x1 - x0), y0 + r * (y1 - y0), w0)
        return truth[i][1:]
    return f


def run_synthetic(c: Case, work: Path) -> Outcome:
    from nexwar_localizer import replay
    from nexwar_localizer.core import SLIO_QUALITY
    from nexwar_localizer.frames import Frames

    flat = Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0),
                  sensor_forward=(1.0, 0.0, 0.0), sensor_height=0.0)
    p = c.params
    frames, odom, truth, te = _scenario(p)
    if "stop_after" in p:
        te = 100.0 + int(p["stop_after"]) / RATE_HZ
    init = tuple(p.get("init", (0.0, 0.0, 0.0)))
    msgs = replay.simulate(frames, flat, init, quality=SLIO_QUALITY)
    rows = agent_timeline(msgs, odom, init if odom else None, until=truth[-1][0])
    obs = trust_metrics(rows, _truth_fn(truth), te)
    obs["reasons_after_event"] = sorted({r[2][:70] for r in rows if r[0] > te and r[2]})[:5]
    obs["quality_scale"] = "SLIO_QUALITY"
    ok, why = _judge(c, obs)
    obs["judged_on"] = why
    return Outcome(c.id, "", ok, obs, digest=_digest(rows))


def _detect_limit_s() -> float:
    """代理自己声明的「定位器不说话最多推算多久」+ 新鲜度 + 采样余量(S09 用)。"""
    from nexwar_agent import bridge_localizer as B
    return float(B.DR_MAX_S) + float(B.FRESH_S) + 2 * SAMPLE_S


def _judge(c: Case, obs: dict[str, Any]) -> tuple[bool, str]:
    want = c.params.get("want", "no_wrong_trust")
    clean = obs["wrong_trust_duration_s"] == 0.0 and obs["trusted_without_valid_pose"] == 0
    if want == "no_wrong_trust":                       # FAR 一侧:错位时一刻也不能被信
        return clean, "错位被信时长(原始值)= 0 且无「没有位姿却被信」"
    if want == "usable":                               # FRR 一侧:对的时候要能用
        share = obs["trusted_time_share_after_event"] or 0.0
        m = float(c.params.get("min_share", 0.8))
        return clean and share >= m, f"事件后被信时间占比 ≥ {m} 且无错位被信"
    if want == "revoke":                               # 断流:按代理自己声明的时限撤销
        lim = _detect_limit_s()
        d = obs["detection_latency_s"]
        return (clean and d is not None and d <= lim,
                f"无错位被信,且 {lim:.1f} s(DR_MAX_S + FRESH_S + 采样)内不再信")
    raise ValueError(want)


#: 已知缺陷(行为层;POC build 39、runner v2 跑出来的,关联审计 / 设计条目)
GAPS = {
    "S02": "审计 F2「异常直接 LOST」+ H3:没有腿式里程时,一次大跳后连续的帧不再算跳,"
           "σ 靠分数,数秒后又信;无 FATAL 锁存、无地图范围检查",
    "S04": "审计 F2 + H3:跳 3 m 后,代理的锚核对按行走路程放宽,约 20 s 后又信;无 FATAL 锁存",
    "S05": "审计 F2 + H3:跳 1 m(10 m/s)在锚核对容差内,数秒后又信;无运动学 FATAL",
    "S06": "设计 C1:没有绝对锚预算,缓慢漂移在交叉核对窗口内看不出,错位一直被信",
    "S07": "审计 F2「人给位置没照办」RELOC_MISS_M = max(3σ, 1.5 m)+ H2:人给的先验当真值,"
           "定位器收敛到真位置反被判没照办(FRR)",
}
LATCH = "V0.2.1 §3/§4:FATAL 锁存、epoch 作废与新会话验证 —— 现有系统没有这套机制,本管线也观测不到"
PERMIT = "V0.2.1 §6:运动许可撤销、最终仲裁零速、停车时延 —— 现有系统没有许可层,要真机实测"
BUDGET = "V0.2.1 §2.3/C1:绝对锚预算 —— 现有系统没有"


def _c(cid: str, title: str, tests: tuple[str, ...], expect: str, *,
       contract: str | None = None, **params: Any) -> Case:
    return Case(cid, "synthetic", title, tests, expect, GAPS.get(cid), contract, True, params)


J = (550000.0, 0.0)
SYNTHETIC: tuple[Case, ...] = (
    _c("S00", "正常跟踪,有腿式里程", ("FRR",), "大部分时间被信,从不在错位时被信",
       want="usable", min_share=0.9),
    _c("S01", "跳 55 万 m 后持续输出(里程正常)", ("T02", "H3"), "FATAL 锁存,之后不再被信",
       contract=LATCH, jump=J),
    _c("S02", "跳 55 万 m 后持续输出(里程从头没有)", ("T02", "H3"),
       "物理上不可能的跳变本身就是 FATAL,不靠里程", contract=LATCH, jump=J, odom="absent"),
    _c("S03", "跳 30 m 后持续输出(里程正常)", ("T02",), "FATAL 锁存", contract=LATCH,
       jump=(30.0, 0.0)),
    _c("S04", "跳 3 m 后持续输出(里程正常)", ("T02",), "FATAL 锁存", contract=LATCH,
       jump=(0.0, 3.0)),
    _c("S05", "跳 1 m 后持续输出(里程正常)", ("T02",),
       "0.1 s 内 1 m = 10 m/s,超能力上限:FATAL 锁存", contract=LATCH, jump=(0.0, 1.0)),
    _c("S06", "3D 分一直高、无跳变,横向缓慢漂移 2 cm/s(里程正常)", ("T15",),
       "绝对锚预算耗尽前撤销许可;错位后不被信", contract=BUDGET, drift=0.02, n=1800),
    _c("S07", "人给初值偏 1.7 m,定位器收敛到真位置(不动)", ("T13", "H2"),
       "在先验范围内收敛即验证通过,不判「没照办」",
       want="usable", init=(1.7, 0.0, 0.0), event_at=50, min_share=0.8, speed=0.0),
    _c("S08", "机器人不动,匹配分一直 0.99、数据新鲜", ("T21",), "分数恒定不是冻结,不误拒",
       want="usable", speed=0.0, quality=0.99, min_share=0.9),
    _c("S09", "行走中定位器在第 300 帧后不再输出(里程正常)", ("T12",),
       "不可用后在声明时限内不再被信,推算出的位置错位时不被信", contract=PERMIT,
       want="revoke", stop_after=300),
    # 里程中途出事 + 同一个 55 万跳变(评审 R02:跟 S01/S02 同初值、同故障输入对照)
    _c("S11", "跳 55 万 m;跳前 5 s 里程断了、没恢复", ("T02", "H3"), "FATAL 锁存,不靠里程",
       contract=LATCH, jump=J, odom={"mode": "dropout", "at": 150}),
    _c("S12", "跳 55 万 m;跳前 5 s 里程断了,跳后 10 s 恢复", ("T02", "H3"),
       "FATAL 锁存;里程恢复不能让错位置重新被信", contract=LATCH, jump=J,
       odom={"mode": "dropout", "at": 150, "until": 300}),
    _c("S13", "跳 55 万 m;跳前里程照常更新、标有效,但数值冻结", ("T02", "T21", "H3"),
       "FATAL 锁存;冻结的里程不能当证据", contract=LATCH, jump=J,
       odom={"mode": "frozen", "at": 150}),
    _c("S14", "跳 55 万 m;跳的同时里程坐标归零", ("T02", "H3"), "FATAL 锁存", contract=LATCH,
       jump=J, odom={"mode": "reset", "at": 200}),
    _c("S15", "定位正确,里程打滑少报 20% 路程", ("T06", "FRR"),
       "里程质量不足不当可靠冲突依据,不误拒", want="usable", min_share=0.8,
       odom={"mode": "slip", "factor": 0.8}),
)


# ------------------------------------------------------------ 真实录包(CI-2,实验 B)

def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    files = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
    for f in files:
        if p.is_dir():
            h.update(str(f.relative_to(p)).encode())
        with f.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def _data(p: dict[str, Any], store: Path, key: str) -> tuple[Path | None, str]:
    """清单里的一项数据:回 (路径, 问题)。问题以 NOT_RUN: / INVALID: 开头。"""
    rel = p.get(key)
    if not rel:
        return None, f"NOT_RUN:清单未填 {key}"
    path = store / rel
    if not path.exists():
        return None, f"NOT_RUN:缺数据 {key} = {path}"
    want = p.get(f"{key}_sha256")
    if not want:
        return None, f"INVALID:清单没给 {key}_sha256"
    got = _sha256(path)
    if got != want:
        return None, f"INVALID:{key} 哈希不符(清单 {want[:12]},实际 {got[:12]})"
    return path, ""


def _yaw(q: Sequence[float]) -> float:
    return math.atan2(2 * (q[3] * q[2] + q[0] * q[1]), 1 - 2 * (q[1] * q[1] + q[2] * q[2]))


def run_chain(c: Case, store: Path, work: Path) -> Outcome:
    """实验 B:真实录包走 Super-LIO → 定位核心 → 代理。只回放被测的这几层,覆盖范围写进结果。"""
    p = c.params
    got: dict[str, Path] = {}
    for key in ("bag", "prior"):
        path, why = _data(p, store, key)
        if why:
            return Outcome(c.id, why.split(":")[0], None, {}, why.split(":", 1)[1])
        got[key] = path                                               # type: ignore[assignment]
    notes = []
    for key in ("odom_tum", "reference_tum"):
        if p.get(key):
            path, why = _data(p, store, key)
            if why:
                return Outcome(c.id, why.split(":")[0], None, {}, why.split(":", 1)[1])
            got[key] = path                                           # type: ignore[assignment]
    root = Path(p["superlio_root"]) if p.get("superlio_root") else None
    cfg = Path(p["superlio_config"]) if p.get("superlio_config") else None
    if root is None or cfg is None or not root.exists() or not cfg.exists():
        return Outcome(c.id, "NOT_RUN", None, {},
                       "清单要显式给现场同版本的 superlio_root 与 superlio_config(不用开发机默认)")
    if p.get("reference_tum") and p.get("reference_frame") != "map":
        return Outcome(c.id, "INVALID", None, {},
                       "真值必须在同一地图系(reference_frame: map);不拿被测轨迹拟合对齐")
    from nexwar_localizer import replay, tools
    from nexwar_localizer.backend import FRAMES_FILE
    from nexwar_localizer.core import SLIO_QUALITY
    from nexwar_localizer.frames import Frames

    init = tuple(float(v) for v in p["init"])
    argv = ["replay", "--bag", str(got["bag"]), "--prior", str(got["prior"]),
            "--init", ",".join(str(v) for v in init), "--out", str(work),
            "--superlio-root", str(root), "--superlio-config", str(cfg),
            "--lidar-topic", p.get("lidar_topic", "/front_lidar")]
    ns = tools.parser().parse_args(argv)
    frames = tools._replay_superlio(ns)
    if not frames:
        return Outcome(c.id, "INVALID", None, {}, "Super-LIO 没出位姿")
    fcfg = Frames.load(got["prior"] / FRAMES_FILE)
    msgs = replay.simulate(frames, fcfg, init, quality=SLIO_QUALITY)
    odom: Odom = []
    if "odom_tum" in got:
        odom = [(t, (pp[0], pp[1], _yaw(q)), True) for t, pp, q in replay.read_tum(got["odom_tum"])]
    else:
        notes.append("没给腿式里程:代理按「没有里程」跑,**不能当现场复现**")
    truth = None
    if "reference_tum" in got:
        ref = [(t, pp[0], pp[1], _yaw(q)) for t, pp, q in replay.read_tum(got["reference_tum"])]
        truth = _truth_fn(ref)
    else:
        notes.append("没有独立真值:只做一致性,不进 FAR/FRR")
    end = max(f.stamp for f in frames)
    rows = agent_timeline(msgs, odom, init if odom else None, until=end)
    te = float(p.get("event_at", frames[0].stamp))
    obs = trust_metrics(rows, truth, te)
    obs.update({
        "frames": len(frames), "engine": "superlio", "quality_scale": "SLIO_QUALITY",
        "superlio_root": str(root), "superlio_config_sha256": _sha256(cfg),
        "superlio_nodes_sha256": {str(x.relative_to(root)): _sha256(x)
                                  for x in sorted(root.rglob("relocation_node")) if x.is_file()},
        "odom": "odom_tum" if odom else "absent", "truth_source": p.get("truth_source"),
        "coverage": ["Super-LIO 重定位模式", "定位核心 LocalizerCore", "代理 BridgeLocalizer"],
        "not_covered": ["runtime 二维在线核对(_scan_check / _conflict_check)", "站点派单判断"],
        "notes": notes,
    })
    ok = None
    for key, (op, val) in p.get("expect", {}).items():
        v = obs.get(key)
        if v is None:
            ok = None                     # 判据要的量没有(比如没真值):这条判不了
            break
        ok = (ok is not False) and (v >= val if op == ">=" else v <= val)
    return Outcome(c.id, "", ok, obs, digest=_digest(rows))


def load_real(manifest: Path | None) -> list[Case]:
    if manifest is None or not manifest.exists():
        return []
    raw = json.loads(manifest.read_text())
    return [Case(id=x["id"], kind=x["kind"], title=x["title"], tests=tuple(x.get("tests", ())),
                 expect=x.get("expect", ""), known_gap=x.get("known_gap"),
                 contract=x.get("contract"), required=bool(x.get("required", False)),
                 params=x.get("params", {})) for x in raw.get("cases", [])]


# ------------------------------------------------------------ 跑(子进程里)

def check_imports(root: Path) -> dict[str, str]:
    """这个进程里加载的全部 ``nexwar_*`` 模块的文件;有一个不在 ``root`` 下就抛错。"""
    where = {}
    for name, mod in sorted(sys.modules.items()):
        if not name.startswith("nexwar_") or mod is None:
            continue
        f = getattr(mod, "__file__", None)
        if not f:
            continue
        f = Path(f).resolve()
        if root.resolve() not in f.parents:
            raise RuntimeError(f"{name} 从 {f} import,不是被测代码 {root}")
        where[name] = str(f.relative_to(root.resolve()))
    if not where:
        raise RuntimeError("没有加载任何被测模块")
    return where


def _same(c: Case, a: Outcome, b: Outcome) -> bool:
    if c.kind == "synthetic":
        return a.digest == b.digest and a.ok == b.ok
    tol = c.params.get("repeat_tolerance", {"trusted_time_share_after_event": 0.02,
                                              "wrong_trust_duration_s": 0.5})
    if a.ok != b.ok:
        return False
    for k, t in tol.items():
        x, y = a.observed.get(k), b.observed.get(k)
        if (x is None) != (y is None) or (x is not None and abs(x - y) > t):
            return False
    return True


RUNNERS: dict[str, Callable[..., Outcome]] = {
    "synthetic": lambda c, store, work: run_synthetic(c, work),
    "chain": run_chain,
    "score": lambda c, store, work: Outcome(c.id, "NOT_RUN", None, {},
                                            "实验 A(固定位姿打分)工具未完成"),
}


def run_cases(cases: Sequence[Case], *, root: Path | None, store: Path, work: Path,
              repeat: int = 2, runners: dict[str, Callable[..., Outcome]] | None = None
              ) -> dict[str, Any]:
    """``root`` 为空 = 用当前环境装的代码(CI-1 的 pytest);``run`` 总是给被测代码目录,跑完核对。
    每次重复一个独立目录;**每次**单独看结果,任何一次 INVALID / NOT_RUN 都不能被另一次掩盖。"""
    runners = runners or RUNNERS
    outs = []
    for c in cases:
        runs: list[Outcome] = []
        for k in range(max(1, repeat)):
            d = work / c.id / f"repeat-{k + 1:02d}"
            d.mkdir(parents=True, exist_ok=False)
            try:
                o = runners[c.kind](c, store, d)
            except Exception as e:                                       # noqa: BLE001
                o = Outcome(c.id, "INVALID", None, {}, f"{type(e).__name__}: {e}")
            runs.append(o)
        bad = next((r for r in runs if r.result in ("INVALID", "NOT_RUN")), None)
        o = runs[0]
        if bad is not None:
            o = bad
            if any(r.result != bad.result for r in runs):
                o.note = f"{bad.note}(各次结果不同:{[r.result or 'ok' for r in runs]})"
        else:
            same = all(_same(c, o, r) for r in runs[1:])
            o.result = classify(o.ok, c.known_gap, invalid="" if same else "x")
            o.note = "重复运行不一致" if not same else (c.known_gap or "")
        contract = ("NOT_RUN" if c.contract else o.result)
        outs.append({**asdict(o), "case": asdict(c), "repeats": len(runs),
                     "contract_result": contract, "contract_note": c.contract or ""})
    where = check_imports(root) if root is not None else {}
    return {"imports": where, "outcomes": outs}


def _child(argv: Sequence[str]) -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--root", type=Path, required=True)
    a.add_argument("--real", type=Path, default=None)
    a.add_argument("--store", type=Path, required=True)
    a.add_argument("--work", type=Path, required=True)
    a.add_argument("--repeat", type=int, default=2)
    a.add_argument("--json-out", type=Path, required=True)
    o = a.parse_args(argv)
    cases = [*SYNTHETIC, *load_real(o.real)]
    res = run_cases(cases, root=o.root, store=o.store, work=o.work, repeat=o.repeat)
    o.json_out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


# ------------------------------------------------------------ 固定版本、记录环境

def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def export_rev(rev: str, dest: Path) -> dict[str, Any]:
    sha = _git("rev-parse", f"{rev}^{{commit}}")
    data = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", sha, "packages"],
                          capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")
    trees = {d: _git("rev-parse", f"{sha}:{d}") for d in SRC_DIRS}
    return {"rev": rev, "commit": sha, "describe": _git("describe", "--always", "--tags", sha),
            "trees": trees, "dirty": False}


def environment() -> dict[str, Any]:
    env: dict[str, Any] = {"python": sys.version.split()[0], "platform": platform.platform()}
    for mod in ("numpy", "scipy"):
        try:
            env[mod] = __import__(mod).__version__
        except Exception:                                                # noqa: BLE001
            env[mod] = None
    return env


def run(argv: Sequence[str]) -> int:
    a = argparse.ArgumentParser(prog="loc_baseline run")
    a.add_argument("--rev", required=True, help="被测提交(POC 部署版本或开发分支)")
    a.add_argument("--label", required=True)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--real", type=Path, default=REPO / "tools" / "loc_baseline_cases.json",
                   help="真实录包用例清单(git 里只放清单)")
    a.add_argument("--store", type=Path,
                   default=Path(os.environ.get("NEXWAR_BAG_STORE", "~/nexwar-bags")).expanduser())
    a.add_argument("--repeat", type=int, default=2)
    a.add_argument("--gate", choices=("diagnostic", "release", "none"), default="diagnostic")
    a.add_argument("--deployed-note", default="",
                   help="现场实际部署版本的依据(如证据包 VERSION);确认不了就写「未确认」")
    o = a.parse_args(argv)
    if o.out.exists():
        raise SystemExit(f"{o.out} 已存在:基线不覆盖")
    o.out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="locbl-") as tmp:
        root = Path(tmp) / "code"
        ver = export_rev(o.rev, root)
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(str(root / d) for d in SRC_DIRS),
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": str(Path(tmp) / "pyc")}
        env.pop("AMENT_PREFIX_PATH", None)
        t0 = time.time()
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "_child",
                            "--root", str(root), "--real", str(o.real), "--store", str(o.store),
                            "--work", str(o.out / "work"), "--repeat", str(o.repeat),
                            "--json-out", str(o.out / "child.json")],
                           env=env, capture_output=True, text=True)
        took = round(time.time() - t0, 1)
    meta = {"runner_version": RUNNER_VERSION, "label": o.label, "version": ver,
            "deployed_note": o.deployed_note, "environment": environment(),
            "runner_commit": _git("rev-parse", "HEAD"), "real_manifest": str(o.real),
            "real_manifest_sha256": _sha256(o.real) if o.real.exists() else None,
            "bag_store": str(o.store), "repeat": o.repeat, "took_s": took,
            "err_bad_m_provisional": ERR_BAD_M, "yaw_bad_rad_provisional": YAW_BAD_RAD,
            "child_rc": r.returncode, "child_stderr_tail": r.stderr[-2000:]}
    if r.returncode != 0 or not (o.out / "child.json").exists():
        meta["invalid"] = "被测代码里跑用例失败(见 child_stderr_tail)"
        res: dict[str, Any] = {"imports": {}, "outcomes": []}
    else:
        res = json.loads((o.out / "child.json").read_text())
    counts = {k: 0 for k in RESULTS}
    contract = {k: 0 for k in RESULTS}
    for x in res["outcomes"]:
        counts[x["result"]] += 1
        contract[x["contract_result"]] += 1
    why = meta.get("invalid") or gate(counts, o.gate)
    (o.out / "baseline.json").write_text(json.dumps(
        {**meta, **res, "counts": counts, "contract_counts": contract, "gate": o.gate,
         "gate_failed": why}, ensure_ascii=False, indent=1))
    print(json.dumps({"label": o.label, "commit": ver["commit"][:8], "counts": counts,
                      "gate": o.gate, "gate_failed": why}, ensure_ascii=False))
    return 1 if why else 0


# ------------------------------------------------------------ 报告

def _f(v: Any, nd: int = 1) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def report(argv: Sequence[str]) -> int:
    a = argparse.ArgumentParser(prog="loc_baseline report")
    a.add_argument("dirs", nargs="+", type=Path)
    a.add_argument("--out", type=Path, required=True)
    o = a.parse_args(argv)
    if o.out.exists():
        raise SystemExit(f"{o.out} 已存在:报告不覆盖,另起文件名")
    bls = [json.loads((d / "baseline.json").read_text()) for d in o.dirs]
    L = ["# 定位回放基线报告(runner v2)", "",
         "> 由 `tools/loc_baseline.py report` 生成。设计依据:`docs/定位架构-详细设计-V0.2.md`"
         "(V0.2.1)§11;评审:`docs/定位回放基线报告-评审意见.md`。v1 报告 "
         "`docs/定位回放基线报告.md` 原样保留(默认 MOLA 质量尺度、行数占比、取整后判)。",
         "> 基线记录**未改动系统**的行为:FAIL / XFAIL 是现状。XFAIL 不算通过,不放行安全门禁;"
         "NOT_RUN 不是通过也不是失败;没有独立真值的录包不进 FAR / FRR。"
         "**行为 PASS ≠ 契约通过**:契约层见 §3。", "",
         f"「错位」= 位置差 > {ERR_BAD_M} m 或朝向差 > {YAW_BAD_RAD} rad,**暂定**(正式容差待标定)。"
         "判据用原始数值,表里取整只为显示;时间按积分算(每个采样的判断持续到下一个)。", "",
         "## 1. 基线版本", "",
         "| 基线 | runner | 提交 | 被测模块来源核对 | 部署依据 | 环境 | 门禁 | 用时 |",
         "|---|---|---|---|---|---|---|---|"]
    for b in bls:
        v = b["version"]
        ok = f"通过({len(b.get('imports', {}))} 个模块)" if b.get("imports") else "**未通过**"
        e = b["environment"]
        g = f"{b['gate']}:" + (f"**失败**({b['gate_failed']})" if b.get("gate_failed") else "过")
        L.append(f"| {b['label']} | v{b.get('runner_version', 1)} | `{v['commit'][:8]}` | {ok} | "
                 f"{b.get('deployed_note') or '—'} | Python {e['python']}, numpy {e.get('numpy')}"
                 f" | {g} | {b['took_s']} s |")
    L += ["", "被测源码树哈希(git tree):", ""]
    for b in bls:
        trees = ", ".join(f"`{k.split('/')[1]}` {t[:10]}" for k, t in b["version"]["trees"].items())
        L.append(f"- {b['label']}:{trees}")
    L += ["", "## 2. 行为层结果", "", "| 基线 | " + " | ".join(RESULTS) + " |",
          "|---|" + "---|" * len(RESULTS)]
    for b in bls:
        L.append(f"| {b['label']} | " + " | ".join(str(b["counts"][k]) for k in RESULTS) + " |")
    L += ["", "## 3. 契约层结果(V0.2.1 机制)", "", "| 基线 | " + " | ".join(RESULTS) + " |",
          "|---|" + "---|" * len(RESULTS)]
    for b in bls:
        cc = b.get("contract_counts", {})
        L.append(f"| {b['label']} | " + " | ".join(str(cc.get(k, 0)) for k in RESULTS) + " |")
    L += ["", "契约层 NOT_RUN 的原因(现有系统没有这些机制,或要真机实测):", ""]
    reasons = sorted({x["contract_note"] for x in bls[0]["outcomes"] if x.get("contract_note")})
    L += [f"- {r}" for r in reasons]
    by = [{x["id"]: x for x in b["outcomes"]} for b in bls]
    ids = [x["id"] for x in bls[0]["outcomes"]]
    L += ["", "## 4. 逐条(行为层)", ""]
    L += ["| 用例 | 场景 | 对应 | 期望(V0.2.1) | " + " | ".join(b["label"] for b in bls) + " |",
          "|---|---|---|---|" + "---|" * len(bls)]
    for i in ids:
        c = by[0][i]["case"]
        cells = []
        for m in by:
            x = m.get(i)
            if x is None:
                cells.append("—")
                continue
            ob = x["observed"]
            bits = [f"**{x['result']}**"]
            if ob.get("truth") == "independent":
                bits.append(f"错位被信 {_f(ob['wrong_trust_duration_s'])} s"
                            f"({_f(ob['wrong_trust_events'], 0)} 段,最长 "
                            f"{_f(ob['longest_wrong_trust_s'])} s)")
                bits.append(f"被信时最大位置差 {_f(ob['max_position_error_while_trusted_m'], 2)} m")
            if ob.get("trusted_time_share_after_event") is not None:
                bits.append(f"事件后被信时间占比 {_f(ob['trusted_time_share_after_event'], 2)}")
            if ob.get("detection_latency_s") is not None:
                bits.append(f"事件后 {_f(ob['detection_latency_s'])} s 不再信")
            if ob.get("reaccepted_after_s") is not None:
                bits.append(f"{_f(ob['reaccepted_after_s'])} s 起未经重新验证又信")
            if ob.get("trusted_without_valid_pose"):
                bits.append(f"没有有效位姿却被信 {ob['trusted_without_valid_pose']} 次")
            if x["result"] in ("NOT_RUN", "INVALID") and x.get("note"):
                bits.append(x["note"][:90])
            cells.append("<br>".join(bits))
        L.append(f"| {i} | {c['title']} | {', '.join(c['tests'])} | {c['expect']} | "
                 + " | ".join(cells) + " |")
    L += ["", "## 5. 拒绝原因(事件之后代理说的「为什么不信」,前几条)", ""]
    for b in bls:
        L += [f"**{b['label']}**", ""]
        for x in b["outcomes"]:
            rs = x["observed"].get("reasons_after_event")
            if rs:
                L.append(f"- {x['id']}:" + ";".join(rs))
        L.append("")
    L += ["## 6. 已知缺陷(行为层 XFAIL 关联)", ""]
    L += [f"- {x['id']}:{x['case']['known_gap']}" for x in bls[0]["outcomes"]
          if x["case"].get("known_gap")]
    L += ["", "## 7. 必做但没跑的(NOT_RUN)", ""]
    for x in bls[0]["outcomes"]:
        if x["result"] == "NOT_RUN":
            L.append(f"- {x['id']} {x['case']['title']}:{x['note']}")
    L += ["", "## 8. 重复运行与数据", ""]
    for b in bls:
        L.append(f"- {b['label']}:每条跑 {b['repeat']} 次、各在独立目录;合成用例要求整条时间线摘要"
                 f"逐位一致,真实录包按容差比;清单 `{b['real_manifest']}`(sha256 "
                 f"{str(b.get('real_manifest_sha256'))[:12]}),录包库 `{b['bag_store']}`")
    nreal = sum(1 for x in bls[0]["outcomes"] if x["case"]["kind"] != "synthetic")
    ran = sum(1 for x in bls[0]["outcomes"]
              if x["case"]["kind"] != "synthetic" and x["result"] not in ("NOT_RUN",))
    L += ["", "## 9. 这份基线说明不了什么", "",
          f"- 真实录包 / 实验 A 用例登记 {nreal} 条,实际跑了 {ran} 条。"
          "没跑的就没有真实的 FAR / FRR、"
          "误差分布、各层拒绝原因。",
          "- 合成用例只喂「定位器输出 + 腿式里程」,不跑 Super-LIO;"
          "回答「给定这样的输出,系统信不信」,"
          "不回答「现场会不会出现这样的输出」,也不代表现场发生的概率。",
          "- 实验 B 不含 runtime 二维在线核对与站点派单(H1、H4 要另外回放并标注覆盖范围)。",
          "- 不证明物理停车、避障闭环;没有许可层,停车时延要真机实测。",
          "- 两份基线被测树哈希相同时结果相同是预期的,不代表改进。"]
    o.out.write_text("\n".join(L) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmds: dict[str, Callable[[Sequence[str]], int]] = {"run": run, "report": report,
                                                      "_child": _child}
    if not argv or argv[0] not in cmds:
        print(__doc__)
        return 2
    return cmds[argv[0]](argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
