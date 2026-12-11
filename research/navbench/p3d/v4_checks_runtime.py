#!/usr/bin/env python3
"""3D P0 round-4 r4-check, REAL AgentRuntime lifecycle wiring (prereg s7, items 2/3/5/6).

Infrastructure borrowed (not assertions): DEV test harness `test_runtime_localizer.台子` = real AgentRuntime +
real BridgeLocalizer + SimRobot + SimLocalizer over the local Unix-socket bridge. Scenario, observations and
verdicts are RES-written. Shadow provider = recorder (returns no_result) -> level `runtime-component`, not production.

Modes (--odom):
  sim_source  : SimRobot.odometry() marked stamp_kind="source" (simulated source time, as DEV's wiring test)
  d1max_read  : unchanged (stamp_kind="read", exactly what the D1 Max adapter emits today)
--move-during-verify M : the robot is moved M metres (in 0.1 m ticks) while the runtime's verifier is running.
Usage: v4_checks_runtime.py DEV_WT OUT_JSONL --odom MODE [--move-during-verify 0.8]
"""
from __future__ import annotations

import argparse, asyncio, dataclasses, json, math, sys, tempfile, time
from collections import Counter
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("dev", type=Path)
ap.add_argument("out", type=Path)
ap.add_argument("--odom", choices=("sim_source", "d1max_read"), required=True)
ap.add_argument("--move-during-verify", type=float, default=0.0)
ap.add_argument("--rec-sleep", type=float, default=0.02, help="recorder provider latency (s); DEV wiring test uses 0")
A = ap.parse_args()
sys.path.insert(0, str(A.dev / "packages/robot-agent/tests"))

import nexwar_agent.bridge_localizer as BL  # noqa: E402
from nexwar_agent import shadow3d as SH  # noqa: E402
from nexwar_adapter_sim.robot import SimRobot  # noqa: E402
from test_runtime_localizer import 台子  # noqa: E402  (harness only)
from test_runtime_maps import _cmd  # noqa: E402

# same harness settings as DEV's wiring test (autouse fixtures in tests/conftest.py + test_runtime_localizer +
# its own monkeypatch), applied explicitly and recorded as TEST DOUBLES (production verify / bounds are NOT exercised)
import conftest as CF  # noqa: E402
from nexwar_agent import fault_latch, motion_permit, outbox, prior_verify, recording, safety_margin  # noqa: E402
BL.PROVISIONAL_CANDIDATE = BL.CandidateRules(confirm_s=0.0)
BL.OFFLINE_VERIFY = None
prior_verify.PRODUCTION = CF.测试用一律核过
motion_permit.PRODUCTION_BOUNDS = CF.测试用已标定()
motion_permit.REQUIRE_SRC_PROOF = False
safety_margin.PRODUCTION_MARGIN = CF.测试用余量()
fault_latch.MISSING_POLICY = "clean"
for _fn in (outbox.Outbox.__init__, recording.Recorder.__init__):
    _kw = dict(_fn.__kwdefaults__ or {})
    if _kw.get("disk_usage") is not None:
        _kw["disk_usage"] = CF._半满
        _fn.__kwdefaults__ = _kw
DOUBLES = ["verify=always-pass (conftest 测试用一律核过)", "motion bounds=test-calibrated", "safety margin=test",
           "REQUIRE_SRC_PROOF=False", "fault latch missing=clean", "disk=half", "candidate confirm_s=0"]
if A.odom == "sim_source":
    _orig = SimRobot.odometry

    async def _odo(self):
        return dataclasses.replace(await _orig(self), stamp_kind="source")
    SimRobot.odometry = _odo


class Rec:
    name, hard_timeout_s, queue_max = "rec", 5.0, 8

    def __init__(self):
        self.seen = []

    async def evaluate(self, q):
        self.seen.append(q)
        if A.rec_sleep > 0:
            await asyncio.sleep(A.rec_sleep)
        return SH.ShadowResult(provider="rec", proxy=True, decision="no_result")


def qv(q):
    return {"stage": q.stage, "level": q.level, "purpose": q.purpose, "window": q.window,
            "attempt": q.attempt_id, "deadline_ns": q.attempt_deadline_ns, "gen": q.gen}


async def main():
    tmp = Path(tempfile.mkdtemp(prefix="p3dv4rt-"))
    t = await 台子().起(tmp)
    obs: dict = {"test_doubles": DOUBLES, "odom_mode": A.odom, "move_during_verify_m": A.move_during_verify, "rec_sleep_s": A.rec_sleep}
    try:
        p = Rec()
        shdir = tmp / "sh"
        sh = t.rt.shadow3d = SH.Shadow3D(p, shdir)
        sh.probe = t.rt._sh_probe
        sh.session_probe = lambda: t.rt.arbiter.session
        t.rt._sh_map_identity = lambda a: ("m", "1", "tree_sha256/v1", "D1")
        TRACE = obs.setdefault("trace", [])
        _st, _of, _wr = t.rt._shadow_stage, sh.offer, sh._write

        def st_w(stage, outcome, *a_, **k_):
            TRACE.append(("stage_call", stage, sh.identity_gen))
            return _st(stage, outcome, *a_, **k_)

        def of_w(q):
            TRACE.append(("offer", q.stage, q.purpose, q.level, q.gen, sh.identity_gen))
            return _of(q)

        async def wr_w(q, res, err, cost, discard):
            TRACE.append(("write", q.stage, q.purpose, discard))
            return await _wr(q, res, err, cost, discard)
        t.rt._shadow_stage, sh.offer, sh._write = st_w, of_w, wr_w
        moved = {"n": 0, "armed": False}
        if A.move_during_verify > 0 and getattr(t.rt, "verifier", None) is not None:
            orig_v = t.rt.verifier.verify

            async def slow_verify(pose):
                if moved["armed"] and moved["n"] == 0:   # only the first runtime verify after setup
                    moved["n"] += 1
                    steps = int(round(A.move_during_verify / 0.1))
                    for _ in range(steps):
                        t.dog.teleport(t.dog.x + 0.1, t.dog.y, t.dog.yaw)
                        await t.拍(1)
                return await orig_v(pose)
            t.rt.verifier.verify = slow_verify
        obs["verifier"] = type(getattr(t.rt, "verifier", None)).__name__
        await t.连()
        moved["armed"] = True
        obs["anchor_before_r1"] = None if t.rt._sh_trusted is None else list(t.rt._sh_trusted.pose)
        x, y, yaw = t.loc.truth()
        await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r1", t.c))
        await t.拍(40)
        a = t.rt.parts.nav.anchor
        tr = t.rt._sh_trusted
        obs["moved_verifies"] = moved["n"]
        obs["truth_at_r1"] = [x, y, yaw]
        obs["phase1"] = {
            "session": a.session, "anchor": None if tr is None else
            {"pose": [round(v, 3) for v in tr.pose], "odom": [round(v, 3) for v in tr.odom], "segment": tr.segment,
             "attempt": tr.attempt_id, "how": tr.how},
            "sh_anchor": dict(t.rt._sh_anchor), "odom_health": a.odom_health(),
            "verify_stage_queries": [qv(q) for q in p.seen if q.stage == "verify"],
            "all_levels": Counter(f"{q.stage}/{q.level}/{q.purpose}" for q in p.seen)}
        # prediction error vs simulator truth (item 5, runtime-generated anchor)
        pred, why = t.rt._sh_predict(a, None)
        tx, ty, _ = t.loc.truth()
        obs["phase1"]["prediction"] = None if pred is None else {
            "pose": [round(v, 3) for v in pred.pose], "truth": [round(tx, 3), round(ty, 3)],
            "err_m": round(math.hypot(pred.pose[0] - tx, pred.pose[1] - ty), 3), "sigma_pos_m": pred.sigma_pos_m}
        obs["phase1"]["prediction_why_not"] = why
        n0 = len(p.seen)
        # ---- brief loss
        await t.loc.lose("短暂失锁(RES r4-check)")
        await t.拍(3)
        obs["phase2_loss"] = {"void_kind": a.void_kind, "anchor_kept": t.rt._sh_trusted is not None,
                              "sh_anchor": dict(t.rt._sh_anchor), "permit": t.rt.arbiter.permit is not None,
                              "arbiter_session": t.rt.arbiter.session}
        # ---- recovery
        await t.loc.recover()
        await t.拍(60)
        after = p.seen[n0:]
        obs["phase3_recover"] = {
            "levels": Counter(f"{q.stage}/{q.level}/{q.purpose}" for q in after),
            "local_queries": [qv(q) for q in after if q.level == "local"],
            "verify_stage_local": [qv(q) for q in after if q.stage == "verify" and q.level == "local"],
            "session_restored": a.session is not None and t.rt.arbiter.session == a.session}
        # ---- attempt deadlines: one per attempt id?
        per = {}
        for q in p.seen:
            per.setdefault(q.attempt_id, set()).add(q.attempt_deadline_ns)
        obs["attempt_deadlines"] = {k: len(v) for k, v in per.items()}
        await asyncio.sleep(0.5)
        obs["stats"] = dict(sh.stats)
    finally:
        await t.收()
    await asyncio.sleep(0.2)
    rows = []
    for f in sorted(shdir.glob("*.jsonl")):
        rows += [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
    ev = sorted((shdir / "events").glob("*.jsonl")) if (shdir / "events").is_dir() else []
    obs["shadow_rows"] = {
        "n": len(rows),
        "by_stage_purpose_class": Counter(f"{r['query']['stage']}/{r['query'].get('purpose')}/{r['evidence_class']}/{r['discard'] or '-'}"
                                          for r in rows),
        "consistency_agree": Counter(r["agree"] for r in rows if r["query"].get("purpose") == "consistency"),
        "has_session_at_done": all("session_at_done" in r for r in rows)}
    obs["identity_events"] = [json.loads(l)["reason"] for f in ev for l in f.read_text().splitlines() if l.strip()]
    return obs


obs = asyncio.run(main())
A.out.parent.mkdir(parents=True, exist_ok=True)
A.out.write_text(json.dumps(obs, ensure_ascii=False, default=str, indent=1))
print(json.dumps(obs, ensure_ascii=False, default=str)[:6000])
