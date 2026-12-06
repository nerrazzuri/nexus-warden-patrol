#!/usr/bin/env python3
"""R55 (phase 5): run research/navbench/b05/run_cl_dev.py unchanged, with one OBSERVE-ONLY in-memory hook: every
message the agent sends to the Nav2 bridge of type goal / cancel is logged (goal id, has path, via, controller,
path length, bridge instance) to <json>.goals.jsonl. Nothing is altered (the original send is called with the same
message). Used for the SF10 hard criterion "every dispatched goal carries the checked path; no NavigateToPose /
via goals" next to the prototype's own route_events counters.
Usage: r55_run.py <run_cl_dev.py args...>   (needs --src and --json)
"""
import json, runpy, sys, time
from pathlib import Path

HERE = Path(__file__).resolve()
argv = sys.argv[1:]
src = Path(argv[argv.index("--src") + 1]).resolve()
out = Path(argv[argv.index("--json") + 1]).resolve().with_suffix(".goals.jsonl")
for p in ("packages/robot-agent/tests", "packages/robot-agent/src", "packages/contract/src",
          "packages/localizer/src", "packages/adapter-sim/src", "src", "tools"):
    sys.path.insert(0, str(src / p))
import nexwar_agent.navbridge as NB  # noqa: E402

out.parent.mkdir(parents=True, exist_ok=True)
fh = out.open("w")
_orig = NB.NavBridgeServer.send
_ids: dict[int, int] = {}


def send(self, msg):
    t = msg.get("type")
    if t in ("goal", "cancel"):
        k = _ids.setdefault(id(self), len(_ids))
        now = getattr(self, "_now", None)
        fh.write(json.dumps({"bridge": k, "type": t, "goal_id": msg.get("goal_id"), "has_path": "path" in msg,
                             "n_path": len(msg.get("path") or []), "via": bool(msg.get("via")),
                             "controller": msg.get("controller"), "xy": [msg.get("x"), msg.get("y")],
                             "t_sim": round(now(), 2) if callable(now) else None,
                             "t_wall": round(time.time(), 2)}) + "\n")
        fh.flush()
    return _orig(self, msg)


NB.NavBridgeServer.send = send
sys.argv = [str(HERE.parents[1] / "b05" / "run_cl_dev.py")] + argv
runpy.run_path(sys.argv[0], run_name="__main__")
