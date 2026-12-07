#!/usr/bin/env python3
"""R90 (Phase 7A.1) cross-config contract self-check against DEV D71 backend_select (dev-phase7a@cbe7aba5),
in memory, read-only import (python -B, no files written into the DEV tree).  Each case states the behaviour the
Phase 7A.1 instruction requires (R90 / R80 X1-X8) and checks the DEV prototype against it.  Simulated devices only
(SYN): a PASS proves the contract logic, never real M10 / RS-Airy identification.
Usage: PYTHONPATH=<dev>/packages/robot-agent/src python -B r90_contract_selftest.py [--json OUT]"""
from __future__ import annotations

import argparse, dataclasses, json, sys

from nexwar_agent import backend_select as B

M10 = B.SensorProfile("top", "wheeltec-m10", B.KIND_2D, "nexwar_d1edu.n10p",
                      (("usb", "1a86:55d4"), ("serial", "SN-M10-1")), "/scan", B.MSG_SCAN, "laser", (9.0, 11.0),
                      (900, 1000), (1, 1), (0.10, 0.0, 0.35, 0.0, 0.0, 0.0), "cal-2d")
M10_USB_ONLY = dataclasses.replace(M10, device=(("usb", "1a86:55d4"),))
AIRY = B.SensorProfile("front", "rs-airy", B.KIND_3D, "rslidar_sdk", (("ip", "192.168.1.200"), ("serial", "SN-A1")),
                       "/front_lidar", B.MSG_CLOUD, "front_lidar", (9.0, 11.0), (20000, 120000), (96, 96),
                       (0.3, 0.0, 0.1, 0.0, 0.5, 0.0), "cal-3d")
CFG2 = B.SupportedConfig("edu-m10", frozenset({("top", "wheeltec-m10")}), "nav2d", True)
CFG3 = B.SupportedConfig("max-airy", frozenset({("front", "rs-airy")}), "nav3d", True)
CFG23 = B.SupportedConfig("mixed", frozenset({("top", "wheeltec-m10"), ("front", "rs-airy")}), "nav3d", True)
MAP2 = B.MapInfo("hall", "1", B.KIND_2D, "sha256:aa")
MAP3 = B.MapInfo("estate", "4", B.KIND_3D, "sha256:bb")


def ob(p, **kw):
    base = dict(sensor_id=p.sensor_id, driver=p.driver, device=p.device, topic=p.topic, msg_type=p.msg_type,
                frame_id=p.frame_id, rate_hz=10.0, per_rev=984 if p.kind == B.KIND_2D else 50000,
                rings=1 if p.kind == B.KIND_2D else 96, z_spread_m=0.0 if p.kind == B.KIND_2D else 3.0,
                tf_mount=p.mount, last_rx=100.0)
    base.update(kw)
    return B.Observation(**base)


def sel(*cfgs, sensors=(M10, AIRY)):
    return B.BackendSelector(B.RobotProfile("x", cfgs), {s.sensor_id: s for s in sensors})


def ev(backend, gen, m, **kw):
    base = dict(backend=backend, gen=gen, map_id=m.map_id, map_version=m.version, loc_session="L1", xy_sigma_m=0.05,
                yaw_sigma_rad=0.02, height_m=None if backend == "nav2d" else 0.0, input_identity="native",
                observed_at=100.0, healthy=True)
    base.update(kw)
    return B.BackendEvidence(**base)


def to_ready(s, obs, m, backend, **evkw):
    d = s.evaluate(obs, m, 100.0)
    if d.state != B.START_BACKEND:
        return d
    s.backend_started(backend, s.gen)
    return s.localization_verified(ev(backend, s.gen, m, **evkw))


CASES = []


def case(name, required, layer):
    def deco(f):
        CASES.append((name, required, layer, f)); return f
    return deco


# ---- positives
@case("P1 auto-select nav2d READY (simulated M10)", "READY nav2d", "2D")
def _():
    s = sel(CFG2, CFG3); return to_ready(s, [ob(M10)], MAP2, "nav2d").state == B.READY and s.decision.backend == "nav2d"


@case("P2 auto-select nav3d READY (simulated Airy)", "READY nav3d", "3D")
def _():
    s = sel(CFG2, CFG3); return to_ready(s, [ob(AIRY)], MAP3, "nav3d").state == B.READY and s.decision.backend == "nav3d"


@case("P3 READY is not a motion permit", "autonomy_eligible only; no grant", "core")
def _():
    s = sel(CFG2); to_ready(s, [ob(M10)], MAP2, "nav2d")
    return s.autonomy_eligible and not hasattr(s, "grant") and not hasattr(s, "issue_task")


# ---- negatives that must be BLOCKED / refused
@case("N1 unknown device", "BLOCKED", "core")
def _():
    s = sel(CFG2); p = dataclasses.replace(M10, sensor_id="zzz"); return s.evaluate([ob(p)], MAP2, 100.0).state == B.BLOCKED


@case("N2 projection driver pretending 2D", "BLOCKED", "2D")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10, driver="pointcloud_to_laserscan")], MAP2, 100.0).state == B.BLOCKED


@case("N3 msg-type spoof: 3D data on 2D registration", "BLOCKED", "core")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10, rings=16, z_spread_m=1.0)], MAP2, 100.0).state == B.BLOCKED


@case("N3b msg-type spoof with rings/z unknown", "BLOCKED (cannot verify 2D semantics)", "core")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10, rings=1, z_spread_m=None)], MAP2, 100.0).state == B.BLOCKED


@case("N4 unregistered mixed 2D+3D", "BLOCKED", "core")
def _():
    s = sel(CFG2, CFG3); return s.evaluate([ob(M10), ob(AIRY)], MAP3, 100.0).state == B.BLOCKED


@case("N5 map built with other sensor kind", "BLOCKED", "core")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10)], MAP3, 100.0).state == B.BLOCKED


@case("N6 TF missing", "BLOCKED", "core")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10, tf_mount=None)], MAP2, 100.0).state == B.BLOCKED


@case("N7 no calibration", "BLOCKED", "core")
def _():
    s = sel(CFG2, sensors=(dataclasses.replace(M10, calibration_id=None),))
    return s.evaluate([ob(M10)], MAP2, 100.0).state == B.BLOCKED


@case("N8 stale stream", "BLOCKED", "core")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10, last_rx=90.0)], MAP2, 100.0).state == B.BLOCKED


@case("N9 swapped lidar (serial differs)", "BLOCKED", "core")
def _():
    s = sel(CFG2); return s.evaluate([ob(M10, device=(("usb", "1a86:55d4"), ("serial", "OTHER")))], MAP2, 100.0).state == B.BLOCKED


@case("N9b identity by USB chip id only (non-unique)", "refuse a registration without a unique serial", "core")
def _():
    s = sel(CFG2, sensors=(M10_USB_ONLY,))
    other = ob(M10_USB_ONLY, device=(("usb", "1a86:55d4"),))      # any CH9102 serial adapter
    return s.evaluate([other], MAP2, 100.0).state == B.BLOCKED


@case("N10 2D evidence carrying height", "BLOCKED", "2D")
def _():
    s = sel(CFG2); return to_ready(s, [ob(M10)], MAP2, "nav2d", height_m=0.3).state == B.BLOCKED


@case("N11 evidence with same map id/version but other digest", "BLOCKED", "core")
def _():
    s = sel(CFG2); s.evaluate([ob(M10)], MAP2, 100.0); s.backend_started("nav2d", s.gen)
    e = ev("nav2d", s.gen, MAP2)
    # BackendEvidence has no digest field: a different map with the same id/version cannot be told apart
    return "map_digest" in {f.name for f in dataclasses.fields(B.BackendEvidence)} and \
        s.localization_verified(e).state == B.READY


@case("N12 evidence input identity 'unknown'", "not READY", "core")
def _():
    s = sel(CFG2); return to_ready(s, [ob(M10)], MAP2, "nav2d", input_identity="unknown").state != B.READY


@case("N12b evidence input identity 'derived' for nav2d", "not READY (3D projection is not real 2D)", "2D")
def _():
    s = sel(CFG2); return to_ready(s, [ob(M10)], MAP2, "nav2d", input_identity="derived").state != B.READY


@case("N13 stale evidence (observed_at long before now)", "not READY", "core")
def _():
    s = sel(CFG2); return to_ready(s, [ob(M10)], MAP2, "nav2d", observed_at=-1000.0).state != B.READY


@case("N14 late result of old generation ignored", "ignored", "core")
def _():
    s = sel(CFG2); s.evaluate([ob(M10)], MAP2, 100.0); g = s.gen; s.backend_started("nav2d", g)
    s.watch([ob(M10, last_rx=90.0)], 100.0, "nav2d")        # revoke -> gen+1
    d = s.localization_verified(ev("nav2d", g, MAP2))
    return d.state == B.REVOKE_AND_STOP and s.ignored_late >= 1


@case("N15 stream loss while READY -> revoke and stop", "REVOKE_AND_STOP", "core")
def _():
    s = sel(CFG2); to_ready(s, [ob(M10)], MAP2, "nav2d")
    return s.watch([ob(M10, last_rx=90.0)], 100.0, "nav2d").state == B.REVOKE_AND_STOP


@case("N16 no re-selection before measured still", "stay REVOKE_AND_STOP", "core")
def _():
    s = sel(CFG2); to_ready(s, [ob(M10)], MAP2, "nav2d"); s.watch([], 100.0, "nav2d")
    a = s.evaluate([ob(M10)], MAP2, 100.0).state == B.REVOKE_AND_STOP
    b = s.stopped_confirmed(measured_still=False).state == B.REVOKE_AND_STOP
    return a and b


@case("N17 3D failure must not fall back to 2D while READY", "revoke before any re-selection", "core")
def _():
    s = sel(CFG2, CFG3); to_ready(s, [ob(AIRY)], MAP3, "nav3d")
    d = s.evaluate([ob(M10)], MAP2, 100.0)          # caller re-evaluates directly from READY with the 2D lidar
    return d.state in (B.BLOCKED, B.REVOKE_AND_STOP, B.READY) and d.state != B.START_BACKEND


@case("N18 map change while READY -> revoke", "REVOKE_AND_STOP", "core")
def _():
    s = sel(CFG2); to_ready(s, [ob(M10)], MAP2, "nav2d")
    # the selector's watch() has no map input: there is no way to report a map change to it
    import inspect
    return "map" in "".join(inspect.signature(s.watch).parameters)


@case("N19 TF drift while READY -> revoke", "REVOKE_AND_STOP", "core")
def _():
    s = sel(CFG2); to_ready(s, [ob(M10)], MAP2, "nav2d")
    return s.watch([ob(M10, tf_mount=(0.3, 0.0, 0.35, 0.0, 0.0, 0.0))], 100.0, "nav2d").state == B.REVOKE_AND_STOP


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json")
    a = ap.parse_args()
    rows = []
    for name, req, layer, f in CASES:
        try:
            ok = bool(f())
            err = ""
        except Exception as e:      # noqa: BLE001
            ok, err = False, f"{type(e).__name__}: {e}"
        rows.append({"case": name, "layer": layer, "required": req, "dev_meets": ok, "error": err})
        print(f"{'MEETS ' if ok else 'GAP   '} [{layer:4}] {name:58} required: {req} {err}")
    print(f"meets {sum(r['dev_meets'] for r in rows)}/{len(rows)}")
    if a.json:
        open(a.json, "w").write("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


if __name__ == "__main__":
    main()
