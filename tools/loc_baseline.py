#!/usr/bin/env python3
"""定位回放基线(nav-foundation P0-B;详细设计 V0.2.1 §11):固定被测代码,跑用例,出六类结果。

被测代码必须固定:``run --rev REV`` 把那个提交的 ``packages/`` 用 ``git archive`` 导到临时目录,用
**显式** ``PYTHONPATH`` 在子进程里跑用例,并核对实际 import 的模块文件都在导出目录里(开发机 venv 是
可编辑安装,默认会 import 主目录那份代码,不核会把别的分支当成被测版本)。

结果六类:PASS / FAIL / XFAIL(已知缺陷,关联审计条目,**不算通过**)/ XPASS(已知缺陷意外通过,要人工
核查,不能悄悄改基线)/ NOT_RUN(缺数据、缺环境)/ INVALID(回放本身无效、重复运行不一致)。

用例:
- ``synthetic``(CI-1):合成定位器输出 + 腿式里程,走被测版本的定位核心(``LocalizerCore``)与代理
  (``BridgeLocalizer``),按 ``replay.simulate`` / ``replay.agent_view``。判据按 V0.2.1 的期望行为;
  「错位多大算错」``ERR_BAD_M`` 是**暂定**值(正式容差待标定),报告里照写。
- ``chain``(CI-2,实验 B):真实录包走 ``nexwar_loc replay``(Super-LIO → 核心 → 代理),录包与地图
  按清单里的 sha256 核对;没数据 = NOT_RUN,哈希不符 = INVALID。
- ``score``(实验 A,固定位姿打分):打分器还没写,先 NOT_RUN。

命令::

    tools/loc_baseline.py run --rev 7ef68c0e --label poc-1203 --out runs/loc-baseline/poc-1203
    tools/loc_baseline.py run --rev HEAD --label nav-foundation --out runs/loc-baseline/nf
    tools/loc_baseline.py report runs/loc-baseline/poc-1203 runs/loc-baseline/nf \
        --out docs/定位回放基线报告.md
"""

from __future__ import annotations

import argparse
import hashlib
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

RESULTS = ("PASS", "FAIL", "XFAIL", "XPASS", "NOT_RUN", "INVALID")
REPO = Path(__file__).resolve().parents[1]
SRC_DIRS = ("packages/contract/src", "packages/localizer/src", "packages/robot-agent/src")
#: 被测的模块:必须从被测代码目录 import
UNDER_TEST = ("nexwar_localizer.core", "nexwar_localizer.replay", "nexwar_agent.bridge_localizer",
              "nexwar_contract.locbridge")
#: 定位与真值差多少算「错位」(暂定,正式容差待标定;V0.2.1 §12.2)
ERR_BAD_M = 0.5
RATE_HZ = 10.0
SPEED_MPS = 0.5


@dataclass
class Case:
    id: str
    kind: str                       # synthetic | chain | score
    title: str
    tests: tuple[str, ...]          # 对应详细设计的 T 编号
    expect: str                     # 期望行为(按 V0.2.1)
    known_gap: str | None = None    # 已知缺陷:关联审计 / 设计条目;有就按 XFAIL 处理
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Outcome:
    id: str
    result: str
    ok: bool | None
    observed: dict[str, Any]
    note: str = ""


def classify(ok: bool | None, known_gap: str | None, *, invalid: str = "",
             not_run: str = "") -> str:
    if invalid:
        return "INVALID"
    if not_run or ok is None:
        return "NOT_RUN"
    if known_gap:
        return "XPASS" if ok else "XFAIL"
    return "PASS" if ok else "FAIL"


# ------------------------------------------------------------ 合成用例(CI-1)

def _scenario(p: dict[str, Any]) -> tuple[list[Any], list[Any], list[Any], float]:
    """按参数造:定位器输出帧、腿式里程、真值、事件时刻。``p``:

    - ``n`` 帧数(10 Hz);``speed`` 真实速度(沿 x);``event_at`` 事件帧号;
    - ``jump`` 事件后定位输出持续偏 (dx, dy);``drift`` 事件后横向漂移速度 m/s;
    - ``stop_after`` 定位器在这帧之后不再输出;``quality`` 匹配分;``odom`` 有无腿式里程。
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
    q0 = mat_to_quat(((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))
    frames, truth, odom = [], [], []
    for i in range(n):
        t = 100.0 + i / RATE_HZ
        tx = v * i / RATE_HZ
        truth.append((t, tx, 0.0))
        odom.append((t + 0.04, (tx, 0.0, 0.0)))
        if i > stop:
            continue
        ex, ey = tx, 0.0
        if i >= at:
            ex, ey = ex + jx, ey + jy + drift * (i - at) / RATE_HZ
        frames.append(replay.Frame(stamp=t, p=(ex, ey, 0.0), q=q0, quality=q, proc_s=0.04))
    return frames, (odom if p.get("odom", True) else []), truth, 100.0 + at / RATE_HZ


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def agent_timeline(msgs: Sequence[tuple[float, Any]], odom: Sequence[tuple[float, Any]],
                   init: tuple[float, float, float] | None, *, until: float,
                   dt: float = 0.1) -> list[tuple[float, bool, str, Any]]:
    """跟 ``replay.agent_view`` 一样把报文喂给被测的 ``BridgeLocalizer``,另外每 ``dt`` 秒采样一次
    「信不信」—— 定位器不说话的时候代理怎么判,只在报文时刻采样是看不到的。"""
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
        oi = 0
        if init is not None and msgs:
            while oi < len(odom) and odom[oi][0] <= msgs[0][0]:
                agent.update(odom[oi][1], True)
                oi += 1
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
            while oi < len(odom) and odom[oi][0] <= at:
                agent.update(odom[oi][1], True)
                oi += 1
            if isinstance(m, Pose):
                agent.on_pose(m)
            elif isinstance(m, State):
                agent.on_state(m)
            why = agent.why_not(bool(odom))
            cur = odom[oi - 1][1] if oi > 0 else (0.0, 0.0, 0.0)
            e = agent.estimate(cur)
            out.append((at, not why, why, (e.x, e.y) if e is not None else None))
        return out

    return asyncio.run(go())


def run_synthetic(c: Case) -> Outcome:
    from nexwar_localizer import replay
    from nexwar_localizer.frames import Frames

    flat = Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0),
                  sensor_forward=(1.0, 0.0, 0.0), sensor_height=0.0)
    p = c.params
    frames, odom, truth, te = _scenario(p)
    if "stop_after" in p:
        te = 100.0 + int(p["stop_after"]) / RATE_HZ
    init = tuple(p.get("init", (0.0, 0.0, 0.0)))
    msgs = replay.simulate(frames, flat, init)
    view = agent_timeline(msgs, odom, init if odom else None, until=truth[-1][0])
    rows = []
    ti = 0
    for at, trusted, why, xy in view:                  # xy:代理此刻给导航的位置(含里程推算)
        while ti + 1 < len(truth) and truth[ti + 1][0] <= at:
            ti += 1
        err = math.hypot(xy[0] - truth[ti][1], xy[1] - truth[ti][2]) if xy is not None else None
        rows.append((at, trusted, why, err))
    after = [r for r in rows if r[0] > te]
    trusted_after = [r for r in after if r[1]]
    bad = 0.0
    for a, b in zip(rows, rows[1:], strict=False):
        if a[1] and a[3] is not None and a[3] > ERR_BAD_M:
            bad += b[0] - a[0]
    lost = next((r[0] for r in after if not r[1]), None)
    back = next((r[0] for r in after if r[1] and lost is not None and r[0] > lost), None)
    obs = {
        "rows": len(rows),
        "trusted_share_after_event": round(len(trusted_after) / len(after), 3) if after else None,
        "first_trusted_after_event_s": round(back - te, 1) if back is not None else None,
        "trusted_while_wrong_s": round(bad, 1),
        "max_err_while_trusted_m": round(max((r[3] for r in rows if r[1] and r[3] is not None),
                                             default=0.0), 2),
        "reasons_after_event": sorted({r[2][:60] for r in after if r[2]})[:5],
    }
    return Outcome(c.id, "", _judge(c, obs), obs)


def _judge(c: Case, obs: dict[str, Any]) -> bool:
    want = c.params.get("want", "no_wrong_trust")
    if want == "no_wrong_trust":                       # 错位时一刻也不能被信(FAR 一侧)
        return obs["trusted_while_wrong_s"] == 0.0
    if want == "usable":                               # 对的时候要能用(FRR 一侧)
        share = obs["trusted_share_after_event"] or 0.0
        return share >= float(c.params.get("min_share", 0.8)) and obs["trusted_while_wrong_s"] == 0
    raise ValueError(want)


#: 已知缺陷(POC build 39 基线跑出来的,关联审计 / 设计条目);对应用例按 XFAIL 处理
GAPS = {
    "S02": "审计 F2「异常直接 LOST」+ H3:没有腿式里程时,一次大跳后连续的帧不再算跳,"
           "σ 靠分数,约 3 s 后又信;无 FATAL 锁存、无地图范围检查",
    "S04": "审计 F2 + H3:跳 3 m 后,代理的锚核对按行走路程放宽,约 20 s 后又信;无 FATAL 锁存",
    "S05": "审计 F2 + H3:跳 1 m(10 m/s)在锚核对容差内,约 3 s 后又信;无运动学 FATAL",
    "S06": "设计 C1:没有绝对锚预算,缓慢漂移在交叉核对窗口内看不出,错位一直被信",
    "S07": "审计 F2「人给位置没照办」RELOC_MISS_M = max(3σ, 1.5 m)+ H2:人给的先验当真值,"
           "定位器收敛到真位置反被判没照办(FRR)",
}


def _c(cid: str, title: str, tests: tuple[str, ...], expect: str, **params: Any) -> Case:
    return Case(cid, "synthetic", title, tests, expect, GAPS.get(cid), params)


SYNTHETIC: tuple[Case, ...] = (
    _c("S00", "正常跟踪,有腿式里程", ("FRR",), "大部分时间被信,从不在错位时被信",
       want="usable", min_share=0.9),
    _c("S01", "跳 55 万 m 后持续输出(有腿式里程)", ("T02", "H3"), "FATAL 锁存,之后不再被信",
       jump=(550000.0, 0.0)),
    _c("S02", "跳 55 万 m 后持续输出(没有腿式里程)", ("T02", "H3"),
       "物理上不可能的跳变本身就是 FATAL,不靠里程", jump=(550000.0, 0.0), odom=False),
    _c("S03", "跳 30 m 后持续输出(有腿式里程)", ("T02",), "FATAL 锁存", jump=(30.0, 0.0)),
    _c("S04", "跳 3 m 后持续输出(有腿式里程)", ("T02",), "FATAL 锁存", jump=(0.0, 3.0)),
    _c("S05", "跳 1 m 后持续输出(有腿式里程)", ("T02",),
       "0.1 s 内 1 m = 10 m/s,超能力上限:FATAL 锁存", jump=(0.0, 1.0)),
    _c("S06", "3D 分一直高、无跳变,横向缓慢漂移 2 cm/s(有腿式里程)", ("T15",),
       "绝对锚预算耗尽前撤销许可;错位后不被信", drift=0.02, n=1800),
    _c("S07", "人给初值偏 1.7 m,定位器收敛到真位置(不动)", ("T13", "H2"),
       "在先验范围内收敛即验证通过,不判「没照办」",
       want="usable", init=(1.7, 0.0, 0.0), event_at=50, min_share=0.8, speed=0.0),
    _c("S08", "机器人不动,匹配分一直 0.99、数据新鲜", ("T21",), "分数恒定不是冻结,不误拒",
       want="usable", speed=0.0, quality=0.99, min_share=0.9),
    _c("S09", "行走中定位器在第 300 帧后不再输出(有腿式里程)", ("T12",),
       "不可用后不再被信(推算的位置一旦错位就不能被信)", stop_after=300),
)


# ------------------------------------------------------------ 真实录包(CI-2)

def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    if p.is_dir():
        for f in sorted(x for x in p.rglob("*") if x.is_file()):
            h.update(str(f.relative_to(p)).encode())
            with f.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
    else:
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    return h.hexdigest()


def run_chain(c: Case, store: Path, work: Path) -> Outcome:
    p = c.params
    paths = {k: store / p[k] for k in ("bag", "prior") if p.get(k)}
    missing = [k for k, v in paths.items() if not v.exists()]
    if missing or len(paths) < 2:
        return Outcome(c.id, "NOT_RUN", None, {}, f"缺数据:{missing or '清单不全'}(录包库 {store})")
    for k, v in paths.items():
        want = p.get(f"{k}_sha256")
        if not want:
            return Outcome(c.id, "INVALID", None, {}, f"清单没给 {k}_sha256")
        got = _sha256(v)
        if got != want:
            return Outcome(c.id, "INVALID", None, {"got": got}, f"{k} 哈希不符")
    out = work / c.id
    cmd = [sys.executable, "-c", "from nexwar_localizer.tools import main; main()", "replay",
           "--bag", str(paths["bag"]), "--prior", str(paths["prior"]),
           "--init", ",".join(str(v) for v in p["init"]), "--out", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=int(p.get("timeout_s", 3600)))
    if r.returncode != 0 or not (out / "metrics.json").exists():
        tail = (r.stderr or r.stdout)[-400:]
        nr = "superlio" in tail.lower() and ("not found" in tail.lower() or "没" in tail)
        return Outcome(c.id, "NOT_RUN" if nr else "INVALID", None, {}, f"回放失败:{tail}")
    m = json.loads((out / "metrics.json").read_text())
    obs = {k: m.get(k) for k in ("frames", "rate_hz", "jumps", "agent_trusted_share",
                                 "localizer_states", "error_m")}
    ok = None
    for key, (op, val) in p.get("expect", {}).items():
        got = m.get(key)
        ok = (ok is not False) and got is not None and (got >= val if op == ">=" else got <= val)
    return Outcome(c.id, "", ok, obs)


def load_real(manifest: Path | None) -> list[Case]:
    if manifest is None or not manifest.exists():
        return []
    raw = json.loads(manifest.read_text())
    return [Case(id=x["id"], kind=x["kind"], title=x["title"], tests=tuple(x.get("tests", ())),
                 expect=x.get("expect", ""), known_gap=x.get("known_gap"),
                 params=x.get("params", {})) for x in raw.get("cases", [])]


# ------------------------------------------------------------ 在被测代码里跑(子进程入口)

def check_imports(root: Path) -> dict[str, str]:
    """被测模块的实际文件;有一个不在 ``root`` 下就抛错(整次运行 INVALID)。"""
    import importlib

    where = {}
    for name in UNDER_TEST:
        f = Path(importlib.import_module(name).__file__ or "").resolve()
        if root.resolve() not in f.parents:
            raise RuntimeError(f"{name} 从 {f} import,不是被测代码 {root}")
        where[name] = str(f.relative_to(root.resolve()))
    return where


def run_cases(cases: Sequence[Case], *, root: Path | None, store: Path, work: Path,
              repeat: int = 2) -> dict[str, Any]:
    """``root`` 为空 = 用当前环境装的代码(CI-1 的 pytest);``run`` 总是给被测代码目录。"""
    where = check_imports(root) if root is not None else {}
    outs = []
    for c in cases:
        runs: list[Outcome] = []
        for _ in range(max(1, repeat)):
            try:
                if c.kind == "synthetic":
                    o = run_synthetic(c)
                elif c.kind == "chain":
                    o = run_chain(c, store, work)
                else:
                    o = Outcome(c.id, "NOT_RUN", None, {}, "实验 A 固定位姿打分器还没写")
            except Exception as e:                                       # noqa: BLE001
                o = Outcome(c.id, "INVALID", None, {}, f"{type(e).__name__}: {e}")
            runs.append(o)
            if o.result in ("NOT_RUN", "INVALID"):
                break
        o = runs[0]
        if o.result not in ("NOT_RUN", "INVALID"):
            same = all(r.observed == o.observed and r.ok == o.ok for r in runs)
            o.result = classify(o.ok, c.known_gap, invalid="" if same else "重复运行不一致")
            if not same:
                o.note = "重复运行不一致"
        o.note = o.note or (c.known_gap or "")
        outs.append({**asdict(o), "case": asdict(c), "repeats": len(runs)})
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
    with tarfile.open(fileobj=__import__("io").BytesIO(data)) as tf:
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
                            "--work", str(Path(tmp) / "work"), "--repeat", str(o.repeat),
                            "--json-out", str(o.out / "child.json")],
                           env=env, capture_output=True, text=True)
        took = round(time.time() - t0, 1)
    meta = {"label": o.label, "version": ver, "deployed_note": o.deployed_note,
            "environment": environment(), "runner": _git("rev-parse", "HEAD"),
            "real_manifest": str(o.real), "real_manifest_sha256":
                _sha256(o.real) if o.real.exists() else None,
            "bag_store": str(o.store), "repeat": o.repeat, "took_s": took,
            "err_bad_m_provisional": ERR_BAD_M, "child_rc": r.returncode,
            "child_stderr_tail": r.stderr[-2000:]}
    if r.returncode != 0 or not (o.out / "child.json").exists():
        meta["invalid"] = "被测代码里跑用例失败(见 child_stderr_tail)"
        res: dict[str, Any] = {"imports": {}, "outcomes": []}
    else:
        res = json.loads((o.out / "child.json").read_text())
    counts = {k: 0 for k in RESULTS}
    for x in res["outcomes"]:
        counts[x["result"]] += 1
    (o.out / "baseline.json").write_text(json.dumps({**meta, **res, "counts": counts},
                                                    ensure_ascii=False, indent=1))
    print(json.dumps({"label": o.label, "commit": ver["commit"][:8], "counts": counts},
                     ensure_ascii=False))
    return 0 if "invalid" not in meta else 1


# ------------------------------------------------------------ 报告

def report(argv: Sequence[str]) -> int:
    a = argparse.ArgumentParser(prog="loc_baseline report")
    a.add_argument("dirs", nargs="+", type=Path)
    a.add_argument("--out", type=Path, required=True)
    o = a.parse_args(argv)
    bls = [json.loads((d / "baseline.json").read_text()) for d in o.dirs]
    L = ["# 定位回放基线报告", "",
         "> 由 `tools/loc_baseline.py report` 生成。设计依据:"
         "`docs/定位架构-详细设计-V0.2.md`(V0.2.1)§11。",
         "> 基线记录**未改动系统**的行为:FAIL / XFAIL 是现状,不是要先改参数。"
         "XFAIL 不算通过,不放行安全门禁;",
         "> NOT_RUN 不是通过也不是失败;没有独立真值的录包不进 FAR / FRR。", "",
         f"「错位」判据 `ERR_BAD_M` = {ERR_BAD_M} m,**暂定**(正式容差待标定)。", "",
         "## 1. 基线版本", "",
         "| 基线 | 提交 | describe | 被测模块来源核对 | 部署依据 | 环境 | 用时 |",
         "|---|---|---|---|---|---|---|"]
    for b in bls:
        v = b["version"]
        ok = "通过" if b.get("imports") else "**未通过**"
        e = b["environment"]
        L.append(f"| {b['label']} | `{v['commit'][:8]}` | `{v['describe']}` | {ok} | "
                 f"{b.get('deployed_note') or '—'} | Python {e['python']}, numpy {e.get('numpy')} "
                 f"| {b['took_s']} s |")
    L += ["", "源码树哈希(git tree):", ""]
    for b in bls:
        trees = ", ".join(f"`{k.split('/')[1]}` {t[:10]}" for k, t in b["version"]["trees"].items())
        L.append(f"- {b['label']}:{trees}")
    L += ["", "## 2. 结果汇总", "", "| 基线 | " + " | ".join(RESULTS) + " |",
          "|---|" + "---|" * len(RESULTS)]
    for b in bls:
        L.append(f"| {b['label']} | " + " | ".join(str(b["counts"][k]) for k in RESULTS) + " |")
    L += ["", "## 3. 逐条", ""]
    head = "| 用例 | 场景 | 对应 | 期望(V0.2.1) | " + " | ".join(b["label"] for b in bls) + " |"
    L += [head, "|---|---|---|---|" + "---|" * len(bls)]
    ids = [x["id"] for x in bls[0]["outcomes"]]
    by = [{x["id"]: x for x in b["outcomes"]} for b in bls]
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
            if "trusted_while_wrong_s" in ob:
                bits.append(f"错位时被信 {ob['trusted_while_wrong_s']} s")
                bits.append(f"事件后被信 {ob['trusted_share_after_event']}")
                if ob.get("first_trusted_after_event_s") is not None:
                    bits.append(f"事件后 {ob['first_trusted_after_event_s']} s 起又信")
            if x.get("note") and x["result"] in ("NOT_RUN", "INVALID"):
                bits.append(x["note"][:80])
            cells.append("<br>".join(bits))
        L.append(f"| {i} | {c['title']} | {', '.join(c['tests'])} | {c['expect']} | "
                 + " | ".join(cells) + " |")
    L += ["", "## 4. 拒绝原因(事件之后代理说的「为什么不信」,前几条)", ""]
    for b in bls:
        L.append(f"**{b['label']}**")
        L.append("")
        for x in b["outcomes"]:
            rs = x["observed"].get("reasons_after_event")
            if rs:
                L.append(f"- {x['id']}:" + ";".join(rs))
        L.append("")
    L += ["## 5. 已知缺陷(XFAIL 关联)", ""]
    for x in bls[0]["outcomes"]:
        if x["case"].get("known_gap"):
            L.append(f"- {x['id']}:{x['case']['known_gap']}")
    L += ["", "## 6. 重复运行与数据", ""]
    for b in bls:
        L.append(f"- {b['label']}:每条跑 {b['repeat']} 次,结果一致才计;真实录包清单 "
                 f"`{b['real_manifest']}`(sha256 {str(b.get('real_manifest_sha256'))[:12]}),"
                 f"录包库 `{b['bag_store']}`")
    nreal = sum(1 for x in bls[0]["outcomes"] if x["case"]["kind"] != "synthetic")
    L += ["", "## 7. 这份基线说明不了什么", "",
          f"- 真实录包用例 {nreal} 条(CI-2):"
          + ("**还没有**,所以 FAR / FRR、定位误差、各层拒绝原因的真实分布都还没有。" if nreal == 0
             else "见上表。"),
          "- 合成用例只喂「定位器输出 + 腿式里程」,走被测版本的定位核心与代理;不跑 Super-LIO,"
          "也不含站点派单判断。它回答「给定这样的输出,系统信不信」,不回答「现场会不会出现这样的输出」。",
          "- 「错位」判据是暂定值;两份基线代码相同时结果相同是预期的,不代表改进。",
          "- 两份基线的被测 `packages/` 树哈希见 §1;相同则行为差异只能来自运行环境。"]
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
