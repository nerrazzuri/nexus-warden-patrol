#!/usr/bin/env python3
"""R90 round 2 (Phase 7A.1): runtime-composition contract probes against DEV D81 ActivationController
(dev 2c4bf42b) + backend_select, with a RES-written stand-in discovery source / launcher (not DEV's test double).
Focus (owner round 2): implicit downgrade after READY, map change, TF change, old session / stale evidence,
evidence semantics (REV-7A1-04).  SYN only: simulated devices, never real M10 / RS-Airy identification.
Usage: PYTHONPATH=<dev>/packages/robot-agent/src:<dev>/packages/contract/src python -B r90_activation_probe.py OUT"""
from __future__ import annotations

import dataclasses, json, sys

from nexwar_agent import backend_activation as A
from nexwar_agent import backend_select as B
from nexwar_contract.backend_manifest import BackendHello, MapManifest

REG = {"schema": A.INSTALL_SCHEMA, "robot_model": "res-probe",
       "sensors": [
           {"sensor_id": "top", "model": "wheeltec-m10", "kind": "2d", "driver": "nexwar_d1edu.n10p",
            "identity_source": "install_registration",
            "device": {"usb_path": "pci-0:2:1.0", "vid_pid": "1a86:55d4"}, "topic": "/scan",
            "msg_type": B.MSG_SCAN, "frame_id": "laser", "rate_hz": [9, 11], "per_rev": [900, 1000],
            "rings": [1, 1], "mount": [0.1, 0, 0.35, 0, 0, 0], "calibration_id": "cal-2d"},
           {"sensor_id": "front", "model": "rs-airy", "kind": "3d", "driver": "rslidar_sdk",
            "device": {"ip": "192.168.1.200", "serial": "SN-A1"}, "topic": "/front_lidar", "msg_type": B.MSG_CLOUD,
            "frame_id": "front_lidar", "rate_hz": [9, 11], "per_rev": [20000, 120000], "rings": [96, 96],
            "mount": [0.3, 0, 0.1, 0, 0.5, 0], "calibration_id": "cal-3d"}],
       "configs": [{"name": "edu-m10", "sensors": ["top"], "backend": "nav2d", "validated": True},
                   {"name": "max-airy", "sensors": ["front"], "backend": "nav3d", "validated": True}]}
MAN2 = MapManifest("hall", "1", "2d", "nav2d", "tree_sha256/v1", "aa", ("cal-2d",))
MAN3 = MapManifest("estate", "4", "3d", "nav3d", "tree_sha256/v1", "bb", ("cal-3d",))


class Stand:
    def __init__(self, sensors):
        self.sensors, self.present, self.dead = sensors, [], set()
        self.manifest, self.hello, self.evidence = None, None, None
        self.tf, self.still, self.ev_kw, self.started, self.stops = ("tf", 1), False, {}, [], 0
        self.revokes = []
        self.tf_obs = {}                       # observation-side TF override (the registry stays untouched)

    def ob(self, sid, now):
        p = self.sensors[sid]
        return B.Observation(sensor_id=sid, driver=p.driver, device=p.device, topic=p.topic, msg_type=p.msg_type,
                             frame_id=p.frame_id, rate_hz=10.0, per_rev=984 if p.kind == "2d" else 50000,
                             rings=1 if p.kind == "2d" else 96, z_spread_m=0.0 if p.kind == "2d" else 3.0,
                             tf_mount=self.tf_obs.get(sid, p.mount), last_rx=now - (100.0 if sid in self.dead else 0.0))

    def snapshot(self, now):
        return A.Snapshot(tuple(self.ob(s, now) for s in self.present), self.manifest, False, self.hello,
                          self.evidence, None, self.tf, self.still)

    def start(self, backend, gen, cal):
        self.started.append((backend, gen))
        kind = "2d" if backend == "nav2d" else "3d"
        self.hello = BackendHello(backend, kind, gen, cal[0])
        base = dict(backend=backend, gen=gen, map_id=self.manifest.map_id, map_version=self.manifest.version,
                    loc_session="L1", xy_sigma_m=0.05, yaw_sigma_rad=0.02, height_m=None if kind == "2d" else 0.0,
                    input_identity="native", observed_at=self.now, healthy=True)
        base.update(self.ev_kw)
        self.evidence = B.BackendEvidence(**base)

    def stop_all(self):
        self.stops += 1; self.hello = None; self.evidence = None


def make(present, manifest, **ev_kw):
    prof, sensors = A.load_registry(REG)
    st = Stand(sensors); st.present, st.manifest, st.ev_kw, st.now = list(present), manifest, ev_kw, 0.0
    c = A.ActivationController(B.BackendSelector(prof, sensors), st, st, lambda why, acts: st.revokes.append(why))
    return c, st


def run(c, st, t0, n=6):
    d = None
    for k in range(n):
        st.now = t0 + k * 0.1
        d = c.tick(st.now)
    return d


CASES = []


def case(name, required):
    def deco(f):
        CASES.append((name, required, f)); return f
    return deco


@case("A1 3D baseline reaches READY", "READY nav3d")
def _():
    c, st = make(["front"], MAN3); d = run(c, st, 10.0)
    return d.state == B.READY and d.backend == "nav3d", d.state


@case("A2 READY 3D, Airy stream dies; only M10 left, 3D map: after measured still -> BLOCKED, never 2D READY",
      "no implicit 3D->2D")
def _():
    c, st = make(["front", "top"][:1], MAN3); run(c, st, 10.0)
    st.dead.add("front"); d1 = run(c, st, 11.0, 2)
    st.present = ["top"]; st.dead.clear(); d2 = run(c, st, 12.0, 3)          # not still yet
    st.still = True; d3 = run(c, st, 13.0, 8)
    ok = d1.state == B.REVOKE_AND_STOP and d2.state == B.REVOKE_AND_STOP and d3.state != B.READY
    return ok, f"{d1.state}/{d2.state}/{d3.state}:{d3.reason[:40]}"


@case("A3 as A2 but the active map is switched to a 2D map while stopped: explicit re-selection to nav2d",
      "allowed only after stop + new map + new verification (report the path)")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.dead.add("front"); run(c, st, 11.0, 2)
    st.present = ["top"]; st.dead.clear(); st.manifest = MAN2; st.still = True
    d = run(c, st, 12.0, 8)
    starts = [b for b, _ in st.started]
    return True, f"{d.state} backend={d.backend} starts={starts} revokes={len(st.revokes)}"


@case("A4 READY, map with same id/version but different digest", "REVOKE_AND_STOP")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.manifest = dataclasses.replace(MAN3, digest="cc"); d = run(c, st, 11.0, 1)
    return d.state == B.REVOKE_AND_STOP, d.state


@case("A5 READY, TF signature changes", "REVOKE_AND_STOP")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.tf = ("tf", 2); d = run(c, st, 11.0, 1)
    return d.state == B.REVOKE_AND_STOP, d.state


@case("A5b READY, TF numeric drift but the discovery source reports the same signature", "REVOKE (needs a source "
      "whose signature covers the values; controller only compares the signature)")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.tf_obs["front"] = (0.5, 0, 0.1, 0, 0.5, 0)        # observed mount drifts 0.2 m; registry unchanged
    d = run(c, st, 11.0, 1)
    return d.state == B.REVOKE_AND_STOP, d.state


@case("A6 READY, evidence loc_session changes (old/new session)", "REVOKE_AND_STOP")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.evidence = dataclasses.replace(st.evidence, loc_session="L0"); d = run(c, st, 11.0, 1)
    return d.state == B.REVOKE_AND_STOP, d.state


@case("A7 READY, backend restarts (hello gen differs)", "REVOKE_AND_STOP")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.hello = dataclasses.replace(st.hello, gen=st.hello.gen + 7); d = run(c, st, 11.0, 1)
    return d.state == B.REVOKE_AND_STOP, d.state


@case("A8 READY, M10 hot-plugged next to Airy", "REVOKE_AND_STOP")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    st.present = ["front", "top"]; d = run(c, st, 11.0, 1)
    return d.state == B.REVOKE_AND_STOP, d.state


@case("A9 VERIFY: evidence observed before the backend was started (stale, t=-100)", "not READY")
def _():
    c, st = make(["front"], MAN3, observed_at=-100.0); d = run(c, st, 10.0)
    return d.state != B.READY, d.state


@case("A10 VERIFY: evidence input_identity 'derived' on nav2d", "not READY (derived is not native 2D)")
def _():
    c, st = make(["top"], MAN2, input_identity="derived"); d = run(c, st, 10.0)
    return d.state != B.READY, d.state


@case("A11 VERIFY: evidence input_identity 'unknown'", "not READY")
def _():
    c, st = make(["front"], MAN3, input_identity="unknown"); d = run(c, st, 10.0)
    return d.state != B.READY, d.state


@case("A12 VERIFY: backend localised on another map file with the same id/version", "not READY (needs digest "
      "in hello/evidence)")
def _():
    fields = {f.name for f in dataclasses.fields(B.BackendEvidence)} | {f.name for f in dataclasses.fields(BackendHello)}
    return any("digest" in f for f in fields), "no digest field in evidence/hello" if not any(
        "digest" in f for f in fields) else "has digest"


@case("A13 VERIFY: evidence xy_sigma 5 m (huge)", "not READY (accuracy gate)")
def _():
    c, st = make(["front"], MAN3, xy_sigma_m=5.0); d = run(c, st, 10.0)
    return d.state != B.READY, d.state


@case("A14 READY semantics: capability separates selected / sensor / localisation / motion",
      "distinct states (REV-7A1-04)")
def _():
    c, st = make(["front"], MAN3); run(c, st, 10.0)
    cap = c.capability()
    names = {f.name for f in dataclasses.fields(cap)}
    return False, f"single state {cap.state!r}; fields {sorted(names)}"


def main(outp):
    rows = []
    for name, req, f in CASES:
        try:
            ok, info = f(); err = ""
        except Exception as e:      # noqa: BLE001
            ok, info, err = False, "", f"{type(e).__name__}: {e}"
        rows.append({"case": name, "required": req, "dev_meets": bool(ok), "info": str(info), "error": err})
        print(f"{'MEETS' if ok else 'GAP  '} {name[:96]:96} | {info} {err}")
    print(f"meets {sum(r['dev_meets'] for r in rows)}/{len(rows)}")
    open(outp, "w").write("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
