#!/usr/bin/env python3
"""E-B05-CL-01: closed-loop local planning / avoidance on the repo's own bench (``tools/navbench.py``,
backend ``nav2``: production Nav2 params + production agent bridge/guard/route_check + the pytest
world with the measured C40221 lidar cones), run per guard band policy.

Research-only additions (nothing here is production code):
- ``--policy``: the bench's ``ObstacleView`` is created with this band policy (the bench default is
  ``sealed``; the field default is ``legacy``).
- ``--src``: import the agent code (and the bench) from this checkout -- e.g. the SF9 fix worktree.
- extra scenarios (``scenarios_extra.json``) and ``stand_s`` (robot stands still before the goal).
"""
from __future__ import annotations

import argparse, asyncio, json, os, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: R-SF research mover model, appended to the bench code with --movers2 (see --movers2 help).
MOVER_FN = """

def _mover_update(t, movers, now, tick):
    paused = t.__dict__.setdefault("_mv_paused", {})
    for i, m in enumerate(movers):
        name = f"mover{i}"
        p = paused.get(i, 0.0)
        if m["t0"] <= now and now - p <= m["t1"]:
            dt = now - m["t0"] - p
            rect = _shift(m["rect"], m["v"][0] * dt, m["v"][1] * dt)
            if m.get("yield_m") and name in t.world.dyn and _mv_near(t, rect, float(m["yield_m"])):
                paused[i] = p + tick                       # yields: stays where it is this tick
                continue
            t.world.dyn[name] = rect
        elif m.get("hold") and now > m["t0"]:
            span = m["t1"] - m["t0"]
            t.world.dyn[name] = _shift(m["rect"], m["v"][0] * span, m["v"][1] * span)
        else:
            t.world.dyn.pop(name, None)


def _mv_near(t, rect, d):
    x0, y0, x1, y1 = rect
    c, s = math.cos(t.r.yaw), math.sin(t.r.yaw)
    hl, hw = 0.465, 0.24
    best = math.inf
    for k in range(11):
        u = -hl + 2 * hl * k / 10
        for v in (-hw, hw):
            px, py = t.r.x + c * u - s * v, t.r.y + s * u + c * v
            best = min(best, math.hypot(max(x0 - px, 0, px - x1), max(y0 - py, 0, py - y1)))
    for k in range(5):
        v = -hw + 2 * hw * k / 4
        for u in (-hl, hl):
            px, py = t.r.x + c * u - s * v, t.r.y + s * u + c * v
            best = min(best, math.hypot(max(x0 - px, 0, px - x1), max(y0 - py, 0, py - y1)))
    return best < d
"""


_LOCK = None


def _domain_lock():
    """One closed-loop run per ROS domain (12-05: two lanes ran the same fixed-domain script concurrently and their
    Nav2 stacks cross-talked). Exclusive flock on /dev/shm/navbench-domain-<id>.lock, held for the process lifetime;
    a second run on the same domain waits."""
    global _LOCK
    import fcntl
    dom = os.environ.get("NAVBENCH_DOMAIN", "77")
    _LOCK = open(f"/dev/shm/navbench-domain-{dom}.lock", "a+")
    try:
        fcntl.flock(_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"[run_cl] ROS domain {dom} busy (another run holds the lock); waiting", file=sys.stderr, flush=True)
        t0 = time.time()
        fcntl.flock(_LOCK, fcntl.LOCK_EX)
        print(f"[run_cl] got domain {dom} after {time.time() - t0:.0f} s", file=sys.stderr, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(HERE.parents[2]))
    ap.add_argument("--policy", choices=("legacy", "strict", "sealed", "watch"), required=True,
                    help="watch = research fourth band policy (research/navbench/b08/sf_policies.py)")
    ap.add_argument("--yield-ttc", type=float, default=0.0,
                    help="R-SF11 research: geometric mover-TTC yield on top of the guard (0 = off)")
    ap.add_argument("--movers2", action="store_true",
                    help="R-SF research movers: hold (stay at end), yield_m (pause near robot), t0 < 0 (move while the "
                         "robot stands before the goal). Without those keys positions are identical to the bench.")
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--seed", type=int, default=2000)
    ap.add_argument("--only", default="")
    ap.add_argument("--extra", default=str(HERE / "scenarios_extra.json"))
    ap.add_argument("--json", required=True)
    ap.add_argument("--params", default="", help="Nav2 params file instead of deploy/nav2/params.yaml (E-B05-CTRL)")
    ap.add_argument("--overlay", default="", help="extra install prefix (extracted deb) sourced only for Nav2")
    ap.add_argument("--set", action="append", default=[], metavar="MODULE:NAME=VALUE",
                    help="research-only in-memory override of a module constant (E-B07 ablations), recorded in output")
    ap.add_argument("--launch", default="", help="research launch file instead of deploy/nav2/nexwar_nav2.launch.py (E-B08-CM)")
    ap.add_argument("--backend", choices=("nav2", "planned"), default="nav2",
                    help="planned = Nexus Warden's own planned navigation (no Nav2); reviewed 12-05: list it separately")
    ap.add_argument("--no-guard", action="store_true",
                    help="research: agent guard always says ok (controller's own behaviour; NOT a safe config)")
    ap.add_argument("--pace", type=float, default=0.0,
                    help="research (stage 6 R65): cap the bench at PACE x real time (sim 0.1 s tick takes >= 0.1/PACE s "
                         "wall). 0 = off (default, unchanged behaviour). Recorded in output research.pace")
    ap.add_argument("--metrics", action="store_true",
                    help="R-METRIC: per-tick raw/sent/executed command log + independent geometric judge "
                         "(observe only; metrics.py); ticks saved next to --json as .ticks.json.gz")
    a = ap.parse_args()
    _domain_lock()
    src = Path(a.src).resolve()
    for p in ("packages/robot-agent/tests", "packages/robot-agent/src", "packages/contract/src",
              "packages/localizer/src", "packages/adapter-sim/src", "src", "tools"):
        sys.path.insert(0, str(src / p))
    import logging
    logging.disable(logging.WARNING)
    # tools/navbench.py of --src, loaded with one research-only patch: its crash / trace logging does
    # float() on every element of link.cmd[2:], which now carries a string (controller id), so the
    # first crash raised ValueError and aborted the whole bench. Patch recorded in the output.
    import types
    nb_path = src / "tools" / "navbench.py"
    code = nb_path.read_text(encoding="utf-8")
    bad = "[round(float(x), 3) for x in c[2:]]"
    good = "[round(float(x), 3) if isinstance(x, (int, float)) else x for x in c[2:]]"
    patches = {bad: good} if bad in code else {}
    if a.params:
        k = 'params = ROOT / "deploy" / "nav2" / "params.yaml"'
        assert k in code
        patches[k] = f'params = Path({str(Path(a.params).resolve())!r})'
    if a.overlay:
        k = 'src = "source /opt/ros/humble/setup.bash && exec "'
        assert k in code
        o = str(Path(a.overlay).resolve())
        patches[k] = ('src = "source /opt/ros/humble/setup.bash && export AMENT_PREFIX_PATH=' + o +
                      ':$AMENT_PREFIX_PATH LD_LIBRARY_PATH=' + o + '/lib:$LD_LIBRARY_PATH && exec "')
    # per-run Nav2 log next to the result (two benches on different ROS domains must not share runs/navbench/nav2.log)
    k = 'logs = ROOT / "runs" / "navbench"'
    if k in code:
        patches[k] = f'logs = Path({str((Path(a.json).resolve().parent / "nav2-logs"))!r})'
    if a.launch:
        k = 'f"ros2 launch {ROOT}/deploy/nav2/nexwar_nav2.launch.py "'
        assert k in code
        patches[k] = 'f"ros2 launch ' + str(Path(a.launch).resolve()) + ' "'
    # validity instrumentation (user 12-05: check control period / timeouts): count ticks where Nav2 did not deliver
    # this tick's velocity within the 0.3 s wall-clock wait (the bench then runs on a stale command).
    k = """                    for _ in range(60):
                        c = link.cmd
                        if c is not None and c[1] >= want:
                            break
                        await asyncio.sleep(0.005)
"""
    if k in code:
        patches[k] = k + """                    else:
                        res.extra["late_ticks"] = res.extra.get("late_ticks", 0) + 1
                    res.extra["active_ticks"] = res.extra.get("active_ticks", 0) + 1
"""
        if a.metrics:      # R-METRIC: Nav2 response wall time per tick (desktop; not Orin)
            patches[k] = ("                    _w0 = time.monotonic()\n" + patches[k] +
                          "                    res.extra.setdefault(\"nav2_wait_ms\", []).append("
                          "round((time.monotonic() - _w0) * 1000, 1))\n")
    if a.movers2:
        k = """            for i, m in enumerate(movers):
                name = f"mover{i}"
                if m["t0"] <= now <= m["t1"]:
                    dt = now - m["t0"]
                    t.world.dyn[name] = _shift(m["rect"], m["v"][0] * dt, m["v"][1] * dt)
                else:
                    t.world.dyn.pop(name, None)
"""
        assert k in code
        patches[k] = "            _mover_update(t, movers, now, tick)\n"
        code += MOVER_FN
    if a.pace > 0:      # stage-6 R65: same sim/wall ratio for every arm (R56 arms ran at 0.77 vs 1.79 x real time)
        k = "            await t.一拍(tick)\n"
        assert code.count(k) == 1
        patches[k] = (k + "            if k == 0:\n                _PACE_W0 = time.monotonic()\n"
                      f"            _pw = _PACE_W0 + (k + 1) * tick / {a.pace!r} - time.monotonic()\n"
                      "            if _pw > 0:\n                await asyncio.sleep(_pw)\n")
    for k, v in patches.items():
        code = code.replace(k, v)
    nb = types.ModuleType("navbench")
    nb.__file__ = str(nb_path)
    sys.modules["navbench"] = nb
    exec(compile(code, str(nb_path), "exec"), nb.__dict__)
    import test_obstacle_avoid as toa
    import nexwar_agent.obstacles as obs
    sys.path.insert(0, str(HERE.parent / "b08"))
    rig_now = {"t": None}
    _oi = toa.台子.__init__

    def _rig_init(self, *aa, **kw):
        _oi(self, *aa, **kw)
        rig_now["t"] = self
    toa.台子.__init__ = _rig_init
    yield_log = []
    if a.policy == "watch" or a.yield_ttc > 0:
        import sf_policies as SFP
        if a.policy == "watch":
            SFP.install_watch(obs)
        if a.yield_ttc > 0:
            import numpy as _np

            def _static():
                t = rig_now["t"]
                if t is None:
                    return None
                w = t.world
                occ = w.occ.copy()
                d = occ.copy()                       # dilate by one perception cell (0.1 m = 2 truth cells)
                for _ in range(2):
                    d[1:] |= d[:-1]; d[:-1] |= d[1:]; d[:, 1:] |= d[:, :-1]; d[:, :-1] |= d[:, 1:]
                res = 0.05

                def f(WX, WY):
                    r = _np.floor(WY / res).astype(int); k = _np.floor(WX / res).astype(int)
                    inb = (r >= 0) & (r < d.shape[0]) & (k >= 0) & (k < d.shape[1])
                    out = ~inb
                    out[inb] = d[r[inb], k[inb]]
                    return out
                return f
            SFP.install_yield(obs, a.yield_ttc, _static, log=yield_log)

    overrides = {}
    for spec in a.set:
        import ast
        import importlib
        modname, rest = spec.split(":", 1)
        name, val = rest.split("=", 1)
        mod = importlib.import_module(modname)
        assert hasattr(mod, name), spec
        overrides[spec] = {"was": repr(getattr(mod, name)), "now": val, "file": getattr(mod, "__file__", "")}
        setattr(mod, name, ast.literal_eval(val))

    if a.no_guard:
        # perception guard removed (route_check and _turn_hits_map, both map-wall checks, stay):
        # isolates what the Nav2 controller itself does with the obstacle layer. Research only.
        from nexwar_agent.obstacles import ObstacleGuard, Verdict
        ObstacleGuard.check = lambda self, *args, **kw: Verdict(True)

    orig_view = toa.ObstacleView

    def view(*args, **kw):
        kw.setdefault("band_policy", a.policy)
        return orig_view(*args, **kw)
    toa.ObstacleView = view

    stand = {"s": 0.0}
    orig_start = toa.台子.start

    async def start(self, *args, **kw):
        r = await orig_start(self, *args, **kw)
        ns = int(round(stand["s"] / 0.1))
        for j in range(ns):
            if a.movers2 and stand.get("movers"):
                nb._mover_update(self, stand["movers"], round((j - ns) * 0.1, 3), 0.1)
            await self.一拍(0.1)
        return r
    toa.台子.start = start

    base = json.load(open(nb.SCENARIOS))
    extra = json.load(open(a.extra))
    merged = {"defaults": base["defaults"], "scenarios": base["scenarios"] + extra["scenarios"]}
    tmp = Path(a.json).with_suffix(".scenarios.json")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(merged, ensure_ascii=False))
    nb.SCENARIOS = tmp
    nb.load.__defaults__ = (tmp,)          # load(path=SCENARIOS) bound its default at def time

    orig_run = nb.run_planned
    ticks_out = {}
    if a.metrics:
        sys.path.insert(0, str(HERE))
        import metrics as M
        M.install(toa)

    async def run(sc, defaults, seed, backend="planned"):
        stand["s"] = float(sc.get("stand_s", 0.0))
        stand["movers"] = sc.get("movers", [])
        if not a.metrics:
            return await orig_run(sc, defaults, seed, backend=backend)
        M.CUR["want"], M.CUR["rec"] = (sc, backend), None
        try:
            res = await orig_run(sc, defaults, seed, backend=backend)
        finally:
            M.CUR["want"] = None
        rec = M.CUR.pop("rec", None)
        M.CUR["rec"] = None
        if rec is not None:
            res.extra["m"] = rec.summary(res)
            ticks_out[f"{sc['name']}#{seed}"] = rec.ticks
        return res
    nb.run_planned = run
    nb.BACKENDS["nav2"] = lambda sc, d, seed: run(sc, d, seed, backend="nav2")
    # 12-05 stage 4: the planned backend was still bound to the ORIGINAL run_planned (BACKENDS dict built at import),
    # so stand_s (sf9 scenarios) and any wrapper were silently skipped for --backend planned. Fixed here.
    nb.BACKENDS["planned"] = lambda sc, d, seed: run(sc, d, seed, backend="planned")

    only = {s for s in a.only.split(",") if s} or None
    t0 = time.time()
    try:
        results = asyncio.run(nb.bench(a.backend, a.n, only, a.seed))
    finally:
        if a.backend == "nav2":
            nb._nav2_down()
    rows = nb.summarize(results)
    print(nb.table(rows, f"{a.backend} / band={a.policy} / src={src}"))
    from dataclasses import asdict
    out = {"backend": a.backend, "policy": a.policy, "src": str(src), "n": a.n, "seed": a.seed, "wall_s": round(time.time() - t0, 1),
           "modules": {"obstacles": obs.__file__, "navbench": nb.__file__,
                       "nav2_nav": getattr(sys.modules.get("nexwar_agent.bridges.nav2_nav"), "__file__", None)},
           "has_depart_rule": hasattr(obs, "DEPART_STILL_S"),
           "navbench_research_patches": patches,
           "params": a.params or "deploy/nav2/params.yaml", "overlay": a.overlay, "no_guard": a.no_guard, "overrides": overrides, "launch": a.launch or "deploy/nav2/nexwar_nav2.launch.py",
           "robot": nb.ROBOT, "rows": rows, "results": [asdict(r) for r in results]}
    out["metrics"] = a.metrics
    out["research"] = {"policy": a.policy, "yield_ttc": a.yield_ttc, "movers2": a.movers2, "pace": a.pace,
                       "yield_verdicts": len(yield_log),
                       "sf_stats": dict(sys.modules["sf_policies"].STATS) if "sf_policies" in sys.modules else None}
    Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    if a.metrics:
        import gzip
        with gzip.open(str(Path(a.json).with_suffix(".ticks.json.gz")), "wt", encoding="utf-8") as f:
            json.dump(ticks_out, f, ensure_ascii=False, default=str)


if __name__ == "__main__":
    main()
