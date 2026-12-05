#!/usr/bin/env python3
"""E-B01-BAND-01: offline replay of the production obstacle perception + agent guard on recorded bags,
comparing the three blind-band policies (legacy / strict / sealed) on identical inputs.

Research only. Production code is imported unchanged:
  bag /front_lidar,/rear_lidar --(rosbags + nexwar_localizer.build.cloud_xyz)--> Perception.on_rear/on_front
  --> grid dict --(json line, nexwar_contract.obsbridge.parse, i.e. the obs.sock wire format)--> Grid
  --> ObstacleView.on_grid  (three views, band_policy = legacy / strict / sealed)
  agent tick every 0.1 s (main.py --period default): ObstacleView.note_odom(mc_odom pose), then
  ObstacleGuard.check(...) with the same arguments PlannedNavBackend._guard_check passes, plus the
  nav2_nav "unknown -> slow to UNKNOWN_SLOW_MPS and re-check" step.

All synchronisation uses bag RECEIVE timestamps (recorder clock). Header stamps (vendor-board clock,
~ -19.88 Ms offset) are only passed through as Grid.stamp_ns, exactly like the live node, where the
agent only uses their differences (ObstacleView._acquired).
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
for _p in ("packages/contract/src", "packages/localizer/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / _p))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bagio import TS, read_odom, read_twist  # noqa: E402
from nexwar_agent.obstacles import BAND_TOL_M, ObstacleGuard, ObstacleView  # noqa: E402
from nexwar_contract import obsbridge  # noqa: E402
from nexwar_localizer.build import cloud_xyz  # noqa: E402
from nexwar_localizer.frames import Frames  # noqa: E402
from nexwar_localizer.obstacles import Config, Mount, Perception, RearMount  # noqa: E402
from rosbags.highlevel import AnyReader  # noqa: E402

POLICIES = ("legacy", "strict", "sealed")
TICK_S = 0.1            # agent loop period (nexwar_agent.main --period default 0.1)
# research-only: how long a /cmd_vel_nav sample is treated as "the current command" (Nav2 controller
# publishes at ~20 Hz while active; a longer gap means Nav2 stopped publishing -> treat as no command).
CMD_HOLD_S = 0.5
# research-only: threshold to call the robot "moving" / classify manoeuvres (same value as the guard's
# still_mps / still_rps defaults, 0.05).
STILL_V, STILL_W = 0.05, 0.05
PROBES = {             # fixed probe manoeuvres (vx m/s, wz rad/s)
    "F06": (0.6, 0.0),
    "F10": (1.0, 0.0),
    "TL05": (0.0, 0.5),
    "TR05": (0.0, -0.5),
    "R02": (-0.2, 0.0),
}


def _nav2_const(name: str) -> float:
    """Read a module-level numeric constant from production nav2_nav.py without importing it
    (importing needs nexwar_patrol, which is not in this repo)."""
    src = (ROOT / "packages/robot-agent/src/nexwar_agent/bridges/nav2_nav.py").read_text("utf-8")
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return float(ast.literal_eval(node.value))
    raise KeyError(name)


UNKNOWN_SLOW_MPS = _nav2_const("UNKNOWN_SLOW_MPS")


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def manoeuvre(vx: float, wz: float) -> str:
    if vx >= STILL_V:
        return "fwd"
    if vx <= -STILL_V:
        return "rev"
    if abs(wz) >= STILL_W:
        return "turn"
    return "idle"


def gate(guard: ObstacleGuard, view: ObstacleView, vx: float, wz: float, v_meas: float,
         w_meas: float, pose: tuple, last: tuple[float, float]):
    """Replicates nav2_nav's guard step (nav2_nav.py ~1273-1293) on one command.
    -> (outcome, verdict, (vx, wz) finally checked)."""
    if abs(vx) < 1e-6 and abs(wz) < 1e-6:
        return "idle", None, (vx, wz)
    kw = dict(w_now=(last[1], w_meas), moving=((last[0], last[1]), (v_meas, w_meas)))
    v = guard.check(vx, wz, v_meas, view, pose, **kw)
    slowed = False
    if v.cause == "unknown" and abs(vx) > UNKNOWN_SLOW_MPS:
        wz = wz * UNKNOWN_SLOW_MPS / abs(vx)
        vx = math.copysign(UNKNOWN_SLOW_MPS, vx)
        v = guard.check(vx, wz, v_meas, view, pose, **kw)
        slowed = True
    if v.stops:
        out = "stop_" + v.cause
        if v.cause == "blind" and v.band_only:
            out = "stop_blindband"           # nav2_nav would try the 1.2 m look-creep first
        return out, v, (vx, wz)
    if slowed:
        return "slow", v, (vx, wz)
    if v.cause == "unknown":
        return "go_unk", v, (vx, wz)
    return "go", v, (vx, wz)


def where_unknown(guard: ObstacleGuard, view: ObstacleView, vx: float, wz: float, v_meas: float,
                  w_meas: float, pose: tuple, last: tuple[float, float]) -> str:
    """Re-run the guard's own swept()/lookup() for one command and say where its unknown cells are:
    F = ahead of the body (x > front edge + BAND_TOL), S = side blind band (|x| <= that), R = behind."""
    pts = guard.swept(vx, wz, v_meas, (last[1], w_meas), moving=((last[0], last[1]), (v_meas, w_meas)))
    _, unk = view.lookup(pts, pose)
    if not unk:
        return ""
    front = guard.body_len / 2 + BAND_TOL_M
    xs = np.array([pts[i][0] for i in unk])
    s = ""
    s += "F" if (xs > front).any() else ""
    s += "S" if (np.abs(xs) <= front).any() else ""
    s += "R" if (xs < -front).any() else ""
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lidar-bag", type=Path, required=True)
    ap.add_argument("--nav-bag", type=Path, default=None)
    ap.add_argument("--frames", type=Path, required=True)
    ap.add_argument("--lidars", type=Path, default=None, help="rear extrinsic lidars.json (calibrated)")
    ap.add_argument("--no-rear", action="store_true")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--start-s", type=float, default=0.0, help="offset from bag start (receive clock)")
    ap.add_argument("--dur-s", type=float, default=0.0, help="0 = to the end")
    ap.add_argument("--eval-every", type=int, default=1, help="run guard checks every N agent ticks")
    a = ap.parse_args(argv)
    a.out.mkdir(parents=True, exist_ok=True)

    t_wall0 = time.time()
    odo = read_odom(a.lidar_bag, "/odom/mc_odom")
    # mc_odom twist.linear is expressed in the odom frame (checked: |vy| ~ forward speed when heading
    # ~ -72 deg); rotate into the body frame to get the forward speed the guard expects as v_meas.
    odo["vf"] = np.cos(odo["yaw"]) * odo["vx"] + np.sin(odo["yaw"]) * odo["vy"]
    cmd = read_twist(a.nav_bag, "/cmd_vel_nav") if a.nav_bag else None
    print(f"odom {len(odo['t'])} msgs, cmd {0 if cmd is None else len(cmd['t'])} msgs, "
          f"read in {time.time() - t_wall0:.1f}s", flush=True)

    fr = Frames.load(a.frames)
    front = Mount.from_frames(fr)
    rear = None if a.no_rear else RearMount.from_lidars(front, fr, a.lidars)
    clk = Clock()
    per = Perception(front, rear=rear, cfg=Config(), clock=clk)
    views = {}
    for p in POLICIES:
        v = ObstacleView(monotonic=clk)
        v.band_policy = p
        v.on_connect()
        views[p] = v
    guard = ObstacleGuard()

    cmds = (["cmd"] if cmd is not None else []) + ["odo"] + list(PROBES)
    cols = ["t_rel", "t_rx", "x", "y", "yaw", "v_meas", "w_meas", "dist_m", "man_odo",
            "cmd_vx", "cmd_wz", "man_cmd", "state", "check", "height", "nfr_legacy", "nfr_strict",
            "nfr_sealed", "known_frac", "rear_used", "grid_age"]
    for c in cmds:
        for p in POLICIES:
            cols += [f"{c}.{p}", f"{c}.{p}.unk", f"{c}.{p}.band", f"{c}.{p}.where"]
    fcsv = (a.out / "ticks.csv").open("w", newline="")
    w = csv.DictWriter(fcsv, fieldnames=cols)
    w.writeheader()

    grids = {"t": [], "seq": [], "pose": [], "occ": [], "known": [], "sus": [], "rear": [],
             "check": []}
    stats = {"front_frames": 0, "rear_frames": 0, "grids_ok": 0, "parse_ok": 0, "ticks": 0,
             "t_perc": 0.0, "t_guard": 0.0, "first_ok_t": None}
    last_cmd = (0.0, 0.0)
    dist = 0.0
    prev_xy = None
    last_grid = {"known_frac": float("nan"), "rear": False, "at": None}

    with AnyReader([a.lidar_bag], default_typestore=TS) as r:
        b0 = r.start_time / 1e9
        t_start = b0 + a.start_s
        t_end = r.end_time / 1e9 if a.dur_s <= 0 else t_start + a.dur_s
        conns = [c for c in r.connections if c.topic in ("/front_lidar", "/rear_lidar")]
        next_tick = t_start
        k_tick = 0

        def tick(T: float) -> None:
            nonlocal last_cmd, dist, prev_xy, k_tick
            clk.t = T
            j = int(np.searchsorted(odo["t"], T, side="right")) - 1
            if j < 0:
                return
            x, y, yaw = float(odo["x"][j]), float(odo["y"][j]), float(odo["yaw"][j])
            v_meas, w_meas = float(odo["vf"][j]), float(odo["wz"][j])
            for v in views.values():
                v.note_odom(x, y, yaw)
            if prev_xy is not None:
                dist += math.hypot(x - prev_xy[0], y - prev_xy[1])
            prev_xy = (x, y)
            k_tick += 1
            if (k_tick - 1) % a.eval_every:
                return
            pose = (x, y, yaw)
            row = {"t_rel": round(T - b0, 3), "t_rx": round(T, 3), "x": round(x, 3), "y": round(y, 3),
                   "yaw": round(yaw, 4), "v_meas": round(v_meas, 3), "w_meas": round(w_meas, 3),
                   "dist_m": round(dist, 3), "man_odo": manoeuvre(v_meas, w_meas),
                   "state": views["legacy"].state(), "check": per.check.check,
                   "height": None if per.check.height is None else round(per.check.height, 3),
                   "known_frac": last_grid["known_frac"], "rear_used": int(last_grid["rear"]),
                   "grid_age": None if last_grid["at"] is None else round(T - last_grid["at"], 3)}
            for p in POLICIES:
                row[f"nfr_{p}"] = len(views[p].frames)
            cur = {}
            if cmd is not None:
                kc = int(np.searchsorted(cmd["t"], T, side="right")) - 1
                cv = (float(cmd["vx"][kc]), float(cmd["wz"][kc])) \
                    if kc >= 0 and T - cmd["t"][kc] <= CMD_HOLD_S else (0.0, 0.0)
                row.update(cmd_vx=round(cv[0], 3), cmd_wz=round(cv[1], 3), man_cmd=manoeuvre(*cv))
                cur["cmd"] = (cv, last_cmd)
                last_cmd = cv
            ov = (v_meas, w_meas) if manoeuvre(v_meas, w_meas) != "idle" else (0.0, 0.0)
            cur["odo"] = (ov, ov)
            for name, pv in PROBES.items():
                cur[name] = (pv, pv)       # probe: steady state, previous command = same probe
            t0 = time.time()
            for c, ((vx, wz), last) in cur.items():
                outs = {}
                for p, view in views.items():
                    out, ver, used = gate(guard, view, vx, wz, v_meas, w_meas, pose, last)
                    outs[p] = (out, ver, used)
                    row[f"{c}.{p}"] = out
                    row[f"{c}.{p}.unk"] = 0 if ver is None else ver.unknown
                    row[f"{c}.{p}.band"] = 0 if ver is None else ver.band
                    row[f"{c}.{p}.where"] = ""
                if len({o[0] for o in outs.values()}) > 1:
                    for p, (out, ver, used) in outs.items():
                        if ver is not None and ver.unknown:
                            row[f"{c}.{p}.where"] = where_unknown(guard, views[p], used[0], used[1],
                                                                  v_meas, w_meas, pose, last)
            stats["t_guard"] += time.time() - t0
            stats["ticks"] += 1
            w.writerow(row)

        for c, t, raw in r.messages(connections=conns, start=int(t_start * 1e9),
                                    stop=int(t_end * 1e9)):
            ts = t / 1e9
            while next_tick <= ts:
                tick(next_tick)
                next_tick += TICK_S
            clk.t = ts
            m = r.deserialize(raw, c.msgtype)
            xyz = cloud_xyz(m)
            t0 = time.time()
            if c.topic == "/rear_lidar":
                per.on_rear(xyz)
                stats["rear_frames"] += 1
                stats["t_perc"] += time.time() - t0
                continue
            stats["front_frames"] += 1
            st = m.header.stamp
            g = per.on_front(xyz, st.sec * 1_000_000_000 + st.nanosec)
            # obs.sock wire format: one JSON line, parsed by the contract exactly like ObsBridgeServer
            line = json.dumps(g, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            G = obsbridge.parse(line)
            stats["parse_ok"] += 1
            for v in views.values():
                v.on_grid(G)
            stats["t_perc"] += time.time() - t0
            occ, known = G.bits()
            kn = np.frombuffer(known, np.uint8)
            last_grid.update(known_frac=round(float(kn.mean()), 4), rear=G.rear, at=ts)
            if G.check == "ok":
                stats["grids_ok"] += 1
                if stats["first_ok_t"] is None:
                    stats["first_ok_t"] = round(ts - b0, 3)
            f0 = views["legacy"].frames[0] if views["legacy"].frames else None
            grids["t"].append(ts - b0)
            grids["seq"].append(G.seq)
            grids["pose"].append(f0.pose if (f0 is not None and G.check == "ok") else (np.nan,) * 3)
            grids["occ"].append(np.packbits(np.frombuffer(occ, np.uint8)))
            grids["known"].append(np.packbits(kn))
            grids["sus"].append(np.packbits(np.frombuffer(G.suspect_bits(), np.uint8)))
            grids["rear"].append(G.rear)
            grids["check"].append(G.check)
            if stats["front_frames"] % 200 == 0:
                el = time.time() - t_wall0
                print(f"[{ts - b0:7.1f}s] frames {stats['front_frames']} ticks {stats['ticks']} "
                      f"check {per.check.check} h={per.check.height} perc {stats['t_perc']:.0f}s "
                      f"guard {stats['t_guard']:.0f}s wall {el:.0f}s", flush=True)
        while next_tick <= t_end:
            tick(next_tick)
            next_tick += TICK_S
    fcsv.close()
    np.savez_compressed(a.out / "grids.npz", t=np.array(grids["t"]), seq=np.array(grids["seq"]),
                        pose=np.array(grids["pose"], float), occ=np.array(grids["occ"]),
                        known=np.array(grids["known"]), sus=np.array(grids["sus"]),
                        rear=np.array(grids["rear"]), check=np.array(grids["check"]),
                        size=Config().size, res=Config().res)
    meta = {"lidar_bag": str(a.lidar_bag), "nav_bag": str(a.nav_bag) if a.nav_bag else None,
            "frames": str(a.frames), "lidars": str(a.lidars) if a.lidars else None,
            "rear": not a.no_rear, "rear_calibrated": bool(getattr(rear, "calibrated", False)),
            "bag_start_rx": b0, "window_rel_s": [a.start_s, round(t_end - b0, 3)],
            "tick_s": TICK_S, "eval_every": a.eval_every, "cmd_hold_s": CMD_HOLD_S,
            "unknown_slow_mps": UNKNOWN_SLOW_MPS, "probes": PROBES, "commands": cmds,
            "self_check": {"check": per.check.check, "reason": per.check.reason,
                           "height": per.check.height, "fits": per.check.fits[:20]},
            "plane_misses": per.plane_misses, "dist_m": dist, **stats,
            "wall_s": round(time.time() - t_wall0, 1)}
    (a.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1, default=str))
    print(json.dumps({k: meta[k] for k in ("front_frames", "rear_frames", "grids_ok", "ticks",
                                            "first_ok_t", "dist_m", "wall_s", "self_check")},
                     ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
