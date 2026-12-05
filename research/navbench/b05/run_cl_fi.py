# run_cl_fi.py = run_cl.py + --fault (R-B09 closed-loop fault injection, stage 4). Kept separate because run_cl.py is
# loaded by running batches. Research only (L2 sim).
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

import argparse, asyncio, json, math, os, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent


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
    ap.add_argument("--policy", choices=("legacy", "strict", "sealed"), required=True)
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
    ap.add_argument("--rec-events", action="store_true", help="R-REC: summarize recovery events per run into extra.rec")
    ap.add_argument("--fault", default="", help="R-B09 fault spec (fi/fi_inject.py), e.g. nav2kill_ctl@3 stall:2@3 crash@3")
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
    for k, v in patches.items():
        code = code.replace(k, v)
    nb = types.ModuleType("navbench")
    nb.__file__ = str(nb_path)
    sys.modules["navbench"] = nb
    exec(compile(code, str(nb_path), "exec"), nb.__dict__)
    import test_obstacle_avoid as toa
    import nexwar_agent.obstacles as obs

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
        for _ in range(int(round(stand["s"] / 0.1))):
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

    if a.rec_events:                  # R-REC: recovery actions per run from the agent's own events (observe only)
        REC = {"rig": None}
        o_start_rec = toa.台子.start

        async def start_rec(self, *args, **kw):
            REC["rig"] = self
            return await o_start_rec(self, *args, **kw)
        toa.台子.start = start_rec
        o_backend_rec = nb.BACKENDS[a.backend]

        async def run_rec(sc, d, seed):
            REC["rig"] = None
            res = await o_backend_rec(sc, d, seed)
            rig = REC["rig"]
            if rig is not None:
                from collections import Counter
                ev = rig.events
                steps = [p for k, p in ev if k == "recovery_step"]
                acts = [s_.get("action") for s_ in steps]
                rep = sum(1 for x_, y_ in zip(steps, steps[1:]) if x_.get("action") == y_.get("action")
                          and math.hypot(x_.get("x", 0) - y_.get("x", 0), x_.get("y", 0) - y_.get("y", 0)) < 0.3)
                res.extra["rec"] = {
                    "event_kinds": dict(Counter(k for k, _ in ev)),
                    "steps": len(steps), "actions": dict(Counter(acts)),
                    "steps_ok": sum(1 for s_ in steps if s_.get("ok") is True),
                    "steps_failed": sum(1 for s_ in steps if s_.get("ok") is False),
                    "repeat_same_action_same_place": rep,
                    "recovery_took_s": round(sum(float(s_.get("took_s") or 0) for s_ in steps), 1),
                    "max_level": max((int(s_.get("level") or 0) for s_ in steps), default=0),
                    "uturns": sum(1 for k, _ in ev if k == "nav_uturn"),
                    "fallbacks": sum(1 for k, _ in ev if k == "nav_fallback"),
                    "reasons": [str(s_.get("reason", ""))[:80] for s_ in steps][:12]}
            return res
        nb.BACKENDS[a.backend] = run_rec

    if a.fault:                       # R-B09: inject at goal-relative sim time; begin when the goal is sent
        sys.path.insert(0, str(HERE.parent / "fi"))
        import fi_inject as FI
        FI.install(nb, toa, a.fault)
        o_start_fi = toa.台子.start

        async def start_fi(self, *args, **kw):
            r = await o_start_fi(self, *args, **kw)
            o_goto = self.nav.goto

            async def goto(*ga, **gk):
                out = await o_goto(*ga, **gk)
                FI.begin(self, self.c.ms)
                return out
            self.nav.goto = goto
            return r
        toa.台子.start = start_fi
        o_backend = nb.BACKENDS[a.backend]

        async def run_fi(sc, d, seed):
            res = await o_backend(sc, d, seed)
            # the run loop stops at the terminal status (e.g. FAILED in the same tick as a Nav2 disconnect) -> keep the
            # sim going (agent still alive unless crash) until the robot is still, max 5 s, so the stop is measured
            st = FI.FI.get("state") or {}
            rig = st.get("rig")
            if rig is not None and st.get("fired") and st.get("t_stop") is None:
                for _ in range(50):
                    await rig.一拍(0.1)
                    if st.get("t_stop") is not None:
                        break
                st["post_run_ticks"] = True
                res.crashed = res.crashed or rig.crashed
            FI.end(res, nb)
            return res
        nb.BACKENDS[a.backend] = run_fi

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
    out["fault"] = a.fault
    out["rec_events"] = a.rec_events
    Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    if a.metrics:
        import gzip
        with gzip.open(str(Path(a.json).with_suffix(".ticks.json.gz")), "wt", encoding="utf-8") as f:
            json.dump(ticks_out, f, ensure_ascii=False, default=str)


if __name__ == "__main__":
    main()
