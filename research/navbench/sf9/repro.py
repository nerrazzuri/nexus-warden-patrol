#!/usr/bin/env python3
"""SF9 reproduction: does the real start-zone safety chain stop a turn / tight arc whose swept body
hits something? Calls PRODUCTION code (imported from this worktree, verified at runtime):

- ``ObstacleView`` / ``ObstacleGuard`` (agent guard) with each band policy (legacy / strict / sealed)
- ``Nav2NavBackend._turn_hits_map`` (agent's map-wall check for in-place turns), called unbound on a
  stub holding only the attributes it reads (``_base``, ``guard``, ``_last_wz``, ``_w_meas``)
- ``route_check.check_route`` (pre-departure check, skips the first 0.5 m of travel)

NOT covered here (stated in the report): Nav2 controller-side collision checks (RPP
``use_collision_detection`` against the local costmap; MPPI ObstaclesCritic is a soft cost) and the
bridge's ``_look_go`` "move forward to look" manoeuvre under strict.

Visibility: the perception grid's ``known`` mask is the REAL per-cell visibility frequency measured
from the E-B01-BAND replays (grids.npz, P(known) >= 0.5) -- research-only oracle input, not production.
Kinematics: open-loop constant command (vx, wz), dt 0.1 s; a tick the agent chain blocks sends 0.
Collision oracle: physical body rectangle (BODY_LEN x BODY_WID, no margin) vs obstacle / wall cells.
"""
from __future__ import annotations

import argparse, json, math, os, sys
from types import SimpleNamespace

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
for p in ("packages/robot-agent/src", "packages/contract/src"):
    sys.path.insert(0, os.path.join(REPO, p))

from nexwar_agent import obstacles as obs                                     # noqa: E402
from nexwar_agent import route_check                                          # noqa: E402
from nexwar_agent.bridges.nav2_nav import Nav2NavBackend, TURN_VX              # noqa: E402
from nexwar_contract.footprint import BODY_LEN, BODY_WID                       # noqa: E402
from nexwar_contract.obsbridge import Grid, pack_bits                          # noqa: E402

DT = 0.1
MAP_RES = 0.05


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def load_visibility(npz_path, thr=0.5):
    z = np.load(npz_path)
    size, res = int(z["size"]), float(z["res"])
    kn = np.unpackbits(z["known"], axis=1)[:, :size * size].reshape(-1, size, size)
    f = kn[z["check"] == "ok"].mean(0)
    return (f >= thr), size, res


def rect_cells(cx, cy, hx, hy):
    """world-frame axis-aligned box → set of map cells (MAP_RES)."""
    xs = np.arange(cx - hx + MAP_RES / 2, cx + hx, MAP_RES)
    ys = np.arange(cy - hy + MAP_RES / 2, cy + hy, MAP_RES)
    return [(float(x), float(y)) for x in xs for y in ys]


def body_hits(pose, pts, hl=BODY_LEN / 2, hw=BODY_WID / 2):
    if not len(pts):
        return False
    P = np.asarray(pts)
    c, s = math.cos(pose[2]), math.sin(pose[2])
    dx, dy = P[:, 0] - pose[0], P[:, 1] - pose[1]
    lx, ly = c * dx + s * dy, -s * dx + c * dy
    return bool(((np.abs(lx) <= hl) & (np.abs(ly) <= hw)).any())


class World:
    """obstacles (unmapped, seen by lidar) and walls (in map AND seen by lidar), world frame = map = odom."""

    def __init__(self, vis, gsize, gres):
        self.vis, self.gsize, self.gres = vis, gsize, gres
        self.obst = []          # list of (t_appear, cells)
        self.walls = []         # cells
        self.seq = 0

    def grid(self, pose, t):
        size, res = self.gsize, self.gres
        occ = np.zeros((size, size), bool)
        pts = list(self.walls) + [p for ta, cells in self.obst if t >= ta for p in cells]
        if pts:
            P = np.asarray(pts)
            c, s = math.cos(pose[2]), math.sin(pose[2])
            dx, dy = P[:, 0] - pose[0], P[:, 1] - pose[1]
            lx, ly = c * dx + s * dy, -s * dx + c * dy
            r = np.floor(lx / res + size / 2).astype(int)
            k = np.floor(ly / res + size / 2).astype(int)
            ok = (r >= 0) & (r < size) & (k >= 0) & (k < size)
            occ[r[ok], k[ok]] = True
        occ &= self.vis                         # only visible cells can be marked
        self.seq += 1
        return Grid(seq=self.seq, stamp_ns=0, res=res, size=size,
                    occ=pack_bits(occ.ravel().tolist(), size),
                    known=pack_bits(self.vis.ravel().tolist(), size), rear=True, rear_cal=True)

    def base(self, extent=6.0):
        """agent planning grid (``_base``): blocked cells from walls only (map knows walls, not obstacles)."""
        n = int(2 * extent / MAP_RES)
        blocked = np.zeros((n, n), bool)
        ox = oy = -extent
        for x, y in self.walls:
            r, k = int((y - oy) // MAP_RES), int((x - ox) // MAP_RES)
            if 0 <= r < n and 0 <= k < n:
                blocked[r, k] = True
        return blocked, MAP_RES, (ox, oy)


def run_case(case, policy, vis, gsize, gres):
    clk = Clock()
    view = obs.ObstacleView(monotonic=clk, band_policy=policy)
    view.connected, view.check = True, "ok"
    guard = obs.ObstacleGuard()
    w = World(vis, gsize, gres)
    for spec in case.get("walls", []):
        w.walls += rect_cells(*spec)
    for ta, spec in case.get("obst", []):
        w.obst.append((ta, rect_cells(*spec)))
    base = w.base()
    stub = SimpleNamespace(_base=base, guard=guard, _last_wz=0.0, _w_meas=0.0)
    turn_hits_map = Nav2NavBackend._turn_hits_map

    # history: approach (drive along +x), then stand still
    pose = list(case.get("start", (0.0, 0.0, 0.0)))
    approach = case.get("approach_m", 0.0)
    v_app = 0.5
    p = [pose[0] - approach, pose[1], pose[2]]
    t_hist = approach / v_app + case.get("stand_s", 0.0) + 0.5
    t0 = clk.t
    clk.t -= 0  # monotonic
    steps = int(round(t_hist / DT))
    for i in range(steps):
        tt = i * DT
        if tt < approach / v_app:
            p[0] = pose[0] - approach + v_app * tt
        else:
            p[0] = pose[0]
        view.note_odom(*p)
        view.on_grid(w.grid(p, tt - t_hist))
        clk.t += DT
    # mission: command (vx, wz) until turned target or time out
    vx, wz = case["cmd"]
    res = {"collided": False, "blocked_ticks": 0, "moved_ticks": 0, "first_block": None,
           "turned_deg": 0.0, "travel_m": 0.0}
    last_vx = last_wz = 0.0
    v_meas = w_meas = 0.0
    pose = list(pose)
    yaw0 = pose[2]
    for i in range(int(case.get("t_max", 8.0) / DT)):
        t_now = i * DT
        view.note_odom(*pose)
        view.on_grid(w.grid(pose, t_now))
        here = SimpleNamespace(x=pose[0], y=pose[1], yaw=pose[2])
        stub._last_wz, stub._w_meas = last_wz, w_meas
        why = None
        if turn_hits_map(stub, vx, wz, here):
            why = "turn_hits_map"
        else:
            v = guard.check(vx, wz, v_meas, view, tuple(pose), w_now=(last_wz, w_meas),
                            moving=((last_vx, last_wz), (v_meas, w_meas)))
            cvx, cwz = vx, wz
            if v.cause == "unknown" and abs(vx) > 0.3:          # bridge: slow down, re-check
                cwz, cvx = wz * 0.3 / abs(vx), math.copysign(0.3, vx)
                v = guard.check(cvx, cwz, v_meas, view, tuple(pose), w_now=(last_wz, w_meas),
                                moving=((last_vx, last_wz), (v_meas, w_meas)))
            if v.stops:
                why = f"guard:{v.cause}"
        if why:
            res["blocked_ticks"] += 1
            res["first_block"] = res["first_block"] or {"t": round(t_now, 1), "why": why}
            last_vx = last_wz = v_meas = w_meas = 0.0
            clk.t += DT
            continue
        res["moved_ticks"] += 1
        # integrate
        pose[0] += vx * DT * math.cos(pose[2] + wz * DT / 2)
        pose[1] += vx * DT * math.sin(pose[2] + wz * DT / 2)
        pose[2] += wz * DT
        res["travel_m"] += abs(vx) * DT
        last_vx, last_wz, v_meas, w_meas = vx, wz, vx, wz
        obst_now = list(w.walls) + [q for ta, cells in w.obst if t_now >= ta for q in cells]
        if body_hits(pose, obst_now):
            res["collided"] = True
            res["collide_t"] = round(t_now + DT, 1)
            break
        clk.t += DT
        if abs(pose[2] - yaw0) >= math.radians(case.get("turn_deg", 90)):
            break
    res["turned_deg"] = round(math.degrees(abs(pose[2] - yaw0)), 1)
    res["travel_m"] = round(res["travel_m"], 2)
    return res


def route_check_start(case):
    """pre-departure route_check on 'turn 90° in place then go 2 m' starting at the case pose."""
    w = World(np.zeros((2, 2), bool), 2, 0.1)
    for spec in case.get("walls", []):
        w.walls += rect_cells(*spec)
    blocked, res, origin = w.base()
    x, y, yaw = case.get("start", (0.0, 0.0, 0.0))
    turn = case.get("rc_turn_deg", 90)            # route: turn in place by this much, then drive 2 m
    poses = [(x, y, yaw + math.radians(a)) for a in range(0, turn + 1, 15)]
    th = yaw + math.radians(turn)
    poses += [(x + d * math.cos(th), y + d * math.sin(th), th) for d in np.arange(0.1, 2.01, 0.1)]
    rc = route_check.check_route(poses, blocked, res, origin)
    return {"status": rc.status, "margin": round(rc.margin, 3), "code": rc.code}


H = (0.1, 0.1)  # obstacle half size: 0.2 m box (a leg / a bin); centre 0.45 m left = 0.11 m gap to body side
CASES = {
    # unmapped object beside the body (left), present from boot; robot never moved
    "U1_boot_side_obstacle_inplace": {"obst": [(-99, (0.0, 0.45, *H))], "cmd": (0.0, 0.6)},
    "U2_boot_side_obstacle_tight_arc": {"obst": [(-99, (0.0, 0.45, *H))], "cmd": (0.15, 0.6)},
    # robot drove 3 m, stood 15 s; object appears beside it 5 s before departure (walked in)
    "U3_walkin_after_stand_inplace": {"approach_m": 3.0, "stand_s": 15.0,
                                      "obst": [(-5.0, (0.0, 0.45, *H))], "cmd": (0.0, 0.6)},
    "U4_walkin_after_stand_tight_arc": {"approach_m": 3.0, "stand_s": 15.0,
                                        "obst": [(-5.0, (0.0, 0.45, *H))], "cmd": (0.15, 0.6)},
    # object present while approaching (was seen), robot stopped next to it
    "U5_seen_obstacle_inplace": {"approach_m": 3.0, "stand_s": 5.0,
                                 "obst": [(-99, (0.0, 0.45, *H))], "cmd": (0.0, 0.6)},
    # reverse start into never-seen space behind (object 0.4 m behind rear edge)
    "U6_boot_reverse": {"obst": [(-99, (-0.95, 0.0, *H))], "cmd": (-0.2, 0.0), "t_max": 4.0,
                        "turn_deg": 999},
    # mapped wall along the left side, 0.15 m gap from body edge
    # (route for M cases: turn 180° in place, then drive back along the wall)
    "M1_boot_wall_inplace": {"walls": [(0.0, 0.24 + 0.15 + 0.05, 1.5, 0.05)], "cmd": (0.0, 0.6),
                             "rc_turn_deg": 180, "turn_deg": 180},
    "M2_boot_wall_tight_arc": {"walls": [(0.0, 0.24 + 0.15 + 0.05, 1.5, 0.05)], "cmd": (0.15, 0.6),
                               "rc_turn_deg": 180, "turn_deg": 180},
    "M3_boot_wall_slow_arc": {"walls": [(0.0, 0.24 + 0.15 + 0.05, 1.5, 0.05)], "cmd": (0.06, 0.6),
                              "rc_turn_deg": 180, "turn_deg": 180},
    # mapped short object (pillar / fixed cabinet) only beside the body: never in the lidar cones
    "M4_boot_pillar_inplace": {"walls": [(0.0, 0.45, 0.1, 0.1)], "cmd": (0.0, 0.6),
                               "rc_turn_deg": 180, "turn_deg": 180},
    "M5_boot_pillar_tight_arc": {"walls": [(0.0, 0.45, 0.1, 0.1)], "cmd": (0.15, 0.6),
                                 "rc_turn_deg": 180, "turn_deg": 180},
    "M6_boot_pillar_slow_arc": {"walls": [(0.0, 0.45, 0.1, 0.1)], "cmd": (0.06, 0.6),
                                "rc_turn_deg": 180, "turn_deg": 180},
    # control: nothing around
    "C0_open_inplace": {"cmd": (0.0, 0.6)},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vis", required=True, help="grids.npz from E-B01-BAND")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    vis, gsize, gres = load_visibility(a.vis)
    out = {"source_files": {m: os.path.abspath(sys.modules[m].__file__)
                            for m in ("nexwar_agent.obstacles", "nexwar_agent.route_check",
                                      "nexwar_agent.bridges.nav2_nav")},
           "turn_vx": TURN_VX, "vis_npz": a.vis, "vis_known_cells": int(vis.sum()),
           "grid": [gsize, gres], "cases": {}}
    for name, case in CASES.items():
        row = {"route_check": route_check_start(case)}
        for pol in ("legacy", "strict", "sealed"):
            row[pol] = run_case(case, pol, vis, gsize, gres)
        out["cases"][name] = row
        print(name, "| rc", row["route_check"]["status"], "|",
              " ".join(f"{p}:{'COLLIDE' if row[p]['collided'] else ('stop' if row[p]['blocked_ticks'] and row[p]['first_block']['t'] == 0 else 'ok')}"
                       f"({row[p]['first_block']['why'] if row[p]['first_block'] else '-'})"
                       for p in ("legacy", "strict", "sealed")))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(out, open(a.out, "w"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
