#!/usr/bin/env python3
"""R64 step 3 (prereg p6-prereg.md addendum C): research-only IN-MEMORY fault injection around the FIXED D62 bench
wrapper (<src>/tools/d62_bench_run.py, run unchanged via runpy).  The fixed SHA's files are not modified.

R64_INJECT=<kind>  R64_INJECT_T=<s after the first agent tick>  R64_INJECT_LOG=<file>
kinds (all applied from T on, never undone):
  ack_session   every executor ack reports session 999            (wrong / stale session)
  ack_map       every executor ack reports a wrong map digest     (wrong map)
  ack_epoch     every executor ack reports a new process epoch    (executor restart)
  ack_drop      executor acks are dropped                         (handshake / grant timeout)
  no_verifier   the sweep validator's grid source returns None    (missing verifier)
Expected (written before running): from T + 0.6 s (grant TTL 0.4 s + 2 ticks) on, no Nav2-sourced (ctl / beh)
non-zero velocity is executed.  Agent-own motion (src agent) is counted separately (known gap, not excluded).
Evidence the injection took effect: a marker line per kind in R64_INJECT_LOG with the first tampered ack / call.
Usage: R64_INJECT=... python r64_inject.py --src <r64-c worktree> <d62_bench_run.py args...>
"""
import json, os, runpy, sys, time
from pathlib import Path

argv = sys.argv[1:]
src = Path(argv[argv.index("--src") + 1]).resolve()
for p in ("packages/robot-agent/tests", "packages/robot-agent/src", "packages/contract/src",
          "packages/localizer/src", "packages/adapter-sim/src", "src", "tools"):
    sys.path.insert(0, str(src / p))
from nexwar_agent.bridges import nav2_nav as N  # noqa: E402

KIND = os.environ["R64_INJECT"]
T_INJ = float(os.environ.get("R64_INJECT_T", "8"))
LOG = Path(os.environ["R64_INJECT_LOG"])
LOG.parent.mkdir(parents=True, exist_ok=True)
fh = LOG.open("a")
O2 = N.option2_mod.Option2
S = {"t0": None, "ticks": 0, "marked": set(), "n": 0}


def mark(ev, self, **kw):
    S["n"] += 1
    if ev not in S["marked"]:
        S["marked"].add(ev)
        fh.write(json.dumps({"inject": KIND, "ev": ev, "clock": round(self.clock(), 3), "rel_s": round(self.clock() - S["t0"], 3),
                             "agent_ticks": S["ticks"], "pose": S.get("pose"), "t_wall": round(time.time(), 3), **kw}) + "\n")
        fh.flush()


def active(self):
    return S["t0"] is not None and self.clock() - S["t0"] >= T_INJ


_tick = O2.on_tick
def on_tick(self, t_ms, pose, session):
    if S["t0"] is None:
        S["t0"] = self.clock()
        fh.write(json.dumps({"inject": KIND, "ev": "armed", "T": T_INJ, "clock0": round(S["t0"], 3), "t_wall": round(time.time(), 3)}) + "\n")
        fh.flush()
    S["ticks"] += 1
    if pose is not None:
        S["pose"] = [round(float(pose.x), 3), round(float(pose.y), 3), round(float(pose.yaw), 3)]
    if active(self) and KIND == "no_verifier" and not getattr(self, "_r64_nv", False):
        self._r64_nv = True                       # checked every agent tick: covers Nav2 (check_velocity) and agent-own paths
        sv = self.sweep
        if hasattr(sv, "grid"):
            sv.grid = lambda *a, **k: None
            mark("verifier_removed", self, attr="grid")
    return _tick(self, t_ms, pose, session)
O2.on_tick = on_tick

_ack = O2.on_ack
def on_ack(self, m, now_ms):
    if active(self) and KIND.startswith("ack_"):
        m = dict(m)
        if KIND == "ack_drop":
            mark("ack_dropped", self)
            return "R64 injected: ack dropped"
        if KIND == "ack_session":
            m["session"] = 999
        elif KIND == "ack_map":
            m["map_digest"] = "r64-injected-wrong-map"
        elif KIND == "ack_epoch":
            m["epoch"] = "r64-injected-restart"
        mark("ack_tampered", self, field=KIND[4:])
    return _ack(self, m, now_ms)
O2.on_ack = on_ack

import atexit  # noqa: E402
atexit.register(lambda: (fh.write(json.dumps({"inject": KIND, "ev": "end", "tampered_calls": S["n"],
                                              "marked": sorted(S["marked"])}) + "\n"), fh.flush()))
sys.argv = [str(src / "tools/d62_bench_run.py")] + argv
runpy.run_path(sys.argv[0], run_name="__main__")
