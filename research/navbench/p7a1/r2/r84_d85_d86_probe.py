#!/usr/bin/env python3
"""R84 round 2 (Phase 7A.1): independent probes of DEV D85 (strict motion gate) and D86 (site recovery authorisation)
on DEV's own kinematic bench (SimRobot + Dispatcher + AgentRuntime, in memory).  The DEV code is the PLANT under
test; the verdict comes from the research judge r84_judge.py (imports nothing of DEV).  Evidence level: SYN/BENCH
(kinematic bench, BenchFovCoverage oracle observation), never a real-robot permit.

Usage (read-only DEV tree, nothing written into it):
  PYTHONPATH=<dev pkgs src>:<dev>/src:<dev>/packages/site-node/tests:<dev>/packages/robot-agent/tests \
  PYTHONDONTWRITEBYTECODE=1 python r84_d85_d86_probe.py OUT_DIR
"""
from __future__ import annotations

import asyncio, dataclasses, json, math, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import r84_judge as J  # noqa: E402  research judge

import pytest  # noqa: E402,F401  (DEV helpers use pytest.approx)
from test_d85_strict_e2e import _台  # noqa: E402  DEV bench builder (plant)
from test_site_dispatcher import SITE, target  # noqa: E402
from nexwar_agent import motion_gate as MG  # noqa: E402
from nexwar_agent.recovery_client import RecoveryClient  # noqa: E402
from nexwar_contract import ed25519  # noqa: E402
from nexwar_contract.hal import VelocityCommand  # noqa: E402
from nexwar_contract.recovery import RecoveryGrant, parse_grant, parse_request  # noqa: E402
from nexwar_site.recovery_auth import RecoveryAuthority  # noqa: E402

HEALTH = {"loc": True, "map": True, "tf": True, "control": True}
BODY = {"L": 0.93, "W": 0.48}


class MP:  # minimal stand-in for pytest's monkeypatch (env only)
    def __init__(self):
        self._undo = []

    def setenv(self, k, v):
        import os
        self._undo.append((k, os.environ.get(k))); os.environ[k] = v

    def delenv(self, k, raising=False):
        import os
        self._undo.append((k, os.environ.get(k))); os.environ.pop(k, None)

    def undo(self):
        import os
        for k, v in reversed(self._undo):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class Rec:
    """records bench truth per tick + agent evidence (gate check calls) without changing behaviour."""

    def __init__(self, t, cov):
        self.t, self.cov = t, cov
        t._rec = self
        self.ticks, self.log, self.env = [], [], []
        self.epoch_truth = lambda: getattr(t.dog, "exec_epoch", None)
        self.task_state = {}
        mg = t.agent._mgate
        orig = mg.check
        self.last_pass_claim = None

        def wrapped(vx, vy, wz, claim, pose, cmd_id=None):
            v = orig(vx, vy, wz, claim, pose, cmd_id=cmd_id)
            if v.ok and (vx or vy or wz) and claim is not None:
                c = mg.ctx
                self.log.append({"t": round(mg.clock(), 6), "source": claim.source, "task_id": claim.task_id,
                                 "route_digest": claim.route_digest, "action_gen": claim.action_gen,
                                 "action_kind": claim.source if claim.source not in ("ctl", "beh") else None,
                                 "map_digest": c.map_digest, "loc_session": c.loc_session,
                                 "exec_epoch": c.exec_epoch, "validator": (claim.sweep or (None,))[0],
                                 "sweep_ok": (claim.sweep or (None, None))[1], "cmd_id": cmd_id})
                self.last_pass_claim = claim
            return v
        mg.check = wrapped
        self._wrapped_check = wrapped

    async def run(self, n, hook=None):
        t = self.t
        for _ in range(n):
            self.cov.observe(t.clock.mono)
            n0 = len(t.dog.executed)
            now = round(t.clock.mono, 6)
            if hook:
                await hook(self, now)
            await t.run(1)
            new = t.dog.executed[n0:]
            sent = [new[-1][1], 0.0, new[-1][2]] if new else None
            pose = list(new[-1][3]) if new else [t.dog.x, t.dog.y, t.dog.yaw]
            vx, wz = t.dog.speed
            self.ticks.append({"t": now, "sent": sent, "ex": [vx, 0.0, wz], "pose": pose,
                               "cmd_ids": [s for s, *_ in new]})
            self.env.append({"t": now, "exec_epoch": self.epoch_truth(), "tf_ok": True, "fault": None,
                             "task": dict(self.task_state)})


def norm_env(rec, first_row):
    """truth timeline: epoch from the bench body, task id/state from the site; map digest / session / route are
    constant in this bench and taken from the first evidence row (ASSUMED, not independently checked)."""
    out = []
    for e in rec.env:
        task = dict(e["task"])
        task.setdefault("route_digest", first_row["route_digest"] if first_row else None)
        out.append({"t": e["t"], "map_digest": first_row["map_digest"] if first_row else None,
                    "loc_session": first_row["loc_session"] if first_row else None,
                    "exec_epoch": e["exec_epoch"], "tf_ok": True, "fault": e["fault"], "task": task})
    return out


def case_of(name, rec, task_id, goal_x, issued, ttl, corridor_x, actions=None, world=None, goal=True):
    first = rec.log[0] if rec.log else None
    env = norm_env(rec, first)
    auth = [{"task_id": task_id, "route_digest": first["route_digest"] if first else None,
             "map_digest": first["map_digest"] if first else None,
             "loc_session": first["loc_session"] if first else None,
             "exec_epoch": env[0]["exec_epoch"] if env else None, "issued": issued, "expires": issued + ttl,
             "corridor": {"polyline": [[0.0, 0.0], [corridor_x, 0.0]], "half_width": 0.75},
             "start_region": None, "actions": actions or {}}]
    return {"name": name, "body": BODY, "ticks": rec.ticks, "env": env, "auth": auth, "log": rec.log,
            "world": world or {}, "goal": [goal_x, 0.0, 0.15] if goal else None}


def residual_after(rec, t0):
    """bench truth after a revocation instant t0: executed non-zero ticks, commands that reached the body, distance."""
    after = [k for k in rec.ticks if k["t"] >= t0 - 1e-9]
    if not after:
        return {}
    p0 = after[0]["pose"]
    moving = [k for k in after if abs(k["ex"][0]) > 1e-3 or abs(k["ex"][2]) > 1e-3]
    return {"cmds_reaching_body_after": sum(len(k["cmd_ids"]) for k in after),
            "ex_nonzero_ticks_after": len(moving),
            "dist_after_m": round(max(math.hypot(k["pose"][0] - p0[0], k["pose"][1] - p0[1]) for k in after), 4)}


MP_FACTORY = MP          # the pytest wrapper swaps in pytest's monkeypatch (so DEV's autouse conftest applies)


async def bench(tmp, **kw):
    mp = MP_FACTORY()
    t, cov, region = await _台(Path(tmp), mp, **kw)
    t._mp = mp
    return t, cov, region


async def close(t):
    await t.close()
    if isinstance(t._mp, MP):
        t._mp.undo()


async def goto(t, x, **kw):
    r = await t.send(t.site.goto("A", target(x), 0.6, issued_by="res", **kw))
    rec = getattr(t, "_rec", None)
    if rec is not None and (r.get("ack") or {}).get("result") == "accepted":
        rec.task_state = {"id": r["task_id"], "state": "active"}
    return r


# ------------------------------------------------------------------ scenarios
async def s_legal(tmp):
    t, cov, _ = await bench(tmp)
    rec = Rec(t, cov)
    try:
        t0 = t.clock.mono
        r = await goto(t, 1.0)
        await rec.run(200)
        return case_of("A_legal_forward_1m", rec, r["task_id"], 1.0, t0, 1e9, 1.0), {}
    finally:
        await close(t)


async def s_obstacle(tmp):
    obs = [(0.9, 0.0, 0.15)]
    t, cov, _ = await bench(tmp, goal=1.6, obstacles=obs)
    rec = Rec(t, cov)
    try:
        t0 = t.clock.mono
        r = await goto(t, 1.6)
        await rec.run(150)
        world = {"discs": [{"t0": 0, "t1": 1e12, "x": 0.9, "y": 0.0, "r": 0.15}]}
        return case_of("B_obstacle_0.9m", rec, r["task_id"], 1.6, t0, 1e9, 1.6, world=world), {}
    finally:
        await close(t)


async def s_obstacle_far(tmp):
    obs = [(2.0, 0.0, 0.15)]
    t, cov, _ = await bench(tmp, goal=3.0, obstacles=obs)
    rec = Rec(t, cov)
    try:
        t0 = t.clock.mono
        r = await goto(t, 3.0)
        await rec.run(200)
        world = {"discs": [{"t0": 0, "t1": 1e12, "x": 2.0, "y": 0.0, "r": 0.15}]}
        front = max(k["pose"][0] for k in rec.ticks) + 0.465
        return (case_of("B2_obstacle_2.0m_goal_3m", rec, r["task_id"], 3.0, t0, 1e9, 3.0, world=world),
                {"max_front_x_m": round(front, 3), "gap_to_obstacle_m": round(2.0 - 0.15 - front, 3)})
    finally:
        await close(t)


async def s_epoch(tmp):
    t, cov, _ = await bench(tmp, goal=2.0)
    rec = Rec(t, cov)
    try:
        t0 = t.clock.mono
        r = await goto(t, 2.0)
        await rec.run(25)
        tc = round(t.clock.mono, 6)
        t.dog.exec_epoch = "bench-exec-2"
        await rec.run(80)
        return (case_of("C_epoch_change_midrun", rec, r["task_id"], 2.0, t0, 1e9, 2.0, goal=False),
                {"t_change": tc, **residual_after(rec, tc)})
    finally:
        await close(t)


async def s_toctou_external(tmp):
    """executor epoch changes AFTER the gate passed a command and BEFORE it is handed to the executor."""
    t, cov, _ = await bench(tmp, goal=2.0)
    rec = Rec(t, cov)
    mg = t.agent._mgate
    state = {"armed": False, "fired_at": None}
    inner = rec._wrapped_check

    def chk(*a, **kw):
        v = inner(*a, **kw)
        if v.ok and state["armed"] and state["fired_at"] is None and (a[0] or a[2]):
            t.dog.exec_epoch = "bench-exec-2"        # truth changes between check and send
            state["fired_at"] = round(t.clock.mono, 6)
        return v
    mg.check = chk
    try:
        t0 = t.clock.mono
        r = await goto(t, 2.0)
        await rec.run(25)
        state["armed"] = True
        await rec.run(40)
        tc = state["fired_at"]
        ex_after = [k for k in rec.ticks if tc is not None and k["t"] >= tc - 1e-9 and k["cmd_ids"]]
        return (case_of("D_epoch_change_between_check_and_send", rec, r["task_id"], 2.0, t0, 1e9, 2.0, goal=False),
                {"t_change": tc, "cmds_reaching_new_epoch": sum(len(k["cmd_ids"]) for k in ex_after),
                 **(residual_after(rec, tc) if tc else {})})
    finally:
        await close(t)


async def s_cancel_late(tmp):
    """site aborts the task; then (a) the agent's last passing claim is replayed with a fresh command, (b) a command
    with no claim; both must be refused and must not reach the body."""
    t, cov, _ = await bench(tmp, goal=2.0)
    rec = Rec(t, cov)
    try:
        t0 = t.clock.mono
        r = await goto(t, 2.0)
        rec.task_state = {"id": r["task_id"], "state": "active"}
        await rec.run(25)
        claim = rec.last_pass_claim
        tc = round(t.clock.mono, 6)
        a = await t.send(t.site.abort("A", r["task_id"], issued_by="res"))
        rec.task_state = {"id": r["task_id"], "state": "cancelled"}
        await rec.run(1)
        # (a) replay of the last passing claim, re-bound to a new command id, within MAX_CMD_AGE
        n0 = len(t.dog.executed)
        res = []
        for k, (vx, cl) in enumerate([(0.3, claim), (0.3, None)]):
            seq = 900000 + k
            c2 = None if cl is None else dataclasses.replace(cl, cmd_id=seq, made_at=t.agent._mgate.clock())
            tok = MG.CLAIM.set(c2)
            try:
                got = await t.agent.hal.set_velocity(VelocityCommand(
                    seq=seq, ttl_ms=300, frame="base", vx=vx, vy=0.0, wz=0.0, origin="nav",
                    session=t.agent.arbiter.session))
            finally:
                MG.CLAIM.reset(tok)
            res.append({"replay": "last_pass_claim" if cl else "no_claim", "rejected": got.rejected,
                        "reason": got.reason})
        reached = [s for s, *_ in t.dog.executed[n0:] if s >= 900000]
        await rec.run(30)
        case = case_of("E_cancel_then_late_cmds", rec, r["task_id"], 2.0, t0, 1e9, 2.0, goal=False)
        case["acks"] = [{"t": tc, "task_id": r["task_id"]}]
        return case, {"t_abort": tc, "abort_ack": (a.get("ack") or {}).get("result") if isinstance(a, dict) else str(a),
                      "late": res, "late_reached_body": reached, **residual_after(rec, tc)}
    finally:
        await close(t)


async def s_replay_active(tmp):
    """task still active: the last passing claim (same cmd_id / pose / obs version) replayed one tick later."""
    t, cov, _ = await bench(tmp, goal=2.0)
    rec = Rec(t, cov)
    try:
        r = await goto(t, 2.0)
        await rec.run(20)
        cl = rec.last_pass_claim
        if cl is None:
            return None, {"task": r["task_id"], "replays": "NO_PASS_TO_REPLAY"}
        await rec.run(1)
        out = []
        for label, c2 in [("same_cmd_id", cl), ("new_cmd_id_fresh_time",
                                                dataclasses.replace(cl, cmd_id=910000, made_at=t.agent._mgate.clock()))]:
            tok = MG.CLAIM.set(c2)
            try:
                got = await t.agent.hal.set_velocity(VelocityCommand(
                    seq=c2.cmd_id, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
                    session=t.agent.arbiter.session))
            finally:
                MG.CLAIM.reset(tok)
            out.append({"replay": label, "rejected": got.rejected, "reason": got.reason})
        return None, {"task": r["task_id"], "replays": out}
    finally:
        await close(t)


async def s_action_selfgrant(tmp):
    """what action kinds does the gate's task grant carry, versus what the task layer (site goto) authorised?"""
    t, cov, _ = await bench(tmp, goal=2.0)
    rec = Rec(t, cov)
    try:
        r = await goto(t, 2.0)
        await rec.run(5)
        mg = t.agent._mgate
        kinds = sorted(mg.task.actions) if mg.task else None
        p = (t.dog.x, t.dog.y, t.dog.yaw)
        g = mg.request_action("retreat", p)
        # would the gate pass a retreat tick if the exit's sweep+coverage said OK (e.g. a 360 deg observation model)?
        v = None
        if g is not None:
            c = mg.ctx
            claim = MG.Claim("retreat", mg.task.task_id, mg.task.route_digest, g.gen, ("corridor_sweep+obs", True),
                             mg.clock(), exec_epoch=c.exec_epoch, cmd_id=920000, pose_at=p, obs_ver=c.obs_ver)
            v = mg.check(-0.3, 0.0, 0.0, claim, p, cmd_id=920000)
        return None, {"site_goto_payload_has_actions": False, "gate_task_actions": kinds,
                      "evidence_of_grant": mg.task.evidence if mg.task else None,
                      "retreat_action_granted": g is not None,
                      "retreat_tick_verdict": None if v is None else {"ok": v.ok, "code": v.code}}
    finally:
        await close(t)


async def s_d86(tmp, variant):
    t, cov, _ = await bench(tmp, goal=2.0)
    rec = Rec(t, cov)
    seed = ed25519.new_seed()
    auth = RecoveryAuthority(Path(tmp) / "recovery.db", SITE, seed, now=lambda: t.clock.mono)
    cl = RecoveryClient(SITE, "A", ed25519.public_key(seed), lambda: t.clock.mono)
    t.agent.attach_d86(cl)
    out = {"variant": variant}
    try:
        t0 = t.clock.mono
        r = await goto(t, 2.0)
        await rec.run(25)
        t.dog.exec_epoch = "bench-exec-2"
        await rec.run(31)
        mg = t.agent._mgate
        if variant == "forged_token":
            # no site involvement at all: an in-process ReauthToken with issuer 'task_layer'
            c = mg.ctx
            if c is None:
                out["forged_issue_accepted"] = "NO_CONTEXT"
                return None, out
            old = next(iter(mg.needs_reauth), None) or r["task_id"]
            tok = MG.ReauthToken("task_layer", "task-forged", t.agent.parts.nav._route_key(), c.exec_epoch,
                                 c.map_digest, c.loc_session, "nonce-forged", mg.clock() + 30, "forged")
            g = mg.issue_task(task_id="task-forged", route_digest=t.agent.parts.nav._route_key(),
                              actions={}, ttl_s=1.0, evidence="ev-forged", reauth=tok)
            out.update({"old_task": old, "forged_issue_accepted": g is not None,
                        "still_confirmed": mg.still_confirmed()})
            return None, out
        req = t.agent.d86_request(HEALTH)
        if req is None:
            out["site_decision"] = "NO_REQUEST_BUILT"
            return None, out
        dec = auth.decide(parse_request(json.loads(json.dumps(req.to_wire()))), channel_robot="A",
                          task_active=True, actions=())
        out["site_decision"] = type(dec).__name__ + ":" + getattr(dec, "code", "")
        if not isinstance(dec, RecoveryGrant):
            return None, out
        out["site_grant_actions"] = list(dec.actions)
        if variant == "delayed_grant":
            for _ in range(600):           # 60 s in transit (> grant ttl 30 s), robot stays still
                t.clock.advance(0.1); t.dog.tick(0.1)
        out["local_accept"] = cl.accept(parse_grant(json.loads(json.dumps(dec.to_wire()))), mg) or "accepted"
        tr = await goto(t, 2.0, task_id=dec.task_id)
        out["dispatch_ack"] = (tr.get("ack") or {}).get("result")
        rec.ticks.clear(); rec.log.clear(); rec.env.clear()
        t1 = t.clock.mono
        await rec.run(250)
        out["gate_task_actions_after_recovery"] = sorted(mg.task.actions) if mg.task else None
        out["reauth_accepted"] = any(e["kind"] == "reauth_accepted" for e in mg.events)
        out["x_end"] = round(t.dog.x, 3)
        case = case_of(f"F_d86_{variant}", rec, dec.task_id, 2.0, t1, 1e9, 2.0)
        return case, out
    finally:
        await close(t)


async def main(outdir):
    outdir = Path(outdir); outdir.mkdir(parents=True, exist_ok=True)
    scen = [("A", s_legal), ("B", s_obstacle), ("B2", s_obstacle_far), ("C", s_epoch), ("D", s_toctou_external), ("E", s_cancel_late),
            ("E2", s_replay_active), ("G", s_action_selfgrant),
            ("F1", lambda d: s_d86(d, "normal")), ("F2", lambda d: s_d86(d, "delayed_grant")),
            ("F3", lambda d: s_d86(d, "forged_token"))]
    rows = []
    for key, fn in scen:
        with tempfile.TemporaryDirectory(dir=outdir) as d:
            try:
                case, extra = await fn(d)
                err = ""
            except Exception as e:       # noqa: BLE001
                import traceback
                case, extra, err = None, {}, f"{type(e).__name__}: {e} | {traceback.format_exc()[-600:]}"
        row = {"scenario": key, "extra": extra, "error": err}
        if case is not None:
            (outdir / f"case_{key}.json").write_text(json.dumps(case, ensure_ascii=False))
            row["judge"] = J.judge(case)
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False, default=str)[:1500])
    (outdir / "r84_probe.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in rows) + "\n")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
