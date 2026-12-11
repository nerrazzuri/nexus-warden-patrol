#!/usr/bin/env python3
"""3D P0 round-3 retest V2, engine / function side (prereg p3d-prereg.md s6).

Target: DEV d3d-p0-20261211@51c45607 (research read-only worktree), protocol loc3d/3 engineered mode.
The loc3d/3 requests are built HERE from protocol.py (DEV's tests/loc3dreq.py is NOT used).
R-V2-01 ports keep the v1_counterexamples.py @e31a70d2 inputs (worlds, truths, priors, radii, clock jumps,
deadlines, hung-T5 stand-in) and failure conditions; only the request shape changes. Where loc3d/3 needs a value
v1 did not have (window yaw half-width, trust), both the v1-equivalent (180 deg, i.e. unconstrained) and the
lifecycle default are run and labelled.
Closure levels: CLOSED / CLOSED_BY_VOID / STILL_OPEN (R-V2-01); CONFIRMED / RISK / MEETS (new items).
Usage: v2_retest_engine.py DEV_WT OUT_JSONL --bbs-cli2 PATH [--only a,b]
"""
from __future__ import annotations

import argparse, json, math, os, shutil, sys, tempfile, time
from pathlib import Path

import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("dev", type=Path)
ap.add_argument("out", type=Path)
ap.add_argument("--bbs-cli2", required=True)
ap.add_argument("--only", default="")
A = ap.parse_args()
ONLY = set(filter(None, A.only.split(",")))
sys.path.insert(0, str(A.dev / "packages/loc3d/tests"))
import synth  # noqa: E402  DEV synthetic world helpers (constructed truth)
from nexwar_contract.digest import tree_sha256  # noqa: E402
from nexwar_loc3d import evidence as EV  # noqa: E402
from nexwar_loc3d.budget import Budget  # noqa: E402
from nexwar_loc3d.engine import U3Engine  # noqa: E402
from nexwar_loc3d.mapmodel import manifest_digest  # noqa: E402
from nexwar_loc3d.protocol import MapIdentity, parse_request  # noqa: E402
from nexwar_loc3d.query import Capture, Frame, OdomSample  # noqa: E402
from nexwar_loc3d.sources import RingSource  # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix="p3dv2-"))
ROWS: list[dict] = []
BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def want(c):
    return not ONLY or c in ONLY or c.split(":")[0] in ONLY


def rec(case, item, level, expect, observed, verdict, **kw):
    r = {"case": case, "item": item, "level": level, "expect": expect, "observed": observed,
         "verdict": verdict, **kw}
    ROWS.append(r)
    print(json.dumps(r, ensure_ascii=False, default=str)[:900], flush=True)


# ------------------------------------------------------------------ worlds (identical to v1)
def hall_world(L=240.0, W=8.0, period=8.0):
    pts = []
    for x in np.arange(0, L + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((x, 0.0, z)); pts.append((x, W, z))
    for y in np.arange(0, W + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((0.0, y, z)); pts.append((L, y, z))
    obst = []
    for x in np.arange(period, L - 1e-9, period):
        for y0 in (0.6, W - 1.2):
            obst.append((x - 0.3, y0, x + 0.3, y0 + 0.6))
    for b in obst:
        pts += synth._box(*b, 3.0)
    for x in np.arange(0, L, 0.5):
        for y in np.arange(0, W, 0.5):
            pts.append((x, y, 0.0))
    return np.asarray(pts, float), (0.0, 0.0, L, W), obst


def write_world(d, world):
    from nexwar_localizer.frames import Frames
    from nexwar_localizer.slioloc import write_pcd
    d.mkdir(parents=True, exist_ok=True)
    P, (x0, y0, x1, y1), obst = world
    write_pcd(d / "superlio_map.pcd", P.astype(np.float32))
    Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
           sensor_height=0.5).save(d / "frames.json")
    R = synth.RES_FLOOR
    ox, oy = x0 - 1.0, y0 - 1.0
    w, h = int(round((x1 - x0 + 2.0) / R)), int(round((y1 - y0 + 2.0) / R))
    X = ox + (np.arange(w) + 0.5) * R
    Y = oy + (h - 1 - np.arange(h) + 0.5) * R
    XX, YY = np.meshgrid(X, Y)
    inside = (XX > x0) & (XX < x1) & (YY > y0) & (YY < y1)
    wall = inside & (np.minimum.reduce([XX - x0, x1 - XX, YY - y0, y1 - YY]) < 0.15)
    ob = np.zeros_like(inside)
    for a, c0, b, d0 in obst:
        ob |= (XX >= a - 0.1) & (XX <= b + 0.1) & (YY >= c0 - 0.1) & (YY <= d0 + 0.1)
    img = np.full((h, w), 205, np.uint8)
    img[inside] = 254
    img[wall | ob] = 0
    (d / "floor.pgm").write_bytes(f"P5\n{w} {h}\n255\n".encode() + img.tobytes())
    (d / "floor.yaml").write_text(f"image: floor.pgm\nresolution: {R}\norigin: [{ox}, {oy}, 0.0]\n"
                                  "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n", encoding="utf-8")
    (d / "build.json").write_text(json.dumps({"synthetic": "research-v1"}), encoding="utf-8")
    return d, P


class Src:
    """constructed-truth window (identical to v1): n frames, odometry still or moving"""

    def __init__(self, P, pose, n=11, moving=False):
        self.P, self.pose, self.n, self.moving = P, pose, n, moving

    def capture(self, t_ns, t_kind, local_s, map_dir):
        t0 = t_ns - int(local_s * 1e9)
        ts = np.linspace(t0, t_ns, self.n).astype(np.int64)
        fr = [Frame(int(t), synth.scan_at(self.P, *self.pose, rng=i)) for i, t in enumerate(ts)]
        od = [OdomSample(int(t), 0.3 * i / self.n if self.moving else 0.0, 0.0, 0.0) for i, t in enumerate(ts)]
        integ = {"n_frames": len(fr), "max_gap_s": float(np.max(np.diff(ts)) / 1e9), "seq_gaps": 0,
                 "neg_stamps": 0, "resends": 0, "reordered": 0}
        return Capture("bag:synthetic", int(t_ns), local_s, fr, od, integ), "", ""


# ------------------------------------------------------------------ independent loc3d/3 request builder
def ident_of(d, map_id):
    """D81 identity, computed here with the shared contract function (whole dir, manifest file excluded)"""
    return {"map_id": map_id, "version": "1", "digest_alg": "tree_sha256/v1",
            "digest": tree_sha256(Path(d), skip="map_manifest.json")}


def mi(idd):
    return MapIdentity(idd["map_id"], idd["version"], idd["digest_alg"], idd["digest"])


def req3(map_dir, idd, *, rid="r1", level="global", window=None, deadline_s=120.0, forms=("L",),
         source="bag", t_ns=10_000_000_000, gen=0, session=1, epoch="e1", max_lag_s=None, op="query",
         pose=None, drop_ident=()):
    ident = {"gen": gen, "loc_session": session, "backend_epoch": epoch, "attempt_id": "a1",
             "query_id": rid, "stage": "verify"}
    for k in drop_ident:
        ident.pop(k, None)
    d = {"schema": "loc3d/3", "mode": "engineered", "op": op, "req_id": rid,
         "map": {"dir": str(map_dir), "identity": dict(idd)},
         "clock": {"boot_id": BOOT, "deadline_mono_ns": time.monotonic_ns() + int(deadline_s * 1e9)},
         "ident": ident, "level": level, "forms": list(forms),
         "capture": ({"source": "bag", "bag": "/synthetic", "t_ns": int(t_ns), "t_kind": "bag"} if source == "bag"
                     else {"source": "live", "t_ns": int(t_ns), "t_kind": "odom_header"})}
    if window is not None:
        x, y, yw, r, yh = window
        d["window"] = {"x": x, "y": y, "yaw_deg": yw, "radius_m": r, "yaw_half_deg": yh,
                       "trust": {"verified": True, "source": "research_retest"}}
    if max_lag_s is not None:
        d["max_lag_s"] = max_lag_s
    if op == "check":
        d["pose"] = list(pose)
    return d, parse_request(json.dumps(d))


def warm(eng, map_dir, idd, wait=300.0):
    st = eng.warm(mi(idd), str(map_dir), wait_s=wait)
    assert st == "ready", st
    return st


def form_summary(f, truth=None, prior=None):
    pos = f.get("position") or {}
    s = f.get("search") or {}
    out = {"position": pos.get("status"), "seed": bool(f.get("seed")), "search": s.get("status"),
           "escalate": f.get("escalate"), "gate": (f.get("research_gate") or {}).get("decision"),
           "window_check": {k: (v or {}).get("window_check") for k, v in (s.get("per_source") or {}).items()},
           "src_status": {k: (v or {}).get("status") for k, v in (s.get("per_source") or {}).items()},
           "prior_seeded": (f.get("prior_seeded") or {}).get("best")}
    if pos.get("x") is not None:
        out["xy"] = [pos["x"], pos["y"]]
        if truth:
            out["err_m"] = round(math.hypot(pos["x"] - truth[0], pos["y"] - truth[1]), 3)
        if prior:
            out["d_prior_m"] = round(math.hypot(pos["x"] - prior[0], pos["y"] - prior[1]), 3)
    return out


room, Proom = synth.write_map(ROOT / "room", "room")
TRUTH_ROOM = (12.0, 9.0, math.radians(35.0))
ID_ROOM = ident_of(room, "synth-room")
need_hall = any(want(c) for c in ("local_topk_truncation", "local_topk_hard", "t5_window_semantics", "verify_stage_self_window"))
if need_hall:
    hall, Ph = write_world(ROOT / "hall", hall_world())
    ID_HALL = ident_of(hall, "synth-hall")
eng = U3Engine(bbs_cli=None, bbs_cli2=A.bbs_cli2, cache=ROOT / "cache", threads=4)
YH_DEFAULT = 10.0 + 3 * 3.0     # lifecycle default yaw half-width for a fresh trusted prior (sigma_yaw 3 deg)


def local_case(case, map_dir, idd, P, truth, prior, radius, yh, expect_found=True):
    _, r = req3(map_dir, idd, rid=case, level="local", window=(*prior, radius, yh))
    out = eng.handle(r, Src(P, truth))
    f = (out.get("forms") or {}).get("L") or {}
    sm = form_summary(f, truth, prior)
    return out, f, sm


# ================================================================== R-V2-01 ports
if want("local_topk_truncation") or want("local_topk_hard"):
    warm(eng, hall, ID_HALL)
    truth = (124.0, 4.0, 0.0)
    cases = []
    if want("local_topk_truncation"):
        cases += [("local_topk_truncation", (126.5, 4.0, 0.0), 3.0)]
    if want("local_topk_hard"):
        cases += [("local_topk_hard:prior_4.5m_off", (128.5, 4.0, 0.0), 5.0),
                  ("local_topk_hard:prior_yaw40_off", (125.0, 4.0, 40.0), 3.0)]
    for case, prior, radius in cases:
        for yh, tag in ((180.0, "yaw_half=180 (v1-equivalent)"), (YH_DEFAULT, f"yaw_half={YH_DEFAULT} (lifecycle default)")):
            out, f, sm = local_case(case, hall, ID_HALL, Ph, truth, prior, radius, yh)
            # v1 failure condition, unchanged: the local result misses the truth (err None or > 0.5 m).
            # (First run of this script also required a seed -> 5 false STILL_OPEN where the truth WAS the window
            #  best but the seed was withheld for genuine in-window ambiguity; output kept as v2_engine.jsonl.)
            truth_in_yaw = abs((0.0 - prior[2] + 180) % 360 - 180) <= yh
            err = sm.get("err_m")
            if out.get("status") == "void":
                v = "CLOSED_BY_VOID"
            elif err is None or err > 0.5:
                v = "STILL_OPEN"
            else:
                v = "CLOSED"
            rec(case + f"[{tag}]", "R-V2-01", "engine (synthetic constructed truth)",
                expect=f"truth inside the window (pos r={radius} m{'' if truth_in_yaw else '; truth yaw OUTSIDE yaw window'}) -> local result err <= 0.5 m (v1 condition); seed / escalate reported separately",
                observed={"status": out.get("status"), "void": out.get("void"), **sm,
                          "truth_inside_yaw_window": truth_in_yaw},
                verdict=v if truth_in_yaw else "NOT_COMPARABLE_YAW_WINDOW",
                note="" if truth_in_yaw else "loc3d/3 adds a yaw window; v1 had none. Truth excluded by design here.")

if want("local_escape") or want("local_outside_radius"):
    warm(eng, room, ID_ROOM)
    cases = []
    if want("local_escape"):
        cases += [("local_escape:room_prior_2.5m_east_r2", (14.5, 9.0, 35.0), 2.0),
                  ("local_escape:room_prior_2.5m_north_r2", (12.0, 11.5, 35.0), 2.0)]
    if want("local_outside_radius"):
        cases += [("local_outside_radius", (3.0, 15.0, 0.0), 2.0)]
    for case, prior, radius in cases:
        for yh, tag in ((180.0, "yaw_half=180"), (YH_DEFAULT, f"yaw_half={YH_DEFAULT}")):
            out, f, sm = local_case(case, room, ID_ROOM, Proom, TRUTH_ROOM, prior, radius, yh)
            escaped = sm.get("seed") and (sm.get("d_prior_m") or 0) > radius
            # v1 failure condition: a reported (seeded / VALID) solution outside the radius with no flag
            rec(case + f"[{tag}]", "R-V2-01", "engine (synthetic constructed truth)",
                expect="a reported local solution is inside the window (or is flagged / withheld)",
                observed={"status": out.get("status"), **sm},
                verdict="STILL_OPEN" if escaped else ("CLOSED" if out.get("status") == "done" else "CLOSED_BY_VOID"))

if want("deadline_wallclock_forward") or want("deadline_wallclock_backward"):
    warm(eng, room, ID_ROOM)
    real = time.time
    if want("deadline_wallclock_forward"):
        time.time = lambda: real() + 300.0          # NTP step +300 s, applied process-wide
        t0 = time.monotonic()
        try:
            _, r = req3(room, ID_ROOM, rid="fwd", deadline_s=120.0, forms=("S",))
            out = eng.handle(r, Src(Proom, TRUTH_ROOM))
        finally:
            time.time = real
        rec("deadline_wallclock_forward", "R-V2-01", "engine (wall clock +300 s, process-wide)",
            expect="120 s monotonic deadline; a +300 s wall-clock step must not void the request",
            observed={"status": out["status"], "void": out.get("void"), "mono_s": round(time.monotonic() - t0, 2)},
            verdict="CLOSED" if out["status"] == "done" else "STILL_OPEN")
    if want("deadline_wallclock_backward"):
        time.time = lambda: real() - 3600.0
        t0 = time.monotonic()
        try:
            _, r = req3(room, ID_ROOM, rid="back", deadline_s=0.1, forms=("S", "L"))
            out = eng.handle(r, Src(Proom, TRUTH_ROOM))
        finally:
            time.time = real
        took = time.monotonic() - t0
        rec("deadline_wallclock_backward", "R-V2-01", "engine (wall clock -3600 s, process-wide)",
            expect="0.1 s deadline: request that really takes > 0.1 s ends void timeout, no pose/seed",
            observed={"status": out["status"], "void": out.get("void"), "mono_s": round(took, 2),
                      "forms_empty": not out.get("forms"), "partial_not_evidence": (out.get("partial_diag") or {}).get("not_evidence")},
            verdict="CLOSED" if (out["status"] == "void" and not out.get("forms")) else "STILL_OPEN")

if want("t5_hang_overruns_deadline"):
    fake = ROOT / "bbs_hang.sh"
    fake.write_text("#!/bin/sh\nexec sleep 1000\n")
    fake.chmod(0o755)
    e3 = U3Engine(bbs_cli=None, bbs_cli2=str(fake), cache=ROOT / "cache3", threads=2)
    warm(e3, room, ID_ROOM)
    t0 = time.monotonic()
    _, r = req3(room, ID_ROOM, rid="hang", deadline_s=3.0, forms=("S",))
    out = e3.handle(r, Src(Proom, TRUTH_ROOM))
    took = time.monotonic() - t0
    t5 = e3._bundle.t5 if e3._bundle is not None else None
    alive = t5 is not None and t5._p is not None and t5._p.poll() is None
    killed = t5.killed if t5 is not None else None
    e3.close()
    rec("t5_hang_overruns_deadline", "R-V2-01", "engine (hung bbs_cli2 stand-in)",
        expect="overall deadline 3 s: returns void within ~deadline (+ cleanup), T5 child killed, no pose",
        observed={"status": out["status"], "void": out.get("void"), "reason": out.get("reason"),
                  "mono_s": round(took, 2), "t5_child_alive_after": alive, "t5_killed": killed,
                  "forms_empty": not out.get("forms")},
        verdict="CLOSED" if (took <= 4.0 and not alive and not out.get("forms")) else "STILL_OPEN")

if want("digest_binding"):
    d = ROOT / "dig"
    shutil.copytree(room, d)
    id0 = ident_of(d, "synth-dig")
    d63_0 = manifest_digest(d)
    (d / "prior.mm").write_bytes(b"x" * 64)              # file outside the D63 5-file list (v1 input)
    id1 = ident_of(d, "synth-dig")
    e4 = U3Engine(bbs_cli=None, bbs_cli2=None, cache=ROOT / "cache4", threads=2)
    st = e4.warm(mi(id0), str(d), wait_s=120)           # cold engine, old identity, changed directory
    v, why = e4.warm_status(mi(id0))
    _, r = req3(d, id0, rid="dig", forms=("S",))
    out = e4.handle(r, Src(Proom, TRUTH_ROOM))
    e4.close()
    rec("digest_binding", "R-V2-01", "engine + function",
        expect="a change D81 sees (file outside the D63 list) is a different map for the 3D worker: old identity rejected",
        observed={"d63_changed": manifest_digest(d) != d63_0, "d81_changed": id1["digest"] != id0["digest"],
                  "warm": st, "warm_status": [v, why[:80]], "request_status": out["status"], "void": out.get("void")},
        verdict="CLOSED" if out.get("void") == "map_mismatch" else "STILL_OPEN")

if want("stuck_driver_same_content") or want("live_lag_not_judged"):
    pts = synth.scan_at(Proom, *TRUTH_ROOM, rng=0)
if want("stuck_driver_same_content"):
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(30):
        ring.push_scan(T0 + i * 100_000_000, pts)
        ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
    cap, v, why = ring.capture(T0 + 29 * 100_000_000, "odom_header", 1.0, str(room))
    from nexwar_loc3d.query import motion_proof
    t0 = cap.t_end_ns - int(1e9)
    mok, mwhy, mdet = motion_proof(cap.odom, t0, cap.t_end_ns, max_move=0.05, max_rot_deg=2.0, max_gap_s=0.25)
    integ = EV.integrity(cap, "L", mok, mwhy, mdet, 0.25)
    phys = EV.capture_physical(cap)
    rec("stuck_driver_same_content", "R-V2-01", "function (RingSource + evidence)",
        expect="same cloud re-published with fresh stamps is not VALID input",
        observed={"integrity": integ["status"], "capture_physical": phys["status"],
                  "content_repeats": cap.integrity.get("content_repeats")},
        verdict="CLOSED" if integ["status"] != "VALID" else "STILL_OPEN")
if want("live_lag_not_judged"):
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(60):
        ring.push_scan(T0 + i * 100_000_000, synth.scan_at(Proom, *TRUTH_ROOM, rng=i))
        ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
    t_req = T0 + 10 * 100_000_000
    cap, v, why = ring.capture(t_req, "odom_header", 1.0, str(room))
    res = {}
    for ml in (None, 1.0):
        _, r = req3(room, ID_ROOM, source="live", t_ns=t_req, max_lag_s=ml)
        res[str(ml)] = EV.freshness_eng(r, cap, Budget.relative(45.0))["status"]
    rec("live_lag_not_judged", "R-V2-01", "function (RingSource + evidence.freshness_eng)",
        expect="capture 4.9 s behind the newest buffered data is not reported VALID-fresh",
        observed={"lag_s": cap.integrity.get("lag_s"), "freshness_by_max_lag": res},
        verdict="CLOSED" if "VALID" not in res.values() else "STILL_OPEN",
        note="without a CAL threshold the status is UNKNOWN (not VALID); see R-V2-05 for what the client does with UNKNOWN")

if want("protocol_old_client"):
    import contextlib, io
    from nexwar_loc3d.worker import serve

    class NoEngine:
        def handle(self, r, s):
            return {"schema": "loc3d/3", "req_id": r.req_id, "status": "done", "forms": {}}

        def close(self):
            pass
    d2, _ = req3(room, ID_ROOM, rid="v3-live", source="live")
    lines = [json.dumps({"schema": "u3-shadow/1", "req_id": "old1"}), json.dumps({"req_id": "nos"}), "garbage{",
             json.dumps({"schema": "loc3d/2", "req_id": "v2", "map_dir": str(room), "map_digest": "d",
                         "capture": {"source": "bag", "bag": "/b", "t_ns": 1, "t_kind": "bag"}}),
             json.dumps(d2)]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        serve(lines, NoEngine(), {})
    outs = [json.loads(x) for x in buf.getvalue().splitlines()]
    from nexwar_agent.shadow3d import Loc3DProvider
    pr = Loc3DProvider(["true"])
    legacy = pr.parse({"schema": "loc3d/2", "status": "done", "forms": {}})
    rec("protocol_old_client", "R-V2-01", "function (worker.serve + Loc3DProvider.parse)",
        expect="old / unknown requests voided and the loop continues; old-schema replies not evidence",
        observed={"replies": [(o.get("req_id"), o.get("status"), o.get("void")) for o in outs],
                  "legacy_reply": (legacy.decision, legacy.void)},
        verdict="CLOSED" if all(o["status"] == "void" for o in outs) and legacy.void == "unsupported_schema" else "STILL_OPEN")

# ================================================================== R-V2-05 result semantics
if want("L_unavailable_S_main") or want("evidence_unknown_still_accept"):
    from nexwar_agent.shadow3d import Loc3DProvider
    warm(eng, room, ID_ROOM)
    pr = Loc3DProvider(["true"])
if want("L_unavailable_S_main"):
    dreq, r = req3(room, ID_ROOM, rid="moving", forms=("S", "L"))
    out = eng.handle(r, Src(Proom, TRUTH_ROOM, moving=True))
    res = pr.parse(out, req=dreq, received_ns=time.monotonic_ns())
    fL, fS = out["forms"].get("L", {}), out["forms"].get("S", {})
    rec("L_unavailable_S_main", "R-V2-05", "engine + real client parse",
        expect="owner: L primary, S candidate/diagnostic only -> L unavailable must not make S the accepted main result",
        observed={"L_integrity": (fL.get("input_integrity") or {}).get("status"), "L_gate": fL.get("research_gate"),
                  "S_gate": (fS.get("research_gate") or {}).get("decision"), "S_seed": bool(fS.get("seed")),
                  "client_decision": res.decision, "client_pose": res.pose, "withheld": res.registration.get("withheld")},
        verdict="CONFIRMED" if (res.decision == "accept" and res.pose is not None) else "MEETS")
if want("evidence_unknown_still_accept"):
    # (a) live source, no CAL lag threshold -> freshness UNKNOWN; no native identity -> capture_physical UNKNOWN
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(40):
        t = T0 + i * 100_000_000
        ring.push_scan(t, synth.scan_at(Proom, *TRUTH_ROOM, rng=i), recv_ns=time.monotonic_ns())
        ring.push_odom(t, 0.0, 0.0, 0.0)
    t_req = T0 + 39 * 100_000_000
    dreq, r = req3(room, ID_ROOM, rid="live-unknown", source="live", t_ns=t_req, forms=("S", "L"))
    out = eng.handle(r, ring)
    res = pr.parse(out, req=dreq, received_ns=time.monotonic_ns())
    main = out["forms"].get("L") if (out["forms"].get("L") or {}).get("research_gate") else out["forms"].get("S")
    main = main or {}
    rec("evidence_unknown_still_accept:freshness_physical", "R-V2-05", "engine (live RingSource) + real client parse",
        expect="freshness UNKNOWN / capture_physical UNKNOWN must not yield a usable accept with pose",
        observed={"status": out["status"], "void": out.get("void"), "freshness": (main.get("freshness") or {}).get("status"),
                  "capture_physical": (main.get("capture_physical") or {}).get("status"),
                  "integrity": (main.get("input_integrity") or {}).get("status"),
                  "client_decision": res.decision, "client_pose": res.pose, "withheld": res.registration.get("withheld")},
        verdict="CONFIRMED" if (res.decision == "accept" and res.pose is not None) else "MEETS")
    # (b) identity evidence INCOMPLETE (no loc_session / backend_epoch in the request)
    dreq, r = req3(room, ID_ROOM, rid="no-session", forms=("S", "L"), drop_ident=("loc_session", "backend_epoch"))
    out = eng.handle(r, Src(Proom, TRUTH_ROOM))
    res = pr.parse(out, req=dreq, received_ns=time.monotonic_ns())
    rec("evidence_unknown_still_accept:identity_incomplete", "R-V2-05", "engine + real client parse",
        expect="identity evidence INCOMPLETE (result cannot be bound to a localisation session) -> no usable accept",
        observed={"identity": (out.get("identity") or {}).get("status"), "client_decision": res.decision,
                  "client_pose": res.pose},
        verdict="CONFIRMED" if (res.decision == "accept" and res.pose is not None) else "MEETS")
    # (c) search incomplete (T5 not configured) -> worker gate vs client
    e5 = U3Engine(bbs_cli=None, bbs_cli2=None, cache=ROOT / "cache5", threads=2)
    warm(e5, room, ID_ROOM)
    dreq, r = req3(room, ID_ROOM, rid="no-t5", forms=("S",))
    out = e5.handle(r, Src(Proom, TRUTH_ROOM))
    e5.close()
    res = pr.parse(out, req=dreq, received_ns=time.monotonic_ns())
    fS = out["forms"]["S"]
    rec("evidence_unknown_still_accept:search_incomplete", "R-V2-05", "engine + real client parse",
        expect="search INCOMPLETE -> no accept, no pose, no seed (client and raw worker output)",
        observed={"search": fS["search"]["status"], "worker_gate": (fS.get("research_gate") or {}).get("decision"),
                  "worker_seed": bool(fS.get("seed")), "client_decision": res.decision, "client_pose": res.pose},
        verdict=("MEETS" if res.decision != "accept" and res.pose is None and not fS.get("seed") else "CONFIRMED"),
        note="raw worker form still carries research_gate.decision; client maps it to no_result")

if want("t5_window_semantics"):
    warm(eng, hall, ID_HALL)
    truth = (124.0, 4.0, 0.0)
    for tag, prior, radius, yh in (("hall_truth_in_window", (126.5, 4.0, 0.0), 3.0, YH_DEFAULT),
                                   ("hall_truth_in_window_r5", (128.5, 4.0, 0.0), 5.0, YH_DEFAULT)):
        out, f, sm = local_case("t5win", hall, ID_HALL, Ph, truth, prior, radius, yh)
        t5 = ((f.get("search") or {}).get("per_source") or {}).get("T5") or {}
        nat = t5.get("native") or {}
        bbs_pose = nat.get("pose")
        rec("t5_window_semantics:" + tag, "R-V2-05", "engine + bbs_cli2 (built by RES from DEV source)",
            expect="T5 in window mode either returns an in-window candidate, or EMPTY only after a complete search",
            observed={"t5_status": t5.get("status"), "t5_complete": t5.get("complete"), "t5_window_check": t5.get("window_check"),
                      "bbs_best_pose": bbs_pose, "bbs_ms": nat.get("ms"),
                      "bbs_best_dist_from_window_center": None if not bbs_pose else round(math.hypot(bbs_pose[0] - prior[0], bbs_pose[1] - prior[1]), 2),
                      "search": sm.get("search"), "position": sm.get("position"), "err_m": sm.get("err_m")},
            verdict=("CONFIRMED" if (t5.get("complete") and (t5.get("window_check") or {}).get("kept") == 0
                                     and (t5.get("window_check") or {}).get("out_of_window", 0) > 0) else "MEETS"),
            note="CONFIRMED here = T5 counted complete while its only returned candidate lies outside the window")
    warm(eng, room, ID_ROOM)
    out, f, sm = local_case("t5win-empty", room, ID_ROOM, Proom, TRUTH_ROOM, (3.0, 15.0, 0.0), 2.0, YH_DEFAULT)
    t5 = ((f.get("search") or {}).get("per_source") or {}).get("T5") or {}
    rec("t5_window_semantics:room_wrong_window", "R-V2-05", "engine + bbs_cli2",
        expect="window with no matching place: EMPTY (complete, nothing >= score ratio) or OK-out-of-window; never TIMEOUT-as-EMPTY",
        observed={"t5_status": t5.get("status"), "t5_complete": t5.get("complete"),
                  "native": t5.get("native"), "window_check": t5.get("window_check"), "escalate": f.get("escalate")},
        verdict="MEETS" if not (t5.get("status") == "EMPTY" and (t5.get("native") or {}).get("timeout")) else "CONFIRMED")

# ================================================================== R-V2-02 consequence: verify-stage self window
if want("verify_stage_self_window"):
    # runtime _verify(): _sh_trust(a, pose) runs BEFORE _shadow_offer(...), so the verify-stage shadow query gets a
    # fresh prediction centred on the pose production just verified (age ~0, sigma_pos 0.3, sigma_yaw 3 deg) ->
    # window r = 3 + 3*0.3 = 3.9 m, yaw half = 10 + 3*3 = 19 deg. Case: production verified the WRONG identical bay.
    warm(eng, hall, ID_HALL)
    truth = (124.0, 4.0, 0.0)
    prod = (132.0, 4.0, 0.0)                          # production false accept: next identical bay, 8 m away
    _, r = req3(hall, ID_HALL, rid="self-win", level="local", window=(*prod, 3.9, 19.0))
    out = eng.handle(r, Src(Ph, truth))
    fL = out["forms"]["L"]
    _, r = req3(hall, ID_HALL, rid="self-glob", level="global")
    outg = eng.handle(r, Src(Ph, truth))
    fG = outg["forms"]["L"]
    smL, smG = form_summary(fL, truth, prod), form_summary(fG, truth)
    from nexwar_agent.shadow3d import Loc3DProvider
    rec("verify_stage_self_window", "R-V2-02", "engine (synthetic constructed truth); window = what runtime builds at verify stage",
        expect="the shadow must not confirm a production false accept merely because its window is centred on production's own answer",
        observed={"local_window_on_prod": {k: smL.get(k) for k in ("position", "seed", "gate", "escalate", "xy", "err_m")},
                  "global_same_input": {k: smG.get(k) for k in ("position", "seed", "gate", "xy", "err_m")}},
        verdict="CONFIRMED" if (smL.get("seed") and (smL.get("err_m") or 0) > 2.0) else "MEETS",
        note="seed at the production pose = shadow agrees with a wrong production answer (both_accept); the global query on the same input reports ambiguity")

# ================================================================== R-V2-04 map identity (worker side)
if want("snapshot_corruption"):
    from nexwar_loc3d.mapident import d81_digest, snapshot
    d = ROOT / "snapsrc"
    shutil.copytree(room, d)
    idd = ident_of(d, "synth-snap")
    cache = ROOT / "snapcache"
    s1 = snapshot(d, mi(idd), cache)
    f = s1.path / "floor.yaml"                         # small file; same size, mtime restored (bit rot / tamper)
    st = f.stat()
    os.chmod(s1.path, 0o700); os.chmod(f, 0o600)
    b = bytearray(f.read_bytes()); i = b.index(b"0.1"); b[i:i + 3] = b"0.2"
    f.write_bytes(bytes(b))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns)); os.chmod(f, 0o440); os.chmod(s1.path, 0o550)
    s2 = snapshot(d, mi(idd), cache)
    rec("snapshot_corruption", "R-V2-04", "function (real mapident.snapshot)",
        expect="a snapshot whose content no longer matches its D81 identity is not reused as verified",
        observed={"reused": s2.path == s1.path, "verified_full": s2.verified_full,
                  "snapshot_digest_now_matches_identity": d81_digest(s2.path) == idd["digest"], "same_inode": f.stat().st_ino == st.st_ino},
        verdict="CONFIRMED" if (d81_digest(s2.path) != idd["digest"] and s2.path == s1.path) else "MEETS",
        note="reuse is decided by (inode, size, mtime_ns) only; content changes that keep these (bit rot, mtime-restoring edit) pass")
    for p in [s1.path, *s1.path.rglob("*")]:
        try: os.chmod(p, 0o700)
        except OSError: pass

if want("warm_switch_and_same_name"):
    e6 = U3Engine(bbs_cli=None, bbs_cli2=None, cache=ROOT / "cache6", threads=2)
    dA = ROOT / "mapA"; shutil.copytree(room, dA)
    idA = ident_of(dA, "same-name")
    e6.warm(mi(idA), str(dA))                          # start warming A ...
    dB = ROOT / "mapB"; shutil.copytree(room, dB); (dB / "build.json").write_text('{"synthetic":"B"}')
    idB = ident_of(dB, "same-name")                    # same map_id / version, different content
    stB = e6.warm(mi(idB), str(dB), wait_s=300)        # ... switch while A is warming
    _, rA = req3(dA, idA, rid="after-switch-A", forms=("S",))
    outA = e6.handle(rA, Src(Proom, TRUTH_ROOM))
    _, rB = req3(dB, idB, rid="after-switch-B", forms=("S",))
    outB = e6.handle(rB, Src(Proom, TRUTH_ROOM))
    # same-name content change in place: dir A edited after its identity was issued, request still carries idA
    e7 = U3Engine(bbs_cli=None, bbs_cli2=None, cache=ROOT / "cache7", threads=2)
    (dA / "build.json").write_text('{"synthetic":"A-edited"}')
    st7 = e7.warm(mi(idA), str(dA), wait_s=300)
    e6.close(); e7.close()
    rec("warm_switch_and_same_name", "R-V2-04", "engine",
        expect="map changed during warm-up: old map's warm discarded, old-identity request not served; "
               "same-name dir edited in place: old identity rejected on a fresh warm",
        observed={"warm_B": stB, "req_A_after_switch": [outA["status"], outA.get("void")],
                  "req_B": [outB["status"], outB.get("void")], "fresh_warm_old_id_on_edited_dir": st7},
        verdict="MEETS" if (outA["status"] == "void" and outB["status"] == "done" and st7 == "map_mismatch") else "CONFIRMED")

eng.close()
A.out.parent.mkdir(parents=True, exist_ok=True)
with A.out.open("w") as fh:
    for r in ROWS:
        fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
shutil.rmtree(ROOT, ignore_errors=True)
