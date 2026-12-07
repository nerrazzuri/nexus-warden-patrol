#!/usr/bin/env python3
"""D78:D62(冻结 ``6cf1b871``)逐拍计算剖析 + 同条件消融入口。**只观察**:被测代码一行不改。

外面再套一层 ``tools/d62_bench_run.py``(它原样调研究线 ``r55_run.py`` → ``b05/run_cl_dev.py``),
给这些函数包上计时(``perf_counter`` 墙钟 + ``thread_time`` 本线程 CPU),逐次记原始数据:

| 名字 | 是什么 |
|---|---|
| ``step`` | 代理导航后端一拍(``Nav2NavBackend.step``,含它等的东西) |
| ``sweep`` | 扫掠验证器一次检查(``GridSweepValidator.check``) |
| ``classify`` | 每拍扫掠的来源构造(``option2.classifier``) |
| ``lookup`` | 来源里实时障碍记忆的查询(``view.lookup``),另记点数 |
| ``cmd_why`` / ``on_ack`` | 授权核对 / 执行端回执核对 |
| ``candidate`` | 后台候选重规划(异步,墙钟) |
| ``recheck`` | 路线重查 |

另外每 50 拍采一次:本单元 cgroup CPU(``cpu.stat``)、内存(``memory.current``)、PSI(``/proc/pressure``)、
仿真时间 / 墙钟(仿真速度比);每拍记实际发出去的速度和当时用的控制器(``FollowPath`` /
``FollowTight``)和限速。Nav2 每拍响应等待、漏拍(``late_ticks``)由 ``--metrics`` 记在结果里。

消融入口(研究用,台架条件,**不是**生产配置):

- ``--ctrl FollowPath|FollowTight``:D62 照路走用的控制器(改的是内存里的模块常量
  ``D62_CONTROLLER``,记进输出;没给 = 被测代码自己的默认);
- ``--speed V``:限速(包 ``set_speed``,把请求的值换成 V,原值和实际值都记)。

用法(其余参数原样传给 d62_bench_run):
  NAVBENCH_DOMAIN=<域> NEXWAR_D62_OPTION2=1 NEXWAR_D62_UNKNOWN=guard \\
  python tools/d78_profile_run.py --prof-out <dir> [--ctrl X] [--speed V] [--cprofile] \\
      --src <冻结工作树> --policy legacy --params <冻结工作树>/deploy/nav2/params.yaml --metrics \\
      -n 1 --seed 2000 --only roadnet_L --extra <冻结工作树>/tools/d61_scenarios.json --json <dir>/cl.json
"""
from __future__ import annotations

import atexit
import functools
import json
import os
import runpy
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _pop(argv: list[str], flag: str, has_val: bool = True) -> str | bool | None:
    if flag not in argv:
        return None
    i = argv.index(flag)
    if not has_val:
        del argv[i]
        return True
    v = argv[i + 1]
    del argv[i:i + 2]
    return v


argv = sys.argv[1:]
prof_out = Path(str(_pop(argv, "--prof-out"))).resolve()
ctrl = _pop(argv, "--ctrl")
speed = _pop(argv, "--speed")
use_cprofile = bool(_pop(argv, "--cprofile", has_val=False))
src = Path(argv[argv.index("--src") + 1]).resolve()
prof_out.mkdir(parents=True, exist_ok=True)
for p in ("packages/robot-agent/src", "packages/contract/src", "packages/localizer/src", "src"):
    sys.path.insert(0, str(src / p))

from nexwar_agent import option2 as O2  # noqa: E402
from nexwar_agent import sweep as SW  # noqa: E402
from nexwar_agent.bridges import nav2_nav as N  # noqa: E402

RAW: dict[str, list[tuple[float, float]]] = {}
EXTRA: dict[str, list] = {"lookup_pts": [], "samples": [], "cmds": [], "speed_req": []}
META = {"src": str(src), "ctrl_override": ctrl, "speed_override": speed,
        "ctrl_default": getattr(N, "D62_CONTROLLER", None), "cprofile": use_cprofile,
        "env": {k: v for k, v in os.environ.items() if k.startswith(("NEXWAR_D62", "NAVBENCH"))},
        "argv": argv, "t0_wall": time.time()}
if ctrl:
    N.D62_CONTROLLER = str(ctrl)


def timed(name: str, f):
    @functools.wraps(f)
    def w(*a, **kw):
        t0, c0 = time.perf_counter(), time.thread_time()
        try:
            return f(*a, **kw)
        finally:
            RAW.setdefault(name, []).append((time.perf_counter() - t0, time.thread_time() - c0))
    return w


def atimed(name: str, f):
    @functools.wraps(f)
    async def w(*a, **kw):
        t0, c0 = time.perf_counter(), time.process_time()
        try:
            return await f(*a, **kw)
        finally:
            RAW.setdefault(name, []).append((time.perf_counter() - t0, time.process_time() - c0))
    return w


SW.GridSweepValidator.check = timed("sweep", SW.GridSweepValidator.check)
O2.Option2.cmd_why = timed("cmd_why", O2.Option2.cmd_why)
O2.Option2.on_ack = timed("on_ack", O2.Option2.on_ack)
_cls = O2.classifier
_patched_views: set[type] = set()


def classifier(base, view, here, odom_now):
    if view is not None and type(view) not in _patched_views and hasattr(view, "lookup"):
        lk = type(view).lookup

        def lookup(self, pts, *a, **kw):
            EXTRA["lookup_pts"].append(len(pts))
            return lk(self, pts, *a, **kw)
        type(view).lookup = timed("lookup", lookup)
        _patched_views.add(type(view))
    return _cls(base, view, here, odom_now)


O2.classifier = timed("classify", classifier)
N.option2_mod.classifier = O2.classifier
N.Nav2NavBackend._o2_candidate = atimed("candidate", N.Nav2NavBackend._o2_candidate)
if hasattr(N.Nav2NavBackend, "_recheck_route_now"):
    N.Nav2NavBackend._recheck_route_now = atimed("recheck", N.Nav2NavBackend._recheck_route_now)

_cg = Path("/sys/fs/cgroup") / open("/proc/self/cgroup").read().strip().split("::")[-1].lstrip("/")


def _read(p: Path) -> str:
    try:
        return p.read_text()
    except OSError:
        return ""


def _sample(nav, k: int) -> None:
    cpu = {ln.split()[0]: int(ln.split()[1]) for ln in _read(_cg / "cpu.stat").splitlines() if ln}
    EXTRA["samples"].append({
        "k": k, "wall": time.monotonic(), "sim_s": nav._secs() if hasattr(nav, "_secs") else None,
        "cg_cpu_us": cpu.get("usage_usec"), "cg_mem": _read(_cg / "memory.current").strip() or None,
        "psi_cpu": _read(Path("/proc/pressure/cpu")).split("\n")[0],
        "psi_mem": _read(Path("/proc/pressure/memory")).split("\n")[0],
        "proc_cpu_s": time.process_time()})


_step = N.Nav2NavBackend.step
_k = {"n": 0}


async def step(self, dt_s):
    t0, c0 = time.perf_counter(), time.process_time()
    try:
        return await _step(self, dt_s)
    finally:
        RAW.setdefault("step", []).append((time.perf_counter() - t0, time.process_time() - c0))
        _k["n"] += 1
        if _k["n"] % 50 == 1:
            _sample(self, _k["n"])


N.Nav2NavBackend.step = step
_send = N.Nav2NavBackend._send


async def send(self, vx, wz, dt):
    EXTRA["cmds"].append((round(time.monotonic(), 3), round(float(vx), 3), round(float(wz), 3),
                          getattr(N, "D62_CONTROLLER", None), getattr(self, "_speed", None)))
    return await _send(self, vx, wz, dt)


N.Nav2NavBackend._send = send
if speed is not None:
    _ss = N.Nav2NavBackend.set_speed

    async def set_speed(self, v, *a, **kw):
        EXTRA["speed_req"].append([v, float(speed)])
        return await _ss(self, float(speed), *a, **kw)
    N.Nav2NavBackend.set_speed = set_speed

_prof = None
if use_cprofile:
    import cProfile
    _prof = cProfile.Profile()
    _prof.enable()


def _pct(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    s = sorted(xs)
    q = lambda p: round(s[min(len(s) - 1, int(p * len(s)))] * 1000, 3)  # noqa: E731
    return {"n": len(s), "p50_ms": q(.5), "p95_ms": q(.95), "p99_ms": q(.99),
            "max_ms": round(s[-1] * 1000, 3), "sum_s": round(sum(s), 3)}


def _dump() -> None:
    if _prof is not None:
        _prof.disable()
        import io
        import pstats
        _prof.dump_stats(str(prof_out / "cprofile.pstats"))
        b = io.StringIO()
        pstats.Stats(_prof, stream=b).sort_stats("tottime").print_stats(40)
        (prof_out / "cprofile_top.txt").write_text(b.getvalue())
    META["t1_wall"] = time.time()
    summ = {k: {"wall": _pct([w for w, _ in v]), "cpu": _pct([c for _, c in v])}
            for k, v in RAW.items()}
    lp = EXTRA["lookup_pts"]
    summ["lookup_pts"] = {"n": len(lp), "mean": round(sum(lp) / len(lp), 1) if lp else None,
                          "max": max(lp, default=None)}
    sm = EXTRA["samples"]
    if len(sm) >= 2 and sm[0]["sim_s"] is not None:
        summ["sim_per_wall"] = round((sm[-1]["sim_s"] - sm[0]["sim_s"])
                                     / max(1e-9, sm[-1]["wall"] - sm[0]["wall"]), 3)
    (prof_out / "profile_summary.json").write_text(json.dumps({"meta": META, "summary": summ},
                                                              ensure_ascii=False, indent=1))
    (prof_out / "profile_raw.json").write_text(json.dumps(
        {"raw": {k: [[round(w, 6), round(c, 6)] for w, c in v] for k, v in RAW.items()},
         **EXTRA}, ensure_ascii=False))


atexit.register(_dump)
sys.argv = [str(src / "tools" / "d62_bench_run.py")] + argv      # 冻结版本自己的包装
runpy.run_path(sys.argv[0], run_name="__main__")
