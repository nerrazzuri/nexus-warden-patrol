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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(HERE.parents[2]))
    ap.add_argument("--policy", choices=("legacy", "strict", "sealed"), required=True)
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--seed", type=int, default=2000)
    ap.add_argument("--only", default="")
    ap.add_argument("--extra", default=str(HERE / "scenarios_extra.json"))
    ap.add_argument("--json", required=True)
    a = ap.parse_args()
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
    for k, v in patches.items():
        code = code.replace(k, v)
    nb = types.ModuleType("navbench")
    nb.__file__ = str(nb_path)
    sys.modules["navbench"] = nb
    exec(compile(code, str(nb_path), "exec"), nb.__dict__)
    import test_obstacle_avoid as toa
    import nexwar_agent.obstacles as obs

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

    async def run(sc, defaults, seed, backend="planned"):
        stand["s"] = float(sc.get("stand_s", 0.0))
        return await orig_run(sc, defaults, seed, backend=backend)
    nb.run_planned = run
    nb.BACKENDS["nav2"] = lambda sc, d, seed: run(sc, d, seed, backend="nav2")

    only = {s for s in a.only.split(",") if s} or None
    t0 = time.time()
    try:
        results = asyncio.run(nb.bench("nav2", a.n, only, a.seed))
    finally:
        nb._nav2_down()
    rows = nb.summarize(results)
    print(nb.table(rows, f"nav2 / band={a.policy} / src={src}"))
    from dataclasses import asdict
    out = {"policy": a.policy, "src": str(src), "n": a.n, "seed": a.seed, "wall_s": round(time.time() - t0, 1),
           "modules": {"obstacles": obs.__file__, "navbench": nb.__file__,
                       "nav2_nav": sys.modules["nexwar_agent.bridges.nav2_nav"].__file__},
           "has_depart_rule": hasattr(obs, "DEPART_STILL_S"),
           "navbench_research_patches": patches,
           "robot": nb.ROBOT, "rows": rows, "results": [asdict(r) for r in results]}
    Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
