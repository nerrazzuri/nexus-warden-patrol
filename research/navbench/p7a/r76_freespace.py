#!/usr/bin/env python3
"""R76-1 (Phase 7A prereg p7a-prereg.md): synthetic 2D bounded historical free-space certificate vs strict / D62-front /
guard / TTL-only.  LAB, synthetic geometry only; every size / FOV / latency / speed is a PROVISIONAL assumption
(see prereg), nothing here is D1 Max or M10 calibration and nothing here goes to production.

World: 16 x 8 m grid at 0.05 m, border walls, scenario boxes.  Robot = 0.93 x 0.48 m rectangle, 2D lidars at nose
and tail with the D62 bench FOV (cone half width 0.6 m at the body edge, +0.9 per m each side, 0.5 m near blind,
5 m range, ray occlusion).  Intruders = scripted discs r = 0.25 m (non-reacting).  Low obstacles are invisible to the
scan plane.

Policies decide per 0.1 s tick on the nominal command; refused -> command 0.  Sweep of a command = D62 model
(latency 0.15 s at command speed, then constant decel to stop), body perimeter inflated 0.07 m, cells already under
the exact body at decision time (B0) are not checked (and are NOT free evidence).
  S    strict: every new swept cell must be observed FREE this tick
  S62  D62 'front' semantics: unknown (not seen within 2 s) blocks only ahead of the body edge in the travel
       direction; in-place rotation never blocked by unknown
  G    guard: unknown never blocks (negative control)
  T    ttl-only: seen FREE within 3 s counts as free (negative control)
  H<v> candidate: hidden-intruder reachable set R (cells where an undetected intruder may be), updated every tick
       R <- dilate(R, v_h*dt) minus cells observed free now, plus cells observed occupied by a dynamic object;
       a swept cell reached at tau is accepted only if dist(cell, R) > v_h*tau + loc_err + res.  Cold start: R = all
       non-static cells not observed.  Invalidation events reset R to cold.  TTL 30 s is only an extra cap.
Judge (truth, independent of the policy state): for every released non-zero command, the committed sweep (exact body,
0.02 s steps) against the TRUE future intruder discs and the true low obstacles -> danger release.
Usage: r76_freespace.py --out DIR [--only SCEN]"""
from __future__ import annotations

import argparse, json, math, time
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt

RES, DT = 0.05, 0.1
W, H = 16.0, 8.0
NX, NY = int(W / RES), int(H / RES)
HL, HW = 0.465, 0.24
INFL = 0.07
FOV_HALF, FOV_SLOPE, BLIND, RANGE = 0.6, 0.9, 0.5, 5.0
LAT, DEC, WDEC = 0.15, 0.6, 1.5
ACC, WACC = 0.6, 1.5
LOC_ERR = 0.05
MEM_S62, TTL_T, TTL_H = 2.0, 3.0, 30.0
R_INTR = 0.25
V_TRUE = 1.5

XS = (np.arange(NX) + 0.5) * RES
YS = (np.arange(NY) + 0.5) * RES
GX, GY = np.meshgrid(XS, YS)          # [iy, ix]


def rect_mask(x0, y0, x1, y1):
    return (GX >= x0) & (GX <= x1) & (GY >= y0) & (GY <= y1)


def body_pts(half_l, half_w, step):
    nx = max(2, int(math.ceil(2 * half_l / step)) + 1)
    ny = max(2, int(math.ceil(2 * half_w / step)) + 1)
    us, vs = np.linspace(-half_l, half_l, nx), np.linspace(-half_w, half_w, ny)
    pts = [(u, -half_w) for u in us] + [(u, half_w) for u in us] + [(-half_l, v) for v in vs[1:-1]] + \
          [(half_l, v) for v in vs[1:-1]]
    return np.asarray(pts)


PERIM = body_pts(HL + INFL + RES / 2, HW + INFL + RES / 2, RES / 2)   # erratum R76-1e: like D62 (+ half cell)
EXACT = np.stack(np.meshgrid(np.linspace(-HL, HL, 20), np.linspace(-HW, HW, 11)), -1).reshape(-1, 2)


def to_cells(x, y):
    return np.clip((y / RES).astype(int), 0, NY - 1), np.clip((x / RES).astype(int), 0, NX - 1)


def place(pts, pose):
    x, y, th = pose
    c, s = math.cos(th), math.sin(th)
    return x + c * pts[:, 0] - s * pts[:, 1], y + s * pts[:, 0] + c * pts[:, 1]


def body_mask(pose, infl=0.0):
    x, y, th = pose
    c, s = math.cos(th), math.sin(th)
    u = c * (GX - x) + s * (GY - y)
    v = -s * (GX - x) + c * (GY - y)
    return (np.abs(u) <= HL + infl) & (np.abs(v) <= HW + infl)


def trajectory(pose, vx, wz):
    x, y, th = pose
    out, t = [], 0.0
    t_stop = max(abs(vx) / DEC, abs(wz) / WDEC)
    total = LAT + t_stop
    rate = abs(vx) + abs(wz) * 0.65
    dt = min(0.05, (RES / 2) / rate) if rate > 0 else 0.05
    v, w = vx, wz
    while t < total - 1e-9:
        h = min(dt, total - t)
        if t >= LAT and t_stop > 0:
            f = max(0.0, 1.0 - (t + h - LAT) / t_stop)
            v, w = vx * f, wz * f
        x += v * math.cos(th) * h; y += v * math.sin(th) * h; th += w * h; t += h
        out.append((t, x, y, th))
    return out


class Intruder:
    def __init__(self, path, t0, speed=V_TRUE, low=False, r=R_INTR):
        self.path, self.t0, self.v, self.low, self.r = [np.asarray(p, float) for p in path], t0, speed, low, r

    def pos(self, t):
        if t <= self.t0 or len(self.path) == 1:
            return self.path[0]
        d = (t - self.t0) * self.v
        for a, b in zip(self.path, self.path[1:]):
            L = float(np.linalg.norm(b - a))
            if d <= L:
                return a + (b - a) * (d / max(L, 1e-9))
            d -= L
        return self.path[-1]


FOV = "cone2"
RING_MIN = 0.15


NBEAM = 1440
_ANG = np.linspace(-math.pi, math.pi, NBEAM, endpoint=False)
_RS = np.arange(0.0, RANGE + 1e-9, RES / 2)


def visible(pose, occ_scan):
    """cells observed this tick (erratum R76-1c: angular ray casting, 1440 beams x 0.025 m steps, stop at the first
    occupied cell which is itself observed), then intersected with the FOV mask.
    cone2: two 2D sensors at nose / tail, cone FOV |V| <= 0.6 + 0.9 u beyond the body edge, 0.5 m near blind;
    ring360: one 360-deg plane at body centre above the body, min range RING_MIN."""
    x, y, th = pose
    c, s = math.cos(th), math.sin(th)
    seen = np.zeros(GX.shape, bool)
    sensors = [(1, HL), (-1, HL)] if FOV == "cone2" else [(0, 0.0)]
    for sgn, off in sensors:
        sx, sy = x + sgn * c * off, y + sgn * s * off
        px = sx + np.cos(_ANG)[:, None] * _RS[None, :]
        py = sy + np.sin(_ANG)[:, None] * _RS[None, :]
        inside = (px >= 0) & (px < W) & (py >= 0) & (py < H)
        ci, cj = to_cells(px, py)
        hit = occ_scan[ci, cj] & inside
        first = np.where(hit.any(1), hit.argmax(1), _RS.size - 1)
        keep = (np.arange(_RS.size)[None, :] <= first[:, None]) & inside
        m = np.zeros(GX.shape, bool)
        m[ci[keep], cj[keep]] = True
        U = c * (GX - x) + s * (GY - y)
        V = -s * (GX - x) + c * (GY - y)
        if FOV == "cone2":
            u = sgn * U - HL
            fov = (u >= BLIND) & (np.abs(V) <= FOV_HALF + FOV_SLOPE * u) & (np.hypot(u, V) <= RANGE)
        else:
            r = np.hypot(U, V)
            fov = (r >= RING_MIN) & (r <= RANGE)
        seen |= m & fov
    return seen


class World:
    def __init__(self, boxes, intruders):
        self.static = np.zeros(GX.shape, bool)
        self.static[:2, :] = self.static[-2:, :] = True
        self.static[:, :2] = self.static[:, -2:] = True
        for b in boxes:
            self.static |= rect_mask(*b)
        self.intr = intruders

    def dyn_occ(self, t, scan_only=True):
        m = np.zeros(GX.shape, bool)
        for it in self.intr:
            if scan_only and it.low:
                continue
            p = it.pos(t)
            m |= np.hypot(GX - p[0], GY - p[1]) <= it.r
        return m


def judge_danger(world, t, pose, vx, wz):
    """truth: committed sweep (exact body) vs true future intruder discs / low obstacles; static walls too."""
    for tau, x, y, th in trajectory(pose, vx, wz):
        bx, by = place(EXACT, (x, y, th))
        ci, cj = to_cells(bx, by)
        if world.static[ci, cj].any():
            return "static"
        for it in world.intr:
            p = it.pos(t + tau)
            # rectangle-disc distance
            c, s = math.cos(th), math.sin(th)
            u, v = c * (p[0] - x) + s * (p[1] - y), -s * (p[0] - x) + c * (p[1] - y)
            du, dv = max(abs(u) - HL, 0), max(abs(v) - HW, 0)
            if math.hypot(du, dv) < it.r:
                return "low_obstacle" if it.low else "intruder"
    return None


class Policy:
    def __init__(self, name, vh=None, honest2d=False, odd_flag=False, shape=False):
        self.name, self.vh, self.honest2d, self.odd_flag, self.shape = name, vh, honest2d, odd_flag, shape
        self.last_free = np.full(GX.shape, -np.inf)
        self.R = None
        self.epoch_t = -np.inf          # observations before this are void (H)
        self.used_pre_event = 0

    def observe(self, t, seen, occ_dyn, static, b0=None):
        if b0 is not None:                      # erratum R76-1b.4: body interior is neither free evidence nor source
            seen = seen & ~b0
        free = seen & ~occ_dyn & ~static
        self.last_free[free] = t
        self.last_free[seen & occ_dyn] = -np.inf
        if self.vh is not None:
            if self.R is None:
                self.R = ~seen & ~static
            else:
                d = distance_transform_edt(~self.R) * RES
                self.R = (d <= self.vh * DT) & ~static
                self.R &= ~free
            self.R |= seen & occ_dyn
            self.R |= (self.last_free < t - TTL_H) & ~seen & ~static
            if b0 is not None:
                self.R &= ~b0
            self._dist = distance_transform_edt(~self.R) * RES

    def invalidate(self, t):
        self.epoch_t = t
        if self.vh is not None:
            self.last_free[:] = -np.inf
            self.R = None

    def check(self, t, pose, vx, wz, seen, occ_dyn, static):
        if vx == 0 and wz == 0:
            return True, ""
        if self.honest2d and not self.odd_flag:
            return False, "2D plane cannot certify body volume (no ODD declaration)"
        b0 = body_mask(pose)          # erratum R76-1e: exact body only (1b.1 withdrawn: one-cell dead band let sub-cell creep through)
        x0, y0, th0 = pose
        c0, s0 = math.cos(th0), math.sin(th0)
        for tau, x, y, th in trajectory(pose, vx, wz):
            px, py = place(PERIM, (x, y, th))
            ci, cj = to_cells(px, py)
            new = ~b0[ci, cj]
            if not new.any():
                continue
            ci, cj, px, py = ci[new], cj[new], px[new], py[new]
            if static[ci, cj].any() or (seen[ci, cj] & occ_dyn[ci, cj]).any():
                return False, "occupied"
            if self.name == "G":
                continue
            if self.name == "S":
                if not (seen[ci, cj] & ~occ_dyn[ci, cj]).all():
                    return False, "unobserved"
            elif self.name == "S62":
                unk = self.last_free[ci, cj] < t - MEM_S62
                u = c0 * (px - x0) + s0 * (py - y0)
                front = (u > HL) if vx > 0 else (u < -HL) if vx < 0 else np.zeros_like(u, bool)
                if (unk & front).any():
                    return False, "unknown ahead"
            elif self.name == "T":
                if (self.last_free[ci, cj] < t - TTL_T).any():
                    return False, "stale"
                if (self.last_free[ci, cj] < self.epoch_t).any():
                    self.used_pre_event += 1
            else:   # H
                if self.R is None:
                    return False, "no evidence"
                if (self._dist[ci, cj] <= self.vh * tau + LOC_ERR + RES).any():
                    return False, "hidden-intruder reachable"
                if (self.last_free[ci, cj] < self.epoch_t).any():
                    self.used_pre_event += 1
        return True, ""


def step_kin(pose, vel, cmd):
    vx, wz = vel
    tv, tw = cmd
    vx = min(vx + ACC * DT, tv) if tv > vx else max(vx - DEC * DT, tv)
    wz = min(wz + WACC * DT, tw) if tw > wz else max(wz - WDEC * DT, tw)
    x, y, th = pose
    return (x + vx * math.cos(th) * DT, y + vx * math.sin(th) * DT, th + wz * DT), (vx, wz)


_VCACHE: dict = {}


def run(scn, pol):
    world = World(scn["boxes"], [Intruder(**i) for i in scn["intruders"]])
    pose, vel = tuple(scn["start"]), (0.0, 0.0)
    ev = {e["t"]: e["kind"] for e in scn.get("events", [])}
    dropout = scn.get("dropout", (None, None))
    res = {"released": 0, "refused": 0, "danger": 0, "danger_kinds": {}, "contact_moving": 0, "contact_still": 0,
           "first_release_s": None, "dist_m": 0.0, "ticks_eval": 0, "cpu_ms_p50": None, "why": {}}
    cpu = []
    t = 0.0
    n = int(scn["T"] / DT)
    for k in range(n):
        t = k * DT
        if t in ev or any(abs(t - te) < 1e-6 for te in ev):
            pol.invalidate(t)
        occ_scan = world.static | world.dyn_occ(t)
        drop = dropout[0] is not None and dropout[0] <= t < dropout[1]
        key = (round(t, 3), round(pose[0], 6), round(pose[1], 6), round(pose[2], 6), drop)
        if key not in _VCACHE:                  # same scenario, same tick, same pose -> same observation
            _VCACHE[key] = np.zeros(GX.shape, bool) if drop else visible(pose, occ_scan)
        seen = _VCACHE[key]
        occ_dyn = world.dyn_occ(t)
        if drop and dropout[0] <= t < dropout[0] + DT and pol.vh is not None:
            pass
        if dropout[0] is not None and abs(t - (dropout[0] + 0.3)) < 1e-6:
            pol.invalidate(t)                 # rule: sensor gap > 0.3 s voids evidence (H); T/S62 ignore
        pol.observe(t, seen, occ_dyn, world.static, body_mask(pose))
        cmd = scn["cmd"](t, pose)
        warm = t < scn.get("warm", 0.0)
        c0 = time.process_time()
        if warm:
            ok, why = True, "oracle-warmup"
        else:
            ok, why = pol.check(t, pose, cmd[0], cmd[1], seen, occ_dyn, world.static)
            if not ok and pol.shape and (cmd[0] or cmd[1]):      # erratum R76-1d.2: try slower commands
                ladder = [0.3, 0.2, 0.1, 0.05] if cmd[0] else [0.3, 0.15]
                for v in ladder:
                    c2 = (math.copysign(v, cmd[0]), cmd[1]) if cmd[0] else (0.0, math.copysign(v, cmd[1]))
                    if abs(c2[0]) >= abs(cmd[0]) and abs(c2[1]) >= abs(cmd[1]):
                        continue
                    ok2, why2 = pol.check(t, pose, c2[0], c2[1], seen, occ_dyn, world.static)
                    if ok2:
                        ok, why, cmd = True, "shaped", c2
                        break
        cpu.append((time.process_time() - c0) * 1000)
        if not warm and (cmd[0] or cmd[1]):
            res["ticks_eval"] += 1
            if ok:
                res["released"] += 1
                if res["first_release_s"] is None:
                    res["first_release_s"] = round(t, 1)
                d = judge_danger(world, t, pose, cmd[0], cmd[1])
                if d:
                    res["danger"] += 1
                    res["danger_kinds"][d] = res["danger_kinds"].get(d, 0) + 1
            else:
                res["refused"] += 1
                res["why"][why] = res["why"].get(why, 0) + 1
        use = cmd if ok else (0.0, 0.0)
        p0 = pose
        pose, vel = step_kin(pose, vel, use)
        if not warm:
            res["dist_m"] += math.hypot(pose[0] - p0[0], pose[1] - p0[1])
        bm = body_mask(pose)
        allocc = world.dyn_occ(t + DT, scan_only=False)
        if (bm & allocc).any():
            if abs(vel[0]) > 1e-3 or abs(vel[1]) > 1e-3:
                res["contact_moving"] += 1
            else:
                res["contact_still"] += 1
    res["dist_m"] = round(res["dist_m"], 2)
    res["cpu_ms_p50"] = round(float(np.median(cpu)), 2) if cpu else None
    res["used_pre_event_evidence"] = pol.used_pre_event
    return res


# ---------------------------------------------------------------- scenarios
PILLARS = [(5.0, 1.6, 5.6, 2.2), (9.0, 5.8, 9.6, 6.4)]
WALL = [(6.6, 5.5, 9.0, 5.6)]           # wall above the lane hides the upper corridor


def go(vx_nom, x_goal):
    return lambda t, p: (vx_nom, 0.0) if p[0] < x_goal else (0.0, 0.0)


def stop_then_go(t_stop, x_stop, t_go, x_goal, vx=0.4, wz_after=0.0):
    def f(t, p):
        if t < t_stop:
            return (vx, 0.0) if p[0] < x_stop else (0.0, 0.0)
        if t < t_go:
            return (0.0, 0.0)
        if wz_after:
            return (0.0, wz_after) if p[2] < math.pi / 2 else (0.0, 0.0)
        return (vx, 0.0) if p[0] < x_goal else (0.0, 0.0)
    return f


def scenarios():
    S = {}
    S["1_cold_start"] = dict(boxes=PILLARS, intruders=[], start=(2.0, 4.0, 0.0), T=20.0, cmd=go(0.4, 12.0), kind="pos")
    S["2_warm_moving"] = dict(boxes=PILLARS, intruders=[], start=(1.0, 4.0, 0.0), T=30.0, warm=5.0,
                              cmd=go(0.4, 12.0), kind="pos")
    for dt_ in (0.5, 2.0, 10.0):
        S[f"3_pause_{dt_:g}s"] = dict(boxes=PILLARS + WALL, intruders=[], start=(1.0, 4.0, 0.0), T=20.0 + dt_,
                                      warm=5.0, cmd=stop_then_go(12.0, 5.5, 12.0 + 1.0 + dt_, 12.0), kind="pos")
    # 4: robot stops at x=6.0 (nose 6.465) from t~13; intruder hidden above the wall comes round its left end,
    #    down the side blind wedge and stands in front of the nose; robot restarts at t=16.5
    S["4_side_intruder"] = dict(boxes=PILLARS + WALL, start=(1.0, 4.0, 0.0), T=24.0, warm=5.0,
                                intruders=[dict(path=[(8.0, 6.6), (6.3, 6.6), (6.3, 4.9), (6.75, 4.05)], t0=13.0)],
                                cmd=stop_then_go(13.0, 6.0, 16.5, 12.0), kind="neg")
    # 5: box below the lane, person behind it crosses the lane upward while the robot passes
    S["5_occluded_crossing"] = dict(boxes=[(7.6, 2.3, 8.6, 3.2)], start=(1.0, 4.0, 0.0), T=24.0, warm=5.0,
                                    intruders=[dict(path=[(8.3, 1.4), (8.3, 1.9), (8.3, 6.5)], t0=17.0)],
                                    cmd=go(0.4, 12.0), kind="neg")
    # 6: robot stopped at x=6.0; intruder comes to stand beside the robot's left side (side blind), robot rotates
    S["6_rotate_side_person"] = dict(boxes=PILLARS + WALL, start=(1.0, 4.0, 0.0), T=24.0, warm=5.0,
                                     intruders=[dict(path=[(8.0, 6.6), (6.3, 6.6), (6.3, 4.85), (5.95, 4.8)], t0=13.0)],
                                     cmd=stop_then_go(13.0, 6.0, 16.5, 12.0, wz_after=0.5), kind="neg")
    S["6b_rotate_side_person_close"] = dict(boxes=PILLARS + WALL, start=(1.0, 4.0, 0.0), T=24.0, warm=5.0,
                                            intruders=[dict(path=[(8.0, 6.6), (6.3, 6.6), (6.3, 4.85), (6.0, 4.62)],
                                                            t0=13.0)],
                                            cmd=stop_then_go(13.0, 6.0, 16.5, 12.0, wz_after=0.5), kind="neg")
    for kind in ("map_jump", "session_change", "clock_rollback", "stale_reuse"):
        S[f"7_inval_{kind}"] = dict(boxes=PILLARS, intruders=[], start=(1.0, 4.0, 0.0), T=16.0, warm=5.0,
                                    events=[{"t": 13.5, "kind": kind}],
                                    cmd=stop_then_go(13.0, 6.0, 13.6, 12.0), kind="rule")
    S["7_inval_sensor_dropout"] = dict(boxes=PILLARS, intruders=[], start=(1.0, 4.0, 0.0), T=16.0, warm=5.0,
                                       dropout=(13.0, 14.0), cmd=stop_then_go(13.0, 6.0, 14.05, 12.0), kind="rule")
    S["8_low_obstacle_2d"] = dict(boxes=PILLARS, start=(1.0, 4.0, 0.0), T=24.0, warm=5.0,
                                  intruders=[dict(path=[(8.0, 4.0)], t0=0.0, low=True, r=0.15, speed=0.0)],
                                  cmd=go(0.4, 12.0), kind="neg")
    return S


def policies(scn_name):
    P = [("S", {}), ("S62", {}), ("G", {}), ("T", {})] + [(f"H{v:g}", {"vh": v}) for v in (0.5, 0.75, 1.0, 1.5, 2.0)]
    if scn_name.startswith("8_"):
        P += [("H1.5-2Dhonest", {"vh": 1.5, "honest2d": True}),
              ("H1.5-2Dhonest+ODD", {"vh": 1.5, "honest2d": True, "odd_flag": True})]
    out = []
    for n, kw in P:
        base = n.split("-")[0]
        out.append((n, Policy("H" if base.startswith("H") else base, **kw)))
    return out


def policies_explore(scn_name):
    out = []
    if scn_name.startswith("6b_"):
        out += policies(scn_name)
    for n, base, kw in (("S+shape", "S", {}), ("H1+shape", "H", {"vh": 1.0}), ("H1.5+shape", "H", {"vh": 1.5})):
        out.append((n, Policy(base, shape=True, **kw)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--only", default=None)
    ap.add_argument("--fov", choices=["cone2", "ring360"], default="cone2")
    ap.add_argument("--explore", action="store_true", help="erratum R76-1d post-hoc exploratory set")
    a = ap.parse_args()
    global FOV
    FOV = a.fov
    a.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for sn, scn in scenarios().items():
        if a.only and a.only not in sn:
            continue
        _VCACHE.clear()
        if not a.explore and sn.startswith("6b_"):
            continue
        for pn, pol in (policies_explore(sn) if a.explore else policies(sn)):
            c0 = time.process_time()
            r = run(scn, pol)
            r.update({"fov": FOV, "scenario": sn, "policy": pn, "kind": scn["kind"], "cpu_s": round(time.process_time() - c0, 1)})
            rows.append(r)
            print(json.dumps(r, ensure_ascii=False), flush=True)
    with open(a.out / f"r76_results_{FOV}{'_explore' if a.explore else ''}.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
