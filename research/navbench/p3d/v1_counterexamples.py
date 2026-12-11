#!/usr/bin/env python3
"""3D P0 engineering verification V1 (prereg p3d-prereg.md §5): research-side counterexamples against the FIXED DEV code
d3d-p0-20261211@45cddf47 (imported read-only from a research detached worktree; PYTHONDONTWRITEBYTECODE=1).

Every case states its EXPECTED behaviour (what DEV claims / what the directive requires) BEFORE running, then records
what the DEV code actually did. Synthetic maps / sources only (constructed truth); component-level cases are labelled
`level: component` -- they exercise the real DEV classes, they are NOT the production chain.
Usage: v1_counterexamples.py DEV_WORKTREE OUT_JSONL [--bbs-cli PATH] [--only a,b]
"""
from __future__ import annotations

import argparse, asyncio, json, math, os, shutil, sys, tempfile, time
from pathlib import Path

import numpy as np

ap = argparse.ArgumentParser()
ap.add_argument("dev", type=Path)
ap.add_argument("out", type=Path)
ap.add_argument("--bbs-cli", default=None)
ap.add_argument("--only", default="")
A = ap.parse_args()
sys.path.insert(0, str(A.dev / "packages/loc3d/tests"))
import synth  # noqa: E402  (DEV synthetic-world helpers: constructed truth)
from nexwar_loc3d import engine as ENG  # noqa: E402
from nexwar_loc3d import evidence as EV  # noqa: E402
from nexwar_loc3d.engine import U3Engine  # noqa: E402
from nexwar_loc3d.mapmodel import manifest_digest  # noqa: E402
from nexwar_loc3d.protocol import SCHEMA, parse_request  # noqa: E402
from nexwar_loc3d.query import Capture, Frame, OdomSample  # noqa: E402
from nexwar_loc3d.sources import RingSource  # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix="p3dv1-"))
ROWS: list[dict] = []
ONLY = set(filter(None, A.only.split(",")))


def rec(case, level, expect, observed, verdict, **kw):
    r = {"case": case, "level": level, "expect": expect, "observed": observed, "verdict": verdict, **kw}
    ROWS.append(r)
    print(json.dumps(r, ensure_ascii=False, default=str)[:600], flush=True)


def want(case):
    return not ONLY or case in ONLY


class Src:
    """constructed-truth window: n frames, odometry still (or moving)"""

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


def req(map_dir, **kw):
    d = {"schema": SCHEMA, "req_id": kw.pop("req_id", "r1"), "map_dir": str(map_dir),
         "map_digest": kw.pop("digest", None) or manifest_digest(map_dir),
         "capture": {"source": "bag", "bag": "/synthetic", "t_ns": 10_000_000_000, "t_kind": "bag"},
         "loc_session": 1, "backend_epoch": "e1", "src_seq": 5, "attempt_id": "a1", "deadline_s": 120.0}
    d.update(kw)
    return parse_request(json.dumps(d))


# ------------------------------------------------------------------ worlds
def hall_world(L=240.0, W=8.0, period=8.0):
    """long hall, identical pillar pairs every `period` m on both walls -> many identical places (constructed)"""
    pts = []
    for x in np.arange(0, L + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((x, 0.0, z))
            pts.append((x, W, z))
    for y in np.arange(0, W + 1e-9, 0.1):
        for z in np.arange(0, 3.0 + 1e-9, 0.1):
            pts.append((0.0, y, z))
            pts.append((L, y, z))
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
    """same writer as synth.write_map, for another world (vectorised floor)"""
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


room, Proom = synth.write_map(ROOT / "room", "room")
TRUTH_ROOM = (12.0, 9.0, math.radians(35.0))

# ------------------------------------------------------------------ item 2: local relocalisation
if any(want(c) for c in ("local_topk_truncation", "local_outside_radius", "local_topk_hard", "local_escape")):
    eng = U3Engine(bbs_cli=A.bbs_cli, cache=ROOT / "cache", threads=4)
if want("local_topk_truncation"):
    hall, Ph = write_world(ROOT / "hall", hall_world())
    truth = (124.0, 4.0, 0.0)                     # between pillars at 120 / 128; hall ends > 30 m away (unseen)
    prior, radius = (126.5, 4.0, 0.0), 3.0        # truth is 2.5 m from the prior: INSIDE the local radius
    out = eng.handle(req(hall, level="local", prior=list(prior), local_radius_m=radius, forms=["L"]),
                     Src(Ph, truth))
    f = out["forms"].get("L", {})
    pos = f.get("position", {})
    err = math.hypot(pos.get("x", math.nan) - truth[0], pos.get("y", math.nan) - truth[1]) if pos.get("x") is not None else None
    kept = ((f.get("search") or {}).get("local") or {}).get("kept")
    from nexwar_loc3d.mapmodel import MapModel
    from nexwar_loc3d.query import build_query
    m = MapModel(hall)
    q, _ = build_query(Src(Ph, truth).capture(10_000_000_000, "bag", 1.0, str(hall))[0], "L")
    Tt, inl_truth, _ = m.refine(q.Q, m.T_of(*truth[:2], 0.0))
    rec("local_topk_truncation", "engine (synthetic constructed truth)",
        expect="level=local with the correct pose 2.5 m from the prior (inside radius 3 m): a local search should find it "
               "(err <= 0.5 m) or report that no global candidate survived the filter",
        observed={"status": out.get("status"), "kept_before_after": kept, "err_m": None if err is None else round(err, 3),
                  "engine_inlier": pos.get("inlier"), "inlier_refined_from_truth": round(inl_truth, 3),
                  "search_status": (f.get("search") or {}).get("status"),
                  "research_gate": (f.get("research_gate") or {}).get("decision")},
        verdict=("CONFIRMED" if (err is None or err > 0.5) else "MEETS"),
        note="kept = [global candidates before, after the radius filter] per source; PRIOR = the prior itself as seed")
if want("local_outside_radius"):
    prior, radius = (3.0, 15.0, 0.0), 2.0          # DEV's own wrong-prior case (test_局部重定位_只筛候选_先验作种子)
    out = eng.handle(req(room, level="local", prior=list(prior), local_radius_m=radius, forms=["L"]),
                     Src(Proom, TRUTH_ROOM))
    f = out["forms"]["L"]
    pos = f["position"]
    dprior = math.hypot(pos["x"] - prior[0], pos["y"] - prior[1])
    flag = [k for k, v in f.items() if isinstance(v, dict) and "radius" in json.dumps(v.get("reason", ""))]
    rec("local_outside_radius", "engine (synthetic)",
        expect="a local result outside the local radius is flagged (not presented as a local solution)",
        observed={"dist_from_prior_m": round(dprior, 3), "radius_m": radius, "position_status": pos["status"],
                  "search_status": f["search"]["status"], "research_gate": f["research_gate"]["decision"],
                  "any_radius_flag": flag},
        verdict="CONFIRMED" if (dprior > radius and not flag) else "MEETS")

if want("local_topk_hard"):
    hall, Ph = write_world(ROOT / "hall", hall_world()) if not (ROOT / "hall").exists() else (ROOT / "hall", hall_world()[0])
    truth = (124.0, 4.0, 0.0)
    for tag, prior, radius in (("prior_4.5m_off", (128.5, 4.0, 0.0), 5.0),
                               ("prior_yaw40_off", (125.0, 4.0, 40.0), 3.0)):
        out = eng.handle(req(hall, level="local", prior=list(prior), local_radius_m=radius, forms=["L"]),
                         Src(Ph, truth))
        f = out["forms"].get("L", {})
        pos = f.get("position", {})
        err = math.hypot(pos["x"] - truth[0], pos["y"] - truth[1]) if pos.get("x") is not None else None
        rec("local_topk_hard:" + tag, "engine (synthetic constructed truth)",
            expect=f"correct pose inside the local radius ({radius} m) of the prior -> found (err <= 0.5 m)",
            observed={"status": out.get("status"), "kept_before_after": f.get("search", {}).get("local", {}).get("kept"),
                      "err_m": None if err is None else round(err, 3), "pos": [pos.get("x"), pos.get("y")],
                      "search_status": f.get("search", {}).get("status"),
                      "research_gate": f.get("research_gate", {}).get("decision")},
            verdict="CONFIRMED" if (err is None or err > 0.5) else "MEETS")
if want("local_escape"):
    for tag, prior, radius in (("room_prior_2.5m_east_r2", (14.5, 9.0, 35.0), 2.0),
                               ("room_prior_2.5m_north_r2", (12.0, 11.5, 35.0), 2.0)):
        out = eng.handle(req(room, level="local", prior=list(prior), local_radius_m=radius, forms=["L"]),
                         Src(Proom, TRUTH_ROOM))
        f = out["forms"]["L"]
        pos = f["position"]
        dprior = math.hypot(pos["x"] - prior[0], pos["y"] - prior[1])
        # a flag = any field outside the request echo (search.local / per_source ranges) and the fixed 10 m coverage radius
        # that says the result left the local radius. Plain substring "radius" also matches those config echoes
        # (first run of this case did that and was a false MEETS; kept in v1_cx_local2.jsonl, superseded by this check).
        def _flags(o, path=""):
            if isinstance(o, dict):
                for k, v in o.items():
                    yield from _flags(v, f"{path}.{k}")
            elif isinstance(o, list):
                for i, v in enumerate(o):
                    yield from _flags(v, f"{path}[{i}]")
            elif (isinstance(o, str) and any(w in o for w in ("radius", "半径", "越出", "超出", "outside"))
                  and not path.startswith(".search.local") and ".range." not in path):
                yield path
            elif path.endswith("radius_m") and not (path.startswith(".search") or "coverage" in path):
                yield path
        txt = " ".join(_flags(f))
        rec("local_escape:" + tag, "engine (synthetic constructed truth)",
            expect="refined result outside the local radius is flagged / not reported as a local solution",
            observed={"dist_from_prior_m": round(dprior, 3), "radius_m": radius,
                      "err_m": round(math.hypot(pos["x"] - TRUTH_ROOM[0], pos["y"] - TRUTH_ROOM[1]), 3),
                      "position_status": pos["status"], "search_status": f["search"]["status"],
                      "research_gate": f["research_gate"]["decision"],
                      "out_of_radius_flags": txt, "seed_emitted": bool(f.get("seed"))},
            verdict="CONFIRMED" if (dprior > radius and not txt) else "MEETS")

# ------------------------------------------------------------------ item 4: deadline clock, T5 wait
if want("deadline_wallclock_forward") or want("deadline_wallclock_backward"):
    eng2 = U3Engine(bbs_cli=None, cache=ROOT / "cache2", threads=2)
    eng2.handle(req(room, forms=["S"], req_id="warm"), Src(Proom, TRUTH_ROOM))       # map loaded once
    real = time.time
if want("deadline_wallclock_forward"):
    calls = {"n": 0}

    def jump_fwd():
        calls["n"] += 1
        return real() + (0 if calls["n"] == 1 else 300.0)          # NTP step +300 s right after the request starts
    ENG.time.time = jump_fwd
    t0 = time.monotonic()
    try:
        out = eng2.handle(req(room, forms=["S"], req_id="fwd", deadline_s=120.0), Src(Proom, TRUTH_ROOM))
    finally:
        ENG.time.time = real
    rec("deadline_wallclock_forward", "engine (synthetic, injected wall-clock step)",
        expect="deadline 120 s on the monotonic clock: a +300 s wall-clock step must not void a request that took "
               f"{'~1'} s", observed={"status": out["status"], "void": out.get("void"), "reason": out.get("reason"),
                                     "monotonic_s": round(time.monotonic() - t0, 2)},
        verdict="CONFIRMED" if out["status"] == "void" else "MEETS")
if want("deadline_wallclock_backward"):
    calls = {"n": 0}

    def jump_back():
        calls["n"] += 1
        return real() - (0 if calls["n"] == 1 else 3600.0)
    ENG.time.time = jump_back
    t0 = time.monotonic()
    try:
        out = eng2.handle(req(room, forms=["S", "L"], req_id="back", deadline_s=0.1), Src(Proom, TRUTH_ROOM))
    finally:
        ENG.time.time = real
    took = time.monotonic() - t0
    fr = {k: (v.get("freshness") or {}).get("status") for k, v in out.get("forms", {}).items()}
    rec("deadline_wallclock_backward", "engine (synthetic, injected wall-clock step)",
        expect="deadline 0.1 s: a request that really takes > 0.1 s must stop at the next stage boundary (void timeout)",
        observed={"status": out["status"], "monotonic_s": round(took, 2), "freshness": fr},
        verdict="CONFIRMED" if (out["status"] == "done" and took > 0.1) else "MEETS")
if want("t5_hang_overruns_deadline"):
    fake = ROOT / "bbs_hang.sh"
    fake.write_text("#!/bin/sh\nexec sleep 1000\n")
    fake.chmod(0o755)
    eng3 = U3Engine(bbs_cli=str(fake), cache=ROOT / "cache3", threads=2)
    eng3.handle(req(room, forms=["S"], req_id="warm3", deadline_s=0.5), Src(Proom, TRUTH_ROOM))   # load map
    t0 = time.monotonic()
    out = eng3.handle(req(room, forms=["S"], req_id="hang", deadline_s=3.0), Src(Proom, TRUTH_ROOM))
    took = time.monotonic() - t0
    p = eng3._t5._p if eng3._t5 is not None else None
    alive = p is not None and p.poll() is None
    eng3.close()
    rec("t5_hang_overruns_deadline", "engine (synthetic, hung bbs_cli stand-in)",
        expect="overall deadline 3 s: the request returns void within ~deadline + one stage, T5 child killed",
        observed={"status": out["status"], "void": out.get("void"), "reason": out.get("reason"),
                  "monotonic_s": round(took, 1), "t5_child_alive_after": alive},
        verdict="CONFIRMED" if took > 10.0 else "MEETS",
        note="engine passes T5 tmo = remaining deadline but waits for its reply up to tmo + 60 s (_readline_timeout)")

# ------------------------------------------------------------------ item 4: Shadow3D revocation (component)
if want("shadow_change_without_offer") or want("shadow_ABA_with_offers") or want("shadow_same_ref_new_digest"):
    from nexwar_agent import shadow3d as SH

    class Slow:
        name, hard_timeout_s = "stub", 5.0

        def __init__(self):
            self.killed = 0

        async def evaluate(self, q):
            await asyncio.sleep(0.4)
            return SH.ShadowResult(provider="stub", proxy=True, decision="accept", pose=(1.0, 2.0, 0.0))

        def kill(self):
            self.killed += 1

    def mkq(i, mref=("hall", "1"), sess=1, digest="D1"):
        return SH.ShadowQuery(qid=f"q{i}", wall_ms=0, mono_s=0.0, map_ref=mref, map_dir="/nonexistent",
                              loc_session=sess, src_epoch="e1", src_seq=i, candidate=(1.0, 2.0, 0.0),
                              candidate_gen=i, prod_verify_ok=False, prod_verify_why="", prod_ambiguous=False,
                              prod_detail_json="{}", prod_committed=False, prod_verify_s=0.0, icp_quality=None,
                              stage="verify", outcome="rejected", attempt_id=f"a{i}", bag_id="/b",
                              capture_sensor_ns=1, align_err_s=0.0, map_digest=digest)

    async def scenario(kind):
        prov = Slow()
        d = ROOT / f"sh_{kind}"
        sh = SH.Shadow3D(prov, d)
        sh.offer(mkq(1))
        await asyncio.sleep(0.1)
        if kind == "aba":
            sh.offer(mkq(2, mref=("other", "1")))
            sh.offer(mkq(3))
        elif kind == "digest":
            sh.offer(mkq(2, digest="D2"))               # same map_ref + session, different content digest
        # kind == "none": the runtime's map / session changes A->B->A with no hook firing: nothing reaches the shadow
        await asyncio.sleep(1.5)
        await sh.close()
        rows = [json.loads(x) for f in sorted(d.glob("*.jsonl")) for x in f.read_text().splitlines()]
        return rows, dict(sh.stats), prov.killed

    for case, kind, expect in (
            ("shadow_change_without_offer", "none",
             "map or session changed (and restored) while q1 was computing -> q1 discarded (DEV D06: superseded/revoked)"),
            ("shadow_ABA_with_offers", "aba", "A->B->A reported through offers while q1 computes -> q1 revoked"),
            ("shadow_same_ref_new_digest", "digest",
             "same map_ref, different map content digest while q1 computes -> q1 revoked / superseded")):
        if not want(case):
            continue
        rows, st, killed = asyncio.run(scenario(kind))
        r1 = [r for r in rows if r["query"]["qid"] == "q1"]
        disc = r1[0]["discard"] if r1 else None
        rec(case, "component (real Shadow3D class, stub provider; NOT the production chain)", expect=expect,
            observed={"q1_discard": disc, "q1_agree": r1[0]["agree"] if r1 else None, "stats": st, "kill_calls": killed},
            verdict=("MEETS" if disc else ("CONFIRMED" if kind == "digest" else "CONFIRMED_COMPONENT")),
            note=("Shadow3D only learns of a change through offer(); runtime offers only at find/reloc/commit_wait/verify "
                  "hooks (no hook on map switch / session change) -> production-chain impact needs real logs"
                  if kind == "none" else ""))

# ------------------------------------------------------------------ item 5: D63 vs D81 digest binding
if want("digest_binding"):
    from nexwar_contract.digest import tree_sha256
    from nexwar_agent import shadow3d as SH
    d = ROOT / "dig"
    shutil.copytree(room, d)
    base = (manifest_digest(d), tree_sha256(d, skip="__none__"), SH.map_digest(str(d)))
    res = {}
    for label, fn, data in (("prior.mm", "prior.mm", b"x" * 64), ("coverage.json", "coverage.json", b"{}"),
                            ("build.json", "build.json", b'{"synthetic":"changed"}')):
        p = d / fn
        old = p.read_bytes() if p.exists() else None
        p.write_bytes(data)
        res[label] = {"d63_changed": manifest_digest(d) != base[0], "d81_tree_changed": tree_sha256(d, skip="__none__") != base[1]}
        if old is None:
            p.unlink()
        else:
            p.write_bytes(old)
    # agent-side digest cache keyed by (size, mtime_ns): same-size content change with restored mtime
    pcd = d / "superlio_map.pcd"
    st = pcd.stat()
    b = bytearray(pcd.read_bytes())
    b[-5] = (b[-5] + 1) % 256
    pcd.write_bytes(bytes(b))
    os.utime(pcd, ns=(st.st_atime_ns, st.st_mtime_ns))
    res["agent_cache_same_size_mtime"] = {"agent_digest_changed": SH.map_digest(str(d)) != base[2],
                                         "worker_digest_changed": manifest_digest(d) != base[0]}
    bad = res["prior.mm"]["d81_tree_changed"] and not res["prior.mm"]["d63_changed"]
    rec("digest_binding", "function (real DEV digest functions on a synthetic map dir)",
        expect="one map identity: a change that D81 sees as a different map is also a different map for the 3D shadow, "
               "or the two digests are explicitly bound", observed=res,
        verdict="CONFIRMED" if bad else "MEETS",
        note="D63/loc3d digest covers 5 files (superlio_map.pcd, floor.pgm/yaml, frames.json, build.json); "
             "D81 tree_sha256/v1 covers the whole map dir; no field binds them")

# ------------------------------------------------------------------ item 1: input integrity / freshness (live ring)
if want("stuck_driver_same_content") or want("live_lag_not_judged"):
    pts = synth.scan_at(Proom, *TRUTH_ROOM, rng=0)
if want("stuck_driver_same_content"):
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(30):                              # 3 s at 10 Hz: IDENTICAL point cloud, fresh increasing stamps
        ring.push_scan(T0 + i * 100_000_000, pts)
        ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
    cap, v, why = ring.capture(T0 + 29 * 100_000_000, "odom_header", 1.0, str(room))
    from nexwar_loc3d.query import motion_proof
    t0 = cap.t_end_ns - int(1e9)
    mok, mwhy, mdet = motion_proof(cap.odom, t0, cap.t_end_ns, max_move=0.05, max_rot_deg=2.0, max_gap_s=0.25)
    integ = EV.integrity(cap, "L", mok, mwhy, mdet, 0.25)
    rec("stuck_driver_same_content", "function (real RingSource + evidence.integrity)",
        expect="a driver re-publishing the same cloud with fresh stamps is not VALID input",
        observed={"integrity": integ["status"], "n_frames": cap.integrity.get("n_frames")},
        verdict="RISK_REPRODUCED" if integ["status"] == "VALID" else "MEETS",
        note="DEV's integrity list (frames, gaps, seq, negative stamp, resend = equal stamp, reorder) does not claim content "
             "freshness; same class as R83 C7 / R89 C12")
if want("live_lag_not_judged"):
    ring = RingSource()
    T0 = 5_000_000_000
    for i in range(60):                              # 6 s buffer
        ring.push_scan(T0 + i * 100_000_000, synth.scan_at(Proom, *TRUTH_ROOM, rng=i))
        ring.push_odom(T0 + i * 100_000_000, 0.0, 0.0, 0.0)
    t_req = T0 + 10 * 100_000_000                    # capture 4.9 s older than the newest data in the ring
    cap, v, why = ring.capture(t_req, "odom_header", 1.0, str(room))
    r = req(room, capture={"source": "live", "t_ns": t_req, "t_kind": "odom_header"})
    fr = EV.freshness(r, cap, 0.0, 0.5, 45.0)
    rec("live_lag_not_judged", "function (real RingSource + evidence.freshness)",
        expect="live capture far behind the newest buffered data is not reported VALID-fresh",
        observed={"capture_void": v, "lag_s": None if cap is None else cap.integrity.get("lag_s"), "freshness": fr["status"]},
        verdict="RISK_REPRODUCED" if fr["status"] == "VALID" else "MEETS",
        note="lag is recorded, not judged; DEV lists 'buffer lag' as reported, not as a criterion")

# ------------------------------------------------------------------ item 1: protocol / old clients
if want("protocol_old_client"):
    import io, contextlib
    from nexwar_loc3d.worker import serve

    class NoEngine:
        def handle(self, r, s):
            return {"schema": SCHEMA, "req_id": r.req_id, "status": "done", "forms": {}}

        def close(self):
            pass
    lines = [json.dumps({"schema": "u3-shadow/1", "req_id": "old1"}), json.dumps({"req_id": "nos"}), "garbage{",
             json.dumps({"schema": SCHEMA, "req_id": "x", "map_dir": "/m", "map_digest": "d",
                         "capture": {"source": "live", "t_ns": 1}})]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        serve(lines, NoEngine(), {})
    outs = [json.loads(x) for x in buf.getvalue().splitlines()]
    from nexwar_agent.shadow3d import Loc3DProvider
    pr = Loc3DProvider(["true"])
    legacy_reply = pr.parse({"schema": "u3-shadow/1", "decision": "accept"})
    rec("protocol_old_client", "function (real worker.serve + Loc3DProvider.parse)",
        expect="old / unknown requests voided, process continues; old-schema replies not used as evidence",
        observed={"replies": [(o.get("req_id"), o.get("status"), o.get("void")) for o in outs],
                  "legacy_reply_parsed": (legacy_reply.decision, legacy_reply.void)},
        verdict="MEETS" if all(o["status"] == "void" for o in outs) and legacy_reply.void == "unsupported_schema" else "CONFIRMED")

A.out.parent.mkdir(parents=True, exist_ok=True)
with A.out.open("w") as f:
    for r in ROWS:
        f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
shutil.rmtree(ROOT, ignore_errors=True)
