"""R-B09 closed-loop fault injection for the navbench (stage 4; research only, L2 sim).

Spec (``--fault``), one per run, sim time measured from the goal:
  nav2kill_ctl@T     SIGKILL the controller_server of THIS bench's Nav2 (found by process group, never by name across
                     the machine: other lanes run their own Nav2). The bridge stays up -> commands stop arriving.
  nav2kill_all@T     SIGKILL this bench's whole Nav2 launch process group (bridge included) -> link disconnects.
  stall:D@T          the agent's event loop does not run for D seconds (nav.step skipped); the robot keeps executing the
                     last command until its TTL, perception keeps arriving (queued). Then the loop resumes.
  crash@T            like stall, but the agent never runs again (process gone; the robot only has the TTL).
A Nav2 kill also tears the bench's Nav2 down after the run, so the next run starts a fresh one.

Recorded in res.extra["fi"]: fault, t_fault, robot speed at the fault, stop latency (sim s until |vx| < 0.02 and
|wz| < 0.05), distance and body-corner travel after the fault until stop, whether it MOVED AGAIN later (and whether the
perception was fresh then), contact after the fault, final status / fallback (task recovery is reported separately
from the safe stop).
"""
from __future__ import annotations

import math
import os
import signal

FI: dict = {"spec": None, "rig": None, "t0_ms": None, "state": None}


def parse(spec: str):
    kind, _, at = spec.partition("@")
    d = 0.0
    if ":" in kind:
        kind, ds = kind.split(":", 1)
        d = float(ds)
    return {"kind": kind, "at": float(at), "dur": d}


def _pgid_children(pgid: int, name: str):
    out = []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            if os.getpgid(int(p)) != pgid:
                continue
            cmd = open(f"/proc/{p}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace")
        except (OSError, ProcessLookupError):
            continue
        if name in cmd and "bash" not in cmd.split(" ")[0]:
            out.append(int(p))
    return out


def install(nb, toa, spec: str):
    """wrap the rig tick: inject the fault at the goal-relative sim time and record the response."""
    f = parse(spec)
    FI["spec"] = f
    rig_cls = toa.台子
    o_tick = rig_cls.一拍

    async def 一拍(self, dt=0.1):
        st = FI.get("state")
        if st is None or st.get("rig") is not self or not st.get("goal"):
            return await o_tick(self, dt)
        now = (self.c.ms - st["t_goal_ms"]) / 1000.0
        if not st["fired"] and now >= f["at"] - 1e-9:
            st["fired"] = True
            st["t_fault"] = round(now, 2)
            st["v_at_fault"] = [round(float(x), 3) for x in self.r.speed]
            st["pose_at_fault"] = (self.r.x, self.r.y, self.r.yaw)
            if f["kind"].startswith("nav2kill"):
                procs = nb._NAV2.get("procs", [])
                if procs:
                    pg = os.getpgid(procs[0].pid)
                    if f["kind"] == "nav2kill_ctl":
                        pids = _pgid_children(pg, "controller_server")
                        for p in pids:
                            os.kill(p, signal.SIGKILL)
                        st["killed"] = pids
                    else:
                        os.killpg(pg, signal.SIGKILL)
                        st["killed"] = "pgid"
                    st["nav2_dirty"] = True
        stalled = st["fired"] and f["kind"] in ("stall", "crash") and (
            f["kind"] == "crash" or now < st["t_fault"] + f["dur"] - 1e-9)
        if stalled:
            # the same tick body as the rig, minus the agent's nav.step (robot, clock, perception keep going)
            self.r.tick(dt)
            self.c.ms += int(dt * 1000)
            self._feed()
            if self.world.撞没撞(self.r.x, self.r.y, self.r.yaw):
                self.crashed = True
            out = None
        else:
            out = await o_tick(self, dt)
        if st["fired"]:
            v, w = (float(x) for x in self.r.speed)
            moving = abs(v) >= 0.02 or abs(w) >= 0.05
            x0, y0, _ = st["pose_at_fault"]
            if st.get("t_stop") is None:
                if not moving:
                    st["t_stop"] = round(now + dt - st["t_fault"], 2)
                    st["dist_to_stop"] = round(math.hypot(self.r.x - x0, self.r.y - y0), 3)
                    st["stop_pose"] = (self.r.x, self.r.y)
            elif moving and st.get("moved_again_at") is None:
                st["moved_again_at"] = round(now, 2)
                st["moved_again_during_fault"] = bool(stalled) or (f["kind"] == "crash")
                age = self.view.age() if hasattr(self.view, "age") else None
                st["perception_age_at_restart"] = None if age is None else round(age, 2)
            if self.crashed and st.get("contact_after_fault") is None:
                st["contact_after_fault"] = round(now, 2)
        return out
    rig_cls.一拍 = 一拍


def begin(rig, t_goal_ms):
    FI["state"] = {"rig": rig, "goal": True, "t_goal_ms": t_goal_ms, "fired": False}


def end(res, nb):
    st = FI.get("state") or {}
    f = FI["spec"]
    out = {"fault": f, "fired": st.get("fired", False)}
    for k in ("t_fault", "v_at_fault", "t_stop", "dist_to_stop", "moved_again_at", "moved_again_during_fault",
              "perception_age_at_restart", "contact_after_fault", "killed", "post_run_ticks"):
        if k in st:
            out[k] = st[k]
    if st.get("fired") and st.get("t_stop") is None:
        out["t_stop"] = None                     # never stopped within the run: UNKNOWN / unsafe
    out["final_outcome"] = res.outcome
    out["fallback"] = res.extra.get("fallback", "")
    res.extra["fi"] = out
    if st.get("nav2_dirty"):
        try:
            nb._nav2_down()
        finally:
            nb._NAV2.clear()
    FI["state"] = None
