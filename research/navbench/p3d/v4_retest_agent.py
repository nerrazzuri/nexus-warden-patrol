#!/usr/bin/env python3
"""3D P0 round-4 final retest, agent side = FROZEN v2_retest_agent.py (9513ffdd) + RES wiring adapter (prereg s7).
Inputs and verdict rules unchanged. Adapter (RES-written, compared line by line with DEV res-script-adapter.diff):
  A1 stub `self` resolves missing methods to the real AgentRuntime method (round 4 split logic into _sh_drop etc.);
     every resolved name is recorded in the output (`resolved_methods`).
  A2 predict() now requires odom_health. --odom selects where it comes from:
     inject     = {"status": "VALID"} (DEV-equivalent; changes the premise -> reported separately)
     sim_source = a real BridgeLocalizer fed with source stamps + frame_id (simulated source identity)
     d1max_read = a real BridgeLocalizer fed like D1 Max today (HAL read-time, stamp not passed)
  A3 loss case: stub _anchor_now -> the same BridgeLocalizer (real runtime: parts.nav.anchor).
Previous docstring follows.

3D P0 round-3 retest V2, agent side (prereg p3d-prereg.md s6). DEV d3d-p0-20261211@51c45607.

Real DEV classes / methods are driven directly: Shadow3D, Loc3DProvider.deadline_for, BridgeLocalizer,
AgentRuntime._loc_revoke / _loc_commit / _renew / _sh_map_identity (called unbound on a minimal stub `self`),
loc3d_lifecycle.predict / classify3. Providers are stubs -> level `component`; NOT the production chain.
Usage: v2_retest_agent.py DEV_WT OUT_JSONL [--only a,b]
"""
from __future__ import annotations

import argparse, asyncio, dataclasses, json, math, re, sys, tempfile, time
from pathlib import Path
from types import SimpleNamespace as _NS

RESOLVED: set[str] = set()


class NS(_NS):
    """A1: stub self falls back to the real AgentRuntime method it lacks (recorded)."""
    def __getattr__(self, name):
        from nexwar_agent import runtime as _RT
        f = getattr(_RT.AgentRuntime, name, None)
        if callable(f):
            RESOLVED.add(name)
            return f.__get__(self)
        raise AttributeError(name)

ap = argparse.ArgumentParser()
ap.add_argument("dev", type=Path)
ap.add_argument("out", type=Path)
ap.add_argument("--only", default="")
ap.add_argument("--odom", choices=("inject", "sim_source", "d1max_read"), required=True)
A = ap.parse_args()
ONLY = set(filter(None, A.only.split(",")))

from nexwar_agent import runtime as RT  # noqa: E402
from nexwar_agent import shadow3d as SH  # noqa: E402
from nexwar_agent.bridge_localizer import BridgeLocalizer  # noqa: E402
from nexwar_agent.loc3d_lifecycle import TrustedPose, classify3  # noqa: E402
from nexwar_agent.loc3d_lifecycle import predict as _predict  # noqa: E402


def _health():
    """A2: odometry-continuity health for cases that construct healthy odometry."""
    if A.odom == "inject":
        return {"status": "VALID", "why": "RES adapter inject (premise)"}
    b = BridgeLocalizer(monotonic=time.monotonic)
    t0 = time.monotonic_ns()
    for i in range(5):
        if A.odom == "sim_source":
            b.update((0.1 * i, 0.0, 0.0), True, stamp_ns=t0 + i * 20_000_000, frame_id="odom")
        else:
            b.update((0.1 * i, 0.0, 0.0), True)
    return b.odom_health()


HEALTH = None


def predict(*a, **k):
    global HEALTH
    if "odom_health" not in k:
        HEALTH = HEALTH or _health()
        k["odom_health"] = HEALTH
    return _predict(*a, **k)

ROWS: list[dict] = []
TMP = Path(tempfile.mkdtemp(prefix="p3dv2a-"))
RT_SRC = (A.dev / "packages/robot-agent/src/nexwar_agent/runtime.py").read_text()


def want(c):
    return not ONLY or c in ONLY


def rec(case, item, level, expect, observed, verdict, **kw):
    r = {"case": case, "item": item, "level": level, "expect": expect, "observed": observed, "verdict": verdict, **kw}
    ROWS.append(r)
    r["odom_mode"] = A.odom
    r["health_used"] = HEALTH
    print(json.dumps(r, ensure_ascii=False, default=str)[:900], flush=True)


IDA = ("hall", "1", "tree_sha256/v1", "D1")


def mkq(i, *, gen=0, mref=("hall", "1"), digest="D1", sess=1, epoch="e1", attempt="a1", stage="verify", **kw):
    base = dict(qid=f"q{i}", wall_ms=0, mono_s=time.monotonic(), map_ref=mref, map_dir="/nonexistent",
                loc_session=sess, src_epoch=epoch, src_seq=i, candidate=(1.0, 2.0, 0.0), candidate_gen=i,
                prod_verify_ok=False, prod_verify_why="", prod_ambiguous=False, prod_detail_json="{}",
                prod_committed=False, prod_verify_s=0.0, icp_quality=None, stage=stage, outcome="",
                attempt_id=attempt, bag_id="/b", capture_sensor_ns=1, align_err_s=0.0, map_digest=None,
                gen=gen, map_identity=(mref[0], mref[1], "tree_sha256/v1", digest))
    base.update(kw)
    return SH.ShadowQuery(**base)


class Stub:
    name, hard_timeout_s, queue_max = "stub", 10.0, 4

    def __init__(self, dt=0.4, budget_s=None, escalate=None):
        self.dt = dt if isinstance(dt, dict) else {}
        self.dt0 = dt if not isinstance(dt, dict) else 0.4
        self.seen, self.killed, self.esc = [], 0, escalate
        if budget_s is not None:
            self._real = SH.Loc3DProvider(["true"], query_budget_s=budget_s)
            self.deadline_for = self._real.deadline_for

    async def evaluate(self, q):
        self.seen.append({"qid": q.qid, "level": q.level, "attempt_deadline_ns": q.attempt_deadline_ns,
                          "start_ns": time.monotonic_ns()})
        await asyncio.sleep(self.dt.get(q.qid, self.dt0))
        return SH.ShadowResult(provider="stub", proxy=True, decision="accept", pose=(1.0, 2.0, 0.0),
                               escalate=self.esc if q.level == "local" else None)

    def kill(self):
        self.killed += 1


def rows_of(d):
    return [json.loads(x) for f in sorted(Path(d).glob("*.jsonl")) for x in f.read_text().splitlines()]


def row(d, qid):
    r = [x for x in rows_of(d) if x["query"]["qid"] == qid]
    return r[0] if r else None


# ================================================================== R-V2-01 component ports (shadow_*)
async def shadow_ports():
    out = {}
    # original v1 input: change and restore with NO signal at all (no offer, no hook, no probe)
    p = Stub(); d = TMP / "s_none"; sh = SH.Shadow3D(p, d)
    sh.offer(mkq(1)); await asyncio.sleep(1.0); await sh.close()
    out["none"] = row(d, "q1")
    # v1 input + runtime hook (what _switch_map now calls): A -> B -> A
    p = Stub(); d = TMP / "s_hook"; sh = SH.Shadow3D(p, d)
    sh.offer(mkq(1)); await asyncio.sleep(0.1)
    sh.on_identity_change("map_switch:other"); sh.on_identity_change("map_switch:hall")
    await asyncio.sleep(0.8); await sh.close()
    out["hook"] = row(d, "q1")
    # ABA with offers (v1 input; offers carry the gen current at snapshot)
    p = Stub(); d = TMP / "s_aba"; sh = SH.Shadow3D(p, d)
    sh.offer(mkq(1)); await asyncio.sleep(0.1)
    sh.offer(mkq(2, mref=("other", "1"))); sh.offer(mkq(3))
    await asyncio.sleep(1.5); await sh.close()
    out["aba"] = row(d, "q1")
    # same map_ref, new content digest (v1 input)
    p = Stub(); d = TMP / "s_dig"; sh = SH.Shadow3D(p, d)
    sh.offer(mkq(1)); await asyncio.sleep(0.1)
    sh.offer(mkq(2, digest="D2")); await asyncio.sleep(1.2); await sh.close()
    out["digest"] = row(d, "q1")
    return out

if any(want(c) for c in ("shadow_change_without_offer", "shadow_ABA_with_offers", "shadow_same_ref_new_digest")):
    o = asyncio.run(shadow_ports())
    rec("shadow_change_without_offer[v1 input: no signal]", "R-V2-01", "component",
        expect="map/session changed and restored while q1 computes -> q1 discarded",
        observed={"q1_discard": o["none"]["discard"], "q1_agree": o["none"]["agree"]},
        verdict="STILL_OPEN_COMPONENT" if not o["none"]["discard"] else "CLOSED",
        note="with literally no signal nothing can detect it; closure depends on runtime hooks (next row) and the probe")
    rec("shadow_change_without_offer[runtime hook]", "R-V2-01", "component (hook calls as runtime makes them)",
        expect="A->B->A via _switch_map hook while q1 computes -> q1 discarded",
        observed={"q1_discard": o["hook"]["discard"]}, verdict="CLOSED" if o["hook"]["discard"] else "STILL_OPEN")
    rec("shadow_ABA_with_offers", "R-V2-01", "component", expect="A->B->A via offers -> q1 revoked",
        observed={"q1_discard": o["aba"]["discard"]}, verdict="CLOSED" if o["aba"]["discard"] else "STILL_OPEN")
    rec("shadow_same_ref_new_digest", "R-V2-01", "component", expect="same map_ref, new digest -> q1 revoked",
        observed={"q1_discard": o["digest"]["discard"]}, verdict="CLOSED" if o["digest"]["discard"] else "STILL_OPEN")

# ================================================================== R-V2-02 lifecycle
def tp(**kw):
    d = dict(pose=(10.0, 5.0, 0.0), odom=(0.0, 0.0, 0.0), segment=3, path=100.0, turned=2.0, at=time.monotonic(),
             map_key=("hall", "1", "D1"), session=1, how="verify")
    d.update(kw)
    return TrustedPose(**d)


if want("loss_clears_trusted"):
    bl = BridgeLocalizer(monotonic=time.monotonic)
    shd = SH.Shadow3D(Stub(), TMP / "s_loss")
    rt = NS(shadow3d=shd, _sh_trusted=tp(), arbiter=NS(moving=False, revoke=lambda why: False), parts=None,
            _tasks_idle=lambda: True, _recovering=False)
    bl.on_void = lambda why: RT.AgentRuntime._loc_revoke(rt, why)
    rt._anchor_now = lambda: bl  # A3
    before = predict(rt._sh_trusted, odom=(0.5, 0.0, 0.0), segment=3, path=100.5, turned=2.0,
                     now=time.monotonic() + 2.0, map_key=("hall", "1", "D1"))
    bl.on_state(NS(state="lost", reason="短暂失锁(研究线构造)", fatal=None))
    after = predict(rt._sh_trusted, odom=(0.5, 0.0, 0.0), segment=3, path=100.5, turned=2.0,
                    now=time.monotonic() + 2.0, map_key=("hall", "1", "D1"))
    plan = classify3(committed=False, tracking=False, last_trusted=after[0], candidate=(10.5, 5.0, 0.0),
                     why_no_pred=after[1])
    rec("loss_clears_trusted", "R-V2-02-1", "real BridgeLocalizer.on_state -> on_void -> real AgentRuntime._loc_revoke",
        expect="trusted -> brief loss -> relocalisation can use the last trusted pose (Local)",
        observed={"pred_before_loss": before[0] is not None, "trusted_after_loss": rt._sh_trusted is not None,
                  "pred_after_loss": after[1], "plan_level_after_loss": plan.level,
                  "gen_bumped": shd.identity_gen},
        verdict="CONFIRMED" if plan.level == "global" else "MEETS",
        note="_loc_revoke sets _sh_trusted=None unconditionally; localizer 'lost'/'initializing'/disconnect all reach it")

if want("prior_rejection"):
    mk = ("hall", "1", "D1")
    now = time.monotonic()
    cases = {
        "same_segment_ok": dict(odom=(1.0, 0.0, 0.0), segment=3, path=101.0, turned=2.0, now=now + 5, map_key=mk),
        "map_changed_same_ref_new_digest": dict(odom=(1.0, 0.0, 0.0), segment=3, path=101.0, turned=2.0, now=now + 5,
                                                map_key=("hall", "1", "D2")),
        "segment_changed": dict(odom=(1.0, 0.0, 0.0), segment=4, path=101.0, turned=2.0, now=now + 5, map_key=mk),
        "too_old_31s": dict(odom=(1.0, 0.0, 0.0), segment=3, path=101.0, turned=2.0, now=now + 31, map_key=mk),
        "too_far_5.1m": dict(odom=(5.1, 0.0, 0.0), segment=3, path=105.1, turned=2.0, now=now + 5, map_key=mk),
        "odom_missing": dict(odom=None, segment=3, path=101.0, turned=2.0, now=now + 5, map_key=mk),
    }
    t0 = tp(at=now)
    res = {k: (predict(t0, **v)[0] is not None) for k, v in cases.items()}
    bad = [k for k, v in res.items() if v and k != "same_segment_ok"]
    rec("prior_rejection:predict", "R-V2-02-2", "function (predict)",
        expect="map change / odom segment break / too old / too far / no odom -> no prediction",
        observed=res, verdict="CONFIRMED" if bad or not res["same_segment_ok"] else "MEETS")

    # original pose wrong: a later stop-and-recheck (_renew) REJECTS the current pose -> is the trusted prior dropped?
    async def renew_rejected():
        rt = NS(_sh_trusted=tp(at=time.monotonic()), shadow3d=SH.Shadow3D(Stub(), TMP / "s_renew"),
                hal=NS(stopped=lambda: _true()), verifier=NS(verify=lambda pose: _v()),
                loc_stats=NS(check=lambda *a, **k: None), _mono=time.monotonic, _verify_next=0.0)
        a = NS(budget_pose=lambda: NS(pose=(10.0, 5.0, 0.0), map_ref=("hall", "1")))
        await RT.AgentRuntime._renew(rt, a)
        return rt

    async def _true():
        return True

    async def _v():
        return NS(ok=False, why="点云对不上(研究线构造:当前位姿错)", detail={})
    rt = asyncio.run(renew_rejected())
    p2 = predict(rt._sh_trusted, odom=(0.5, 0.0, 0.0), segment=3, path=100.5, turned=2.0,
                 now=time.monotonic() + 1.0, map_key=("hall", "1", "D1"))
    rec("prior_rejection:renew_rejected", "R-V2-02-2", "real AgentRuntime._renew on stub (verifier says the pose is wrong)",
        expect="after the absolute re-check rejects the pose, the historical trusted prior is not used for Local",
        observed={"trusted_kept": rt._sh_trusted is not None, "prediction_given": p2[0] is not None,
                  "window_level": classify3(committed=False, tracking=False, last_trusted=p2[0]).level},
        verdict="CONFIRMED" if p2[0] is not None else "MEETS",
        note="only _loc_revoke / _switch_map clear _sh_trusted; a rejected renew (or a rejected verify of a later candidate) does not")

if want("trusted_time_mismatch"):
    # pose = the candidate pose that was verified (taken at its frame time); odom = a._odom when verify FINISHED.
    # If the base moved d_v during verification, every later prediction carries d_v as a bias.
    rows = []
    for d_v in (0.0, 0.3, 0.8):
        t = tp(pose=(10.0, 5.0, 0.0), odom=(d_v, 0.0, 0.0), path=100.0 + d_v)
        p, _ = predict(t, odom=(d_v + 1.0, 0.0, 0.0), segment=3, path=101.0 + d_v, turned=2.0,
                       now=time.monotonic() + 3.0, map_key=("hall", "1", "D1"))
        true_x = 10.0 + d_v + 1.0
        rows.append({"moved_during_verify_m": d_v, "pred_x": round(p.pose[0], 3), "true_x": true_x,
                     "err_m": round(abs(true_x - p.pose[0]), 3), "sigma_pos_m": p.sigma_pos_m,
                     "err_over_sigma": round(abs(true_x - p.pose[0]) / p.sigma_pos_m, 2)})
    rec("trusted_time_mismatch", "R-V2-02-3", "function (TrustedPose as runtime fills it + predict)",
        expect="prediction error stays within sigma when the verified pose and the odometry sample differ in time",
        observed=rows, verdict="RISK" if any(r["err_over_sigma"] > 1 for r in rows) else "MEETS",
        note="DEV self-reported gap 8.5; whether the base can move during verify is not established here")

if want("frozen_odom_segment"):
    bl = BridgeLocalizer(monotonic=time.monotonic)
    for _ in range(3):
        bl.update((1.0, 2.0, 0.3), True)
    seg0, path0 = bl._epoch, bl._path
    for _ in range(200):                       # driver keeps publishing the same valid odometry (frozen)
        bl.update((1.0, 2.0, 0.3), True)
    t = tp(odom=(1.0, 2.0, 0.3), segment=seg0, path=path0, at=time.monotonic())
    p, why = predict(t, odom=tuple(bl._odom), segment=bl._epoch, path=bl._path, turned=bl._turned,
                     now=time.monotonic() + 20.0, map_key=("hall", "1", "D1"),
                     odom_health=bl.odom_health())  # real localizer health (the frozen case feeds no stamps, as v2)
    rec("frozen_odom_segment", "R-V2-02-4", "real BridgeLocalizer.update + predict",
        expect="segment number alone is not proof that odometry is valid and fresh: frozen odometry -> no prediction",
        observed={"segment_unchanged": bl._epoch == seg0, "path_unchanged": bl._path == path0,
                  "prediction_given": p is not None, "moved_m": None if p is None else p.moved_m,
                  "sigma_pos_m": None if p is None else p.sigma_pos_m},
        verdict="CONFIRMED" if p is not None else "MEETS",
        note="hal_nav feeds odom_ok = loc_quality > 0 and odom.valid; no stamp-age / repeat check before update()")

if want("wiring"):
    calls = re.findall(r"classify3\((.*?)\)\n", RT_SRC, re.S)
    rec("wiring:known_tracking", "R-V2-02-5", "source (runtime.py @51c45607)",
        expect="known / tracking actually wired (op=check queries produced at runtime)",
        observed={"classify3_calls": [c[:160] for c in calls], "check_pose_deg_set_in_runtime": "check_pose_deg" in RT_SRC},
        verdict="FUNCTION_ONLY" if all("committed=False, tracking=False" in c for c in calls) and "check_pose_deg" not in RT_SRC else "WIRED")
    i_tr, i_off = RT_SRC.find('self._sh_trust(a, pose, "verify")'), RT_SRC.find("self._shadow_offer(a, gen, pose, v, True")
    rec("wiring:verify_stage_self_window", "R-V2-02", "source",
        expect="the verify-stage shadow query is not windowed on the pose it is supposed to check independently",
        observed={"sh_trust_before_offer": 0 <= i_tr < i_off},
        verdict="CONFIRMED" if 0 <= i_tr < i_off else "MEETS",
        note="engine consequence: v2_retest_engine.py verify_stage_self_window")
    rec("wiring:attempt_deadline", "R-V2-03-2", "source",
        expect="runtime sets one attempt deadline shared by the stages of an attempt",
        observed={"attempt_deadline_ns_in_runtime": "attempt_deadline_ns" in RT_SRC},
        verdict="CONFIRMED" if "attempt_deadline_ns" not in RT_SRC else "MEETS")

if want("escalation"):
    async def esc():
        p = Stub(dt=0.2, budget_s=5.0, escalate="global"); d = TMP / "s_esc"; sh = SH.Shadow3D(p, d)
        sh.offer(mkq(1, level="local", window=(10.0, 5.0, 0.0, 3.9, 19.0), window_trust_json='{"verified": true}'))
        await asyncio.sleep(1.0); await sh.close()
        return p.seen
    seen = asyncio.run(esc())
    rec("escalation", "R-V2-02-6", "component (real Shadow3D._one, stub worker returning escalate=global)",
        expect="local miss escalates to a global query inside the same attempt deadline",
        observed={"queries": [(s["qid"], s["level"]) for s in seen],
                  "same_deadline": len(seen) == 2 and seen[0]["attempt_deadline_ns"] == seen[1]["attempt_deadline_ns"]},
        verdict="WIRED" if len(seen) == 2 and seen[1]["level"] == "global" else "NOT_WIRED",
        note="reachability of level=local in the runtime: see loss_clears_trusted / verify_stage_self_window")

# ================================================================== R-V2-03 deadline / identity
if want("queue_time"):
    async def qt():
        p = Stub(dt={"q1": 1.5, "q2": 0.05}, budget_s=2.0); d = TMP / "s_q"; sh = SH.Shadow3D(p, d)
        sh.offer(mkq(1)); t_off = {"q1": time.monotonic_ns()}
        await asyncio.sleep(0.05)
        sh.offer(mkq(2)); t_off["q2"] = time.monotonic_ns()
        await asyncio.sleep(2.5); await sh.close()
        return p.seen, t_off
    seen, t_off = asyncio.run(qt())
    s2 = [s for s in seen if s["qid"] == "q2"][0]
    span = (s2["attempt_deadline_ns"] - t_off["q2"]) / 1e9
    rec("queue_time", "R-V2-03-1", "component (real Shadow3D + real Loc3DProvider.deadline_for, budget 2 s)",
        expect="queue waiting counts against the deadline: q2 deadline <= offer time + 2 s",
        observed={"q2_deadline_minus_offer_s": round(span, 3), "q2_queue_wait_s": round((s2["start_ns"] - t_off["q2"]) / 1e9, 3)},
        verdict="CONFIRMED" if span > 2.05 else "MEETS")

if want("attempt_stages"):
    async def st():
        p = Stub(dt=1.0, budget_s=2.0); d = TMP / "s_att"; sh = SH.Shadow3D(p, d)
        t_first = time.monotonic_ns()
        for i, stage in enumerate(("find", "reloc", "verify"), 1):
            sh.offer(mkq(i, attempt="att-1", stage=stage)); await asyncio.sleep(1.1)
        await sh.close()
        return p.seen, t_first
    seen, t_first = asyncio.run(st())
    dl = [s["attempt_deadline_ns"] for s in seen]
    rec("attempt_stages", "R-V2-03-2", "component (real Shadow3D + Loc3DProvider.deadline_for, budget 2 s)",
        expect="stages of one attempt_id share one total deadline (<= first offer + 2 s)",
        observed={"deadline_after_first_offer_s": [round((x - t_first) / 1e9, 2) for x in dl],
                  "distinct_deadlines": len(set(dl))},
        verdict="CONFIRMED" if len(set(dl)) > 1 and max(dl) - t_first > 2.05e9 else "MEETS")

if want("commit_attribution"):
    async def cm(prev):
        p = Stub(dt=0.5); d = TMP / f"s_commit_{prev}"; sh = SH.Shadow3D(p, d)
        rt = NS(arbiter=NS(session=prev, switch=lambda n: None), parts=None, shadow3d=sh, _recovering=False,
                permits=NS(hold_after_recovery=lambda n: None))
        sh.offer(mkq(1, sess=prev, stage="commit_wait")); await asyncio.sleep(0.1)
        RT.AgentRuntime._loc_commit(rt, 7)                 # real commit hook
        await asyncio.sleep(0.8); await sh.close()
        r = row(d, "q1")
        return {"discard": r["discard"], "agree": r["agree"], "row_session": r["query"]["loc_session"],
                "gen_after": sh.identity_gen, "marks_post_commit": any(k in json.dumps(r, ensure_ascii=False)
                                                                       for k in ("historical", "post_commit", "history"))}
    first, switch = asyncio.run(cm(None)), asyncio.run(cm(3))
    rec("commit_attribution:first_commit", "R-V2-03-3/4", "component (real _loc_commit, stub worker)",
        expect="a pre-commit query returning after the commit is historical diagnostic only, not valid evidence for the new session",
        observed=first,
        verdict="RISK" if not first["discard"] and not first["marks_post_commit"] else "MEETS",
        note="attributed to its snapshot session (None), agree computed, no marker that the session changed before it returned; "
             "DEV design: first commit does not bump gen (review requested)")
    rec("commit_attribution:session_switch", "R-V2-03-3/4", "component (real _loc_commit)",
        expect="switch from committed session 3 to 7 voids the in-flight session-3 query", observed=switch,
        verdict="MEETS" if switch["discard"] else "CONFIRMED")

if want("probe_race"):
    async def pr():
        p = Stub(dt=0.5); d = TMP / "s_race"; sh = SH.Shadow3D(p, d)
        key = {"k": (("hall", "1"), "D1", "e1")}
        sh.probe = lambda: key["k"]
        sh.offer(mkq(1)); t0 = time.monotonic()
        await asyncio.sleep(0.45)
        key["k"] = (("hall", "1"), "D1", "e2")           # backend epoch changes 50 ms before the result (no hook)
        await asyncio.sleep(0.6); await sh.close()
        return row(d, "q1"), sh.identity_gen
    r, g = asyncio.run(pr())
    rec("probe_race", "R-V2-03-5", "component (real Shadow3D, probe every 0.2 s)",
        expect="identity change before the result is accepted -> result discarded",
        observed={"q1_discard": r["discard"], "q1_agree": r["agree"], "identity_gen_after": g},
        verdict="CONFIRMED" if not r["discard"] else "MEETS",
        note="completion checks gen / revoked / last offer, not the probe; a non-hook change in the last < 0.2 s is missed")

# ================================================================== R-V2-04 agent manifest cache
if want("agent_manifest_cache"):
    md = TMP / "mapdir"; md.mkdir()

    def man(dig):
        (md / "map_manifest.json").write_text(json.dumps({
            "schema": "nexwar.backend/1", "map_id": "hall", "version": "1", "sensor_kind": "3d", "backend": "nav3d",
            "digest_alg": "tree_sha256/v1", "digest": dig, "calibration_ids": ["cal-research-fake"]}))
    man("a" * 64)
    rt = NS(_sh_ident={})
    a = NS(_dir=str(md), map_ref=("hall", "1"))
    first = RT.AgentRuntime._sh_map_identity(rt, a)
    man("b" * 64)
    second = RT.AgentRuntime._sh_map_identity(rt, a)
    fresh = SH.map_identity(str(md), ("hall", "1"))
    rec("agent_manifest_cache", "R-V2-04", "real AgentRuntime._sh_map_identity on stub",
        expect="same-name manifest content change is seen by the agent (cache invalidated); probe reports it",
        observed={"first": first and first[3][:8], "after_change_cached": second and second[3][:8],
                  "uncached_read": fresh and fresh[3][:8]},
        verdict="CONFIRMED" if second == first and fresh != first else "MEETS",
        note="_sh_ident is cleared only in _switch_map; _sh_probe uses the same cache, so it cannot see this either")

A.out.parent.mkdir(parents=True, exist_ok=True)
with A.out.open("w") as fh:
    for r in ROWS:
        fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
print(json.dumps({"resolved_methods": sorted(RESOLVED)}), flush=True)
