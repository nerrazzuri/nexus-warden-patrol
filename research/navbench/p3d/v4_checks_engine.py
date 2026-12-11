#!/usr/bin/env python3
"""3D P0 round-4 r4-check, engine side (prereg s7). Minimal checks on DEV d3d-p0-r4@8a0d0610 claims that the
frozen v2 cases cannot see. Worlds / Src / request builder are copied verbatim from v2_retest_engine.py (9513ffdd);
the only addition is Src(native=True), which fills capture.integrity["native"] per DEV sources.native_facts()
(the driver contract), to remove the incidental capture_physical=UNKNOWN blocker.
Usage: v4_checks_engine.py DEV_WT OUT_JSONL --bbs-cli2 PATH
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

class NSrc(Src):
    def __init__(self, *a, native=True, **k):
        super().__init__(*a, **k)
        self.native = native

    def capture(self, t_ns, t_kind, local_s, map_dir):
        cap, e1, e2 = super().capture(t_ns, t_kind, local_s, map_dir)
        if self.native:
            cap.integrity["native"] = {"available": True, "restamped": 0, "sensor_seq_not_increasing": 0,
                                       "driver_boots": 1, "fields_missing": 0}
        return cap, e1, e2


def eng_view(f, truth=None):
    pos = f.get("position") or {}
    xy = [pos.get("x"), pos.get("y")] if pos.get("x") is not None else None
    e = f.get("engineering") or {}
    return {"position": pos.get("status"), "xy": xy,
            "err_m": None if xy is None or truth is None else round(math.hypot(xy[0] - truth[0], xy[1] - truth[1]), 2),
            "gate": (f.get("research_gate") or {}).get("decision"), "seed": f.get("seed") is not None,
            "usable": e.get("usable"), "blockers": e.get("blockers"), "uniqueness": e.get("uniqueness"),
            "capture_physical": (f.get("capture_physical") or {}).get("status"),
            "search": {k: (f.get("search") or {}).get(k) for k in ("status", "config", "applicable", "complete_sources")},
            "T5": ((f.get("per_source") or {}).get("T5") or {}).get("status") if isinstance(f.get("per_source"), dict) else None,
            "escalate": f.get("escalate")}


if want("e1"):
    hall, Ph = write_world(ROOT / "hall", hall_world())
    ID = ident_of(hall, "synth-hall")
    eng = U3Engine(bbs_cli=None, bbs_cli2=A.bbs_cli2, cache=ROOT / "cache", threads=4)
    warm(eng, hall, ID)
    truth, prod = (124.0, 4.0, 0.0), (132.0, 4.0, 0.0)
    out = {}
    for nat in (False, True):
        k = "native" if nat else "no_native"
        _, r = req3(hall, ID, rid=f"w-prod-{k}", level="local", window=(*prod, 3.9, 19.0))
        out[f"local_window_on_wrong_prod[{k}]"] = eng_view(eng.handle(r, NSrc(Ph, truth, native=nat))["forms"]["L"], truth)
        _, r = req3(hall, ID, rid=f"w-truth-{k}", level="local", window=(*truth, 3.9, 19.0))
        out[f"local_window_on_truth[{k}] (control)"] = eng_view(eng.handle(r, NSrc(Ph, truth, native=nat))["forms"]["L"], truth)
        _, r = req3(hall, ID, rid=f"g-{k}", level="global")
        out[f"global[{k}]"] = eng_view(eng.handle(r, NSrc(Ph, truth, native=nat))["forms"]["L"], truth)
    _, r = req3(hall, ID, rid="cons", level="consistency", op="check", pose=prod)
    oc = eng.handle(r, NSrc(Ph, truth, native=True))
    fc = oc["forms"].get("L") or {}
    out["consistency_check_on_wrong_prod"] = {"status": oc.get("status"), "keys": sorted(fc.keys()),
                                              "seed": fc.get("seed"), "gate": fc.get("research_gate"),
                                              "engineering": fc.get("engineering"),
                                              "check": fc.get("check") or fc.get("consistency")}
    eng.close()
    wp = out["local_window_on_wrong_prod[native]"]
    rec("r4:8m_window_with_native_capture", "item3/item4", "engine (constructed truth, hall 8 m period)",
        expect="runtime no longer windows the verify stage; engine-level: what a local window on a wrong anchor returns once capture_physical is VALID",
        observed=out,
        verdict="RISK_RESIDUAL" if wp["seed"] or wp["usable"] else "MEETS",
        note="DEV self-declared B3 residual: local uniqueness is window_only; anchor from a production false accept is found again")

if want("e2"):
    from nexwar_loc3d.mapident import d81_digest, snapshot
    _room = synth.write_map(ROOT / "room", "room")
    room = _room[0] if isinstance(_room, tuple) else _room
    d = ROOT / "snapsrc"; shutil.copytree(room, d)
    idd = ident_of(d, "synth-snap"); cache = ROOT / "snapcache"
    s1 = snapshot(d, mi(idd), cache)
    s1b = snapshot(d, mi(idd), cache)
    f = s1.path / "floor.yaml"; st = f.stat()
    os.chmod(s1.path, 0o700); os.chmod(f, 0o600)
    b = bytearray(f.read_bytes()); i = b.index(b"0.1"); b[i:i + 3] = b"0.2"; f.write_bytes(bytes(b))
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns)); os.chmod(f, 0o440); os.chmod(s1.path, 0o550)
    t0 = time.monotonic(); s2 = snapshot(d, mi(idd), cache); dt = time.monotonic() - t0
    rec("r4:snapshot_rebuild", "item3", "function (real mapident.snapshot)",
        expect="intact reload -> reused; corrupted (stat kept) -> not reused, rebuilt, digest matches identity",
        observed={"intact_reload_reused": s1b.reused, "corrupted_reload_reused": s2.reused,
                  "rebuilt_digest_ok": d81_digest(s2.path) == idd["digest"], "reload_s": round(dt, 3)},
        verdict="MEETS" if (s1b.reused and not s2.reused and d81_digest(s2.path) == idd["digest"]) else "STILL_OPEN")
    for p in [s2.path, *s2.path.rglob("*")]:
        try: os.chmod(p, 0o700)
        except OSError: pass

A.out.parent.mkdir(parents=True, exist_ok=True)
with A.out.open("w") as fh:
    for r in ROWS:
        fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
