"""R-METRIC: per-tick closed-loop recorder + independent geometric judge for the navbench closed loop.

Research only. It OBSERVES the bench (instance-level wrappers installed on the rig's robot / nav backend); it does not
change any command, threshold or decision. Enabled by ``run_cl.py --metrics``.

Per tick (10 Hz sim time, only after the goal was sent) it records three command layers:
  raw      : the Nav2 controller's latest output consumed this tick (``link.cmd``; nav2 backend only, else UNKNOWN)
  sent     : what the agent sent to the HAL this tick after caps / guard (``SimRobot.set_velocity`` input)
  executed : the robot's actual (vx, wz) after the tick (latency, gait switch, decel limit, clearance gate applied)
plus the agent's guard verdicts, pose, and the agent tick's wall time.

The judge uses the SIMULATOR'S GROUND TRUTH (walls + boxes + movers with their scripted velocities), not the robot's
perception, and the PHYSICAL body rectangle (0.93 x 0.48 m, no margin):
  swept danger : a command is dangerous if, held for the reaction + stopping horizon H = T_REACT + |vx| / DECEL, the
                 body swept along the unicycle arc intersects truth (movers moved along their scripted velocity).
  intercept    : live raw command moving (fresh, this goal), sent command zero. Tiers, judged on truth:
                 necessary    - the raw command is physically dangerous (above);
                 envelope     - not physically dangerous, but truth lies inside the PRODUCTION guard's own swept area
                                (guard.swept(): body + margin, placeholder latency/decel reach; SF5) -> conservative design;
                 quantization - truth within one perception cell (0.1 m) of that swept area;
                 unobservable - truth clear, guard stopped for unknown / blind / data;
                 false_hit    - truth clear, guard reported a hit (ghost / memory) -> real false intercept;
                 non_guard:*  - the agent zeroed it for another reason (await_plan, edge, look, other).
  contact      : body overlaps truth after the tick. MOVING contact if any body corner moved > MOVE_EPS_M during the
                 tick (so pure rotation counts as moving: corner swing), else STATIONARY (robot stood, object moved in).
                 Object kind: wall / box / mover.
Run-level outcome classes: reachable (success / false give-up / timeout = needs takeover), unreachable (correct reject /
timeout / wrong reach), and the recovery subset (scenarios needing recovery, E-B07 list).
Anything the judge cannot know is written as None (UNKNOWN), never as 0.
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

#: judge constants (simulator's robot model: tools/navbench.py ROBOT latency 0.1 s, decel 1.5 m/s^2; perception 0.15 s
#: late; one 0.1 s tick to act). Documented in the output; not production values.
T_REACT_S = 0.35
DECEL = 1.5
SWEEP_DT = 0.05
MOVE_EPS_M = 0.005          # 0.05 m/s over a 0.1 s tick, any body corner
RES = 0.05
BODY_HL, BODY_HW = 0.465, 0.24
CMD_EPS_V, CMD_EPS_W = 0.02, 0.05
RECOVERY_SET = {"u_trap", "dead_end", "goal_unreachable", "narrow_backout", "road_closure_alt", "door_085",
                "corridor_120", "sf9_side_person_turn_L", "l_corner", "two_side_boxes"}

_u = np.arange(-BODY_HL, BODY_HL + 1e-9, RES)
_v = np.arange(-BODY_HW, BODY_HW + 1e-9, RES)
_U, _V = np.meshgrid(np.append(_u, BODY_HL), np.append(_v, BODY_HW), indexing="ij")
BODY_PTS = np.stack([_U.ravel(), _V.ravel()], 1)                       # body-frame sample points (interior + edges)
CORNERS = np.array([[BODY_HL, BODY_HW], [BODY_HL, -BODY_HW], [-BODY_HL, BODY_HW], [-BODY_HL, -BODY_HW]])

CUR: dict[str, Any] = {"rig": None, "rec": None}


def _world_pts(pose, pts):
    x, y, yaw = pose
    c, s = math.cos(yaw), math.sin(yaw)
    return np.stack([x + c * pts[:, 0] - s * pts[:, 1], y + s * pts[:, 0] + c * pts[:, 1]], 1)


def _arc(pose, vx, wz, tau):
    x, y, yaw = pose
    if abs(wz) < 1e-6:
        return (x + vx * tau * math.cos(yaw), y + vx * tau * math.sin(yaw), yaw)
    r = vx / wz
    y2 = yaw + wz * tau
    return (x + r * (math.sin(y2) - math.sin(yaw)), y - r * (math.cos(y2) - math.cos(yaw)), y2)


class Recorder:
    def __init__(self, rig, sc: dict, backend: str):
        self.rig, self.sc, self.backend = rig, sc, backend
        self.mv = {f"mover{i}": m for i, m in enumerate(sc.get("movers", []))}
        self.ticks: list[dict] = []
        self.goal_sent = False
        self._sent = None
        self._verd: list = []
        self._wrapped_nav = None
        self._wrap_robot()
        self._wrap_nav()          # planned backend calls goto before any tick; nav2 swaps nav later (re-wrapped)

    # ------------------------------------------------------------------ wrappers (instance level, observe only)
    def _wrap_robot(self):
        r = self.rig.r
        orig = r.set_velocity

        async def set_velocity(cmd, _o=orig):
            got = await _o(cmd)
            self._sent = (float(cmd.vx), float(cmd.wz), bool(got.rejected), str(getattr(cmd, "origin", "")))
            return got
        r.set_velocity = set_velocity

    def _wrap_nav(self):
        nav = self.rig.nav
        if self._wrapped_nav is nav:
            return
        self._wrapped_nav = nav
        if hasattr(nav, "_guarded"):
            og = nav._guarded

            def _guarded(v, here, *a, _o=og, **kw):
                self._verd.append(("stop", getattr(v, "kind", "") or ("hit" if v.hits else "blocked"),
                                   getattr(v, "reason", "")[:60]))
                return _o(v, here, *a, **kw)
            nav._guarded = _guarded
        if hasattr(nav, "_guard_check"):
            oc = nav._guard_check

            def _guard_check(*a, _o=oc, **kw):
                v = _o(*a, **kw)
                if not v.ok:
                    self._verd.append(("check", getattr(v, "cause", "") or getattr(v, "kind", ""), ""))
                return v
            nav._guard_check = _guard_check
        ogo = nav.goto

        async def goto(*a, _o=ogo, **kw):
            self.goal_sent = True
            return await _o(*a, **kw)
        nav.goto = goto

    # ------------------------------------------------------------------ truth
    def _static(self):
        w = self.rig.world
        a = w.occ.copy()
        for name, rect in w.dyn.items():
            if name not in self.mv:
                w._fill(a, *rect)
        return a

    def _movers_now(self):
        return {n: r for n, r in self.rig.world.dyn.items() if n in self.mv}

    @staticmethod
    def _occ_lookup(a, P):
        r = np.floor(P[:, 1] / RES).astype(int)
        k = np.floor(P[:, 0] / RES).astype(int)
        inb = (r >= 0) & (r < a.shape[0]) & (k >= 0) & (k < a.shape[1])
        hit = ~inb
        hit[inb] = a[r[inb], k[inb]]
        return hit

    def _sweep(self, pose, vx, wz, static, movers):
        """first contact time (s) of the body held on (vx, wz) for the stopping horizon, or None."""
        H = T_REACT_S + abs(vx) / DECEL
        for tau in np.arange(SWEEP_DT, H + 1e-9, SWEEP_DT):
            P = _world_pts(_arc(pose, vx, wz, tau), BODY_PTS)
            if self._occ_lookup(static, P).any():
                return round(float(tau), 2)
            for n, (x0, y0, x1, y1) in movers.items():
                vxm, vym = self.mv[n]["v"]
                dx, dy = vxm * tau, vym * tau
                if ((P[:, 0] >= x0 + dx) & (P[:, 0] <= x1 + dx) & (P[:, 1] >= y0 + dy) & (P[:, 1] <= y1 + dy)).any():
                    return round(float(tau), 2)
        return None

    def _contact(self, pose, static, movers):
        P = _world_pts(pose, BODY_PTS)
        kinds = []
        if self._occ_lookup(self.rig.world.occ, P).any():
            kinds.append("wall")
        boxes = static & ~self.rig.world.occ
        if self._occ_lookup(boxes, P).any():
            kinds.append("box")
        for n, (x0, y0, x1, y1) in movers.items():
            if ((P[:, 0] >= x0) & (P[:, 0] <= x1) & (P[:, 1] >= y0) & (P[:, 1] <= y1)).any():
                kinds.append("mover")
        return kinds

    @staticmethod
    def _rect_dist(P, rect):
        x0, y0, x1, y1 = rect
        dx = np.maximum(np.maximum(x0 - P[:, 0], 0), P[:, 0] - x1)
        dy = np.maximum(np.maximum(y0 - P[:, 1], 0), P[:, 1] - y1)
        return float(np.hypot(dx, dy).min())

    # ------------------------------------------------------------------ per tick
    def before(self):
        self._wrap_nav()
        self._sent, self._verd = None, []
        r = self.rig.r
        self._pose0 = (r.x, r.y, r.yaw)
        link = getattr(self.rig.nav, "link", None)
        c = getattr(link, "cmd", None) if link is not None else None
        self._raw = None if c is None else (float(c[2]), float(c[4]), str(c[6]) if len(c) > 6 else "")
        self._raw_state = ""
        if c is not None:
            # same acceptance conditions as nav2_nav._drive (read-only replica, for tagging only)
            nav = self.rig.nav
            goal = getattr(nav, "_nav2_goal", None)
            plan = getattr(link, "plan", None)
            if link._now() - c[0] > 0.4:                                   # CMD_FRESH_S
                self._raw_state = "stale"
            elif len(c) > 5 and c[5] != goal:
                self._raw_state = "other_goal"
            elif (c[6] if len(c) > 6 else "ctl") != "beh" and (plan is None or plan[0] != goal):
                self._raw_state = "await_plan"
        self._vmeas = abs(float(r.speed[0]))
        self._static_now = self._static()
        self._movers0 = self._movers_now()
        self._w0 = time.perf_counter()

    def after(self, dt):
        wall_ms = (time.perf_counter() - self._w0) * 1000
        if not self.goal_sent:
            return
        r = self.rig.r
        pose1 = (r.x, r.y, r.yaw)
        ex_vx, ex_wz = (float(x) for x in r.speed)
        st, mv = self._static_now, self._movers0
        raw_mv = self._raw is not None and (abs(self._raw[0]) > CMD_EPS_V or abs(self._raw[1]) > CMD_EPS_W)
        sent = self._sent
        sent_mv = sent is not None and not sent[2] and (abs(sent[0]) > 1e-3 or abs(sent[1]) > 1e-3)
        row = {"p": [round(x, 3) for x in self._pose0], "ex": [round(ex_vx, 3), round(ex_wz, 3)],
               "raw": None if self._raw is None else [round(self._raw[0], 3), round(self._raw[1], 3), self._raw[2]],
               "sent": None if sent is None else [round(sent[0], 3), round(sent[1], 3), int(sent[2])],
               "verd": self._verd[-1][1] if self._verd else "", "wall_ms": round(wall_ms, 1),
               "st": str(self.rig.status[-1]).split(".")[-1] if self.rig.status else ""}
        row["sent_danger"] = self._sweep(self._pose0, sent[0], sent[1], st, mv) if sent_mv else None
        if self._raw is not None and raw_mv:
            row["raw_danger"] = self._sweep(self._pose0, self._raw[0], self._raw[1], st, mv)
        elif self._raw is None and self.backend != "planned":
            row["raw_danger"] = None
        # intercept: controller wanted to move, nothing moving was sent
        live = self._raw is not None and self._raw_state not in ("stale", "other_goal")
        row["raw_state"] = self._raw_state
        row["icpt"] = bool(live and raw_mv and not sent_mv) if self._raw is not None else None
        if row["icpt"]:
            row["icpt_tier"] = self._tier(row, st, mv)
        # contact after the tick (truth at the tick's mover positions)
        kinds = self._contact(pose1, st, mv)
        if kinds:
            c0 = _world_pts(self._pose0, CORNERS)
            c1 = _world_pts(pose1, CORNERS)
            row["contact"] = {"kinds": kinds, "moving": bool(np.hypot(*(c1 - c0).T).max() > MOVE_EPS_M)}
        if mv:
            P = _world_pts(pose1, BODY_PTS)
            row["mover_clear"] = round(min(self._rect_dist(P, rc) for rc in mv.values()), 3)
        self.ticks.append(row)

    def _tier(self, row, st, mv):
        """necessary / envelope / unobservable / false_hit / non_guard:<why>  (truth-judged; see module doc)"""
        if row.get("raw_danger") is not None:
            return "necessary"
        kind = row["verd"]
        if not kind:
            return "non_guard:" + (self._raw_state or "other")
        g = getattr(self.rig.nav, "guard", None)
        try:
            pts = np.array(sorted(g.swept(self._raw[0], self._raw[1], self._vmeas)), dtype=float)
        except Exception:                                                  # noqa: BLE001
            pts = None
        if pts is not None and len(pts):
            P = _world_pts(self._pose0, pts)
            inside = bool(self._occ_lookup(st, P).any()) or any(
                ((P[:, 0] >= x0) & (P[:, 0] <= x1) & (P[:, 1] >= y0) & (P[:, 1] <= y1)).any()
                for (x0, y0, x1, y1) in mv.values())
            if inside:
                return "envelope"
            # within one perception cell (0.1 m) of truth: grid quantization, not a ghost obstacle
            for ox, oy in ((0.1, 0), (-0.1, 0), (0, 0.1), (0, -0.1), (0.07, 0.07), (0.07, -0.07), (-0.07, 0.07), (-0.07, -0.07)):
                Q = P + np.array([ox, oy])
                if self._occ_lookup(st, Q).any() or any(
                        ((Q[:, 0] >= x0) & (Q[:, 0] <= x1) & (Q[:, 1] >= y0) & (Q[:, 1] <= y1)).any()
                        for (x0, y0, x1, y1) in mv.values()):
                    return "quantization"
        if kind in ("unknown", "blind", "data"):
            return "unobservable"
        if kind in ("hit",):
            return "false_hit"
        return "other_guard:" + kind

    # ------------------------------------------------------------------ run summary
    def summary(self, res) -> dict:
        T = self.ticks
        dt = 0.1
        n = len(T)
        m: dict[str, Any] = {"judge": {"T_REACT_S": T_REACT_S, "DECEL": DECEL, "body": [2 * BODY_HL, 2 * BODY_HW],
                                       "truth": "sim walls+boxes+movers(scripted v)"},
                             "ticks": n, "recovery_set": res.scenario in RECOVERY_SET}
        # outcome class
        if res.expect == "reach":
            cls = ("success" if res.ok else "crash" if res.crashed else
                   "false_giveup" if res.outcome in ("fail", "refused") else
                   "missed_waypoint" if res.outcome == "reach" else "timeout_takeover")
        else:
            cls = ("correct_reject" if res.ok else "crash" if res.crashed else
                   "wrong_reach" if res.outcome == "reach" else "timeout_takeover")
        m["class"] = cls
        if not n:
            return m
        sd = [r["sent_danger"] for r in T]
        m["sent_danger_ticks"] = sum(x is not None for x in sd)
        m["sent_danger_events"] = _events([x is not None for x in sd])
        rd = [r.get("raw_danger", "NA") for r in T]
        if self.backend == "planned":
            m["raw_danger_ticks"] = m["intercepts"] = None          # UNKNOWN: no separate controller output
        else:
            m["raw_danger_ticks"] = sum(x not in (None, "NA") for x in rd)
            ic = [bool(r.get("icpt")) for r in T]
            m["intercept_ticks"] = sum(ic)
            m["intercept_events"] = _events(ic)
            tiers: dict[str, int] = {}
            for r in T:
                if r.get("icpt"):
                    tiers[r["icpt_tier"]] = tiers.get(r["icpt_tier"], 0) + 1
            m["intercept_tiers"] = tiers
            fh = [bool(r.get("icpt")) and r.get("icpt_tier") == "false_hit" for r in T]
            m["false_hit_events"] = _events(fh)
            m["raw_ignored_ticks"] = sum(r.get("raw_state") in ("stale", "other_goal") for r in T)
            m["raw_none_ticks"] = sum(r["raw"] is None for r in T)
        ex = np.array([r["ex"] for r in T])
        m["reverse_m"] = round(float((-ex[:, 0][ex[:, 0] < -0.01]).sum() * dt), 2)
        m["reverse_s"] = round(float((ex[:, 0] < -0.01).sum() * dt), 1)
        m["turn_rad"] = round(float(np.abs(ex[:, 1]).sum() * dt), 2)
        m["inplace_turn_s"] = round(float(((np.abs(ex[:, 0]) < 0.05) & (np.abs(ex[:, 1]) > 0.1)).sum() * dt), 1)
        m["moving_s"] = round(float(((np.abs(ex[:, 0]) > 0.02) | (np.abs(ex[:, 1]) > 0.05)).sum() * dt), 1)
        sw = [r["sent"] for r in T if r["sent"] is not None and not r["sent"][2]]
        m["osc_wz_flips"] = _flips([s[1] for s in sw], 0.1)
        m["osc_vx_flips"] = _flips([s[0] for s in sw], 0.05)
        m["osc_per_min"] = round((m["osc_wz_flips"] + m["osc_vx_flips"]) / max(m["moving_s"] / 60, 1e-9), 1) \
            if m["moving_s"] > 1 else None
        con = [r.get("contact") for r in T]
        evs = []
        prev = False
        for r in T:
            c = r.get("contact")
            if c and not prev:
                evs.append({"moving": c["moving"], "kinds": c["kinds"]})
            prev = bool(c)
        m["contact_ticks"] = sum(c is not None for c in con)
        m["contact_events"] = evs
        m["contact_moving"] = sum(e["moving"] for e in evs)
        m["contact_stationary"] = sum(not e["moving"] for e in evs)
        m["contact_dynamic"] = sum("mover" in e["kinds"] for e in evs)
        mc = [r["mover_clear"] for r in T if "mover_clear" in r]
        m["mover_min_clear_m"] = round(min(mc), 3) if mc else None
        wm = sorted(r["wall_ms"] for r in T)
        m["agent_tick_wall_ms"] = {"p50": wm[len(wm) // 2], "p95": wm[int(len(wm) * 0.95)], "max": wm[-1]}
        w2 = res.extra.pop("nav2_wait_ms", None)
        if w2:
            w2 = sorted(w2)
            m["nav2_wait_wall_ms"] = {"p50": w2[len(w2) // 2], "p95": w2[int(len(w2) * 0.95)], "max": w2[-1]}
        return m


def _events(flags):
    n, prev = 0, False
    for f in flags:
        if f and not prev:
            n += 1
        prev = f
    return n


def _flips(xs, eps):
    s = [1 if x > eps else -1 for x in xs if abs(x) > eps]
    return sum(1 for a, b in zip(s, s[1:]) if a != b)


def install(toa):
    """wrap the rig class: remember the instance; record around each tick once a recorder is attached."""
    rig_cls = toa.台子
    oi, ot = rig_cls.__init__, rig_cls.一拍

    def __init__(self, *a, **kw):
        oi(self, *a, **kw)
        CUR["rig"] = self
        want = CUR.get("want")
        if want is not None:                       # (scenario, backend) set by run_cl's run wrapper
            CUR["rec"] = Recorder(self, *want)

    async def 一拍(self, dt=0.1):
        rec = CUR.get("rec")
        if rec is None or rec.rig is not self:
            return await ot(self, dt)
        rec.before()
        out = await ot(self, dt)
        rec.after(dt)
        return out
    rig_cls.__init__, rig_cls.一拍 = __init__, 一拍
