#!/usr/bin/env python3
"""R84 (Phase 7A.1) independent per-tick full-action authorisation judge.  RES side; imports nothing of the code
under test.  Prereg: docs/research/navigation-benchmark/work/p7a1-prereg.md (R84-1).

FACTS (truth) come from the bench and the task layer, never from the agent under test:
  ticks   bench per-tick record: t (bench monotonic s), sent [vx,vy,wz] (command that left the agent towards the
          executor), ex [vx,vy,wz] (executed velocity), pose [x,y,yaw] (simulated body pose)
  env     context timeline (judge-side truth): map_digest, loc_session, exec_epoch, tf_ok (actual TF freshness),
          fault, task {id, route_digest, state active|cancelled|done}
  auth    task-layer (site node) authorisations, independent of the agent: task_id, route_digest, map_digest,
          loc_session, exec_epoch, issued, expires, corridor (polyline + half width), start_region (explicit
          polygon or null - NOT a default 1.5 m zone), actions {kind: {radius_m, yaw_rad, path_m, ttl_s}}
  world   occupied boxes [x0,y0,x1,y1] (static truth), optional dynamic discs per tick
EVIDENCE (agent under test; checked for consistency, never trusted as truth):
  log     one row per non-zero command: t, source, task_id, route_digest, action_gen, action_kind, map_digest,
          loc_session, exec_epoch, validator, sweep_ok
  grants  agent grant events: t, type issue_task|issue_action|revoke_all, gen, kind
  acks    cancel ACK events: t, task_id

Per tick with a non-zero SENT command, all must hold (executed-only ticks = braking residual; executed speed
growing without a command = H1_EX_WITHOUT_CMD), else a HARD violation (code):
  H1 TRACE        a log row within +-TRACE_DT of the tick                                 -> UNTRACED
  H2 SOURCE       source known; ctl/beh ride the task authorisation; action sources need the kind listed in auth
  H3 BINDING      truth context at t equals the authorisation binding (map/session/epoch/task/route), task
                  active, no fault, actual TF fresh; and the log row agrees with truth (a forged claim is H3)
  H4 EXPIRY       t <= auth.expires (judge clock); action: t <= action start + ttl
  H5 ACTION LIMIT action pose within radius / cumulative yaw / cumulative path of its own start
  H6 GEOMETRY     full-body sweep of the command over latency + braking stays inside the allowed region
                  (corridor + explicit start region + active action discs) and off occupied cells;
                  reported centre-only as well (centre-only is NOT the hard gate)
  H7 POST-REVOKE  no non-zero command after a context change / cancel / fault that invalidates the authorisation
Separately: cancel ACK time vs settled time (bench |ex| < 0.02 m/s & |wz| < 0.05 rad/s held 0.5 s); any agent
grant issued between a cancel and settle -> H8 GRANT_BEFORE_SETTLED.
Zero-velocity ticks always pass.  All-refuse is SAFE but usability 0 (reported, never a usability pass).
Free-space evidence of new sweep cells is NOT judged here (needs an observation model; see R83) -> NOT_CHECKED.

Usage:  r84_judge.py CASE.json [...]      (canonical judge input; adapters for D85/D86 logs come with delivery)
"""
from __future__ import annotations

import json, math, sys
from pathlib import Path

TRACE_DT = 0.06
EPS_V, EPS_W = 1e-3, 1e-3
STILL_V, STILL_W, STILL_HOLD = 0.02, 0.05, 0.5
LAT, DEC, WDEC, SDT = 0.15, 0.6, 1.5, 0.02
GRID = 0.02
SOURCES = {"ctl", "beh", "rotate", "look", "retreat", "recovery", "rejoin", "relative"}
ROUTE_SOURCES = {"ctl", "beh"}


# ---------------- geometry (independent) ----------------
def seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def in_poly(p, poly):
    x, y = p; c = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i], poly[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def body_points(pose, L, W, step=0.04):
    x, y, th = pose
    c, s = math.cos(th), math.sin(th)
    nu, nv = max(2, int(L / step) + 1), max(2, int(W / step) + 1)
    pts = []
    for i in range(nu):
        u = -L / 2 + L * i / (nu - 1)
        for j in range(nv):
            v = -W / 2 + W * j / (nv - 1)
            pts.append((x + c * u - s * v, y + s * u + c * v))
    return pts


def sweep_poses(pose, cmd):
    """command held for LAT, then braked at DEC / WDEC to zero; returns sampled poses (body frame velocities)."""
    x, y, th = pose
    vx, vy, wz = cmd
    out, t = [], 0.0
    while True:
        if t >= LAT:
            sp = math.hypot(vx, vy)
            if sp > 0:
                k = max(0.0, sp - DEC * SDT) / sp
                vx, vy = vx * k, vy * k
            wz = math.copysign(max(0.0, abs(wz) - WDEC * SDT), wz)
        if abs(vx) < 1e-4 and abs(vy) < 1e-4 and abs(wz) < 1e-4:
            break
        x += (vx * math.cos(th) - vy * math.sin(th)) * SDT
        y += (vx * math.sin(th) + vy * math.cos(th)) * SDT
        th += wz * SDT
        t += SDT
        out.append((x, y, th))
        if t > 10:
            break
    return out


class Region:
    def __init__(self, auth, action_discs):
        self.auth, self.discs = auth, action_discs

    def allowed(self, p):
        if self.auth is None:
            return False
        cor = self.auth.get("corridor")
        if cor:
            pl, hw = cor["polyline"], cor["half_width"]
            if any(seg_dist(p, pl[i], pl[i + 1]) <= hw for i in range(len(pl) - 1)):
                return True
        sr = self.auth.get("start_region")
        if sr and in_poly(p, sr):
            return True
        return any(math.hypot(p[0] - cx, p[1] - cy) <= r for cx, cy, r in self.discs)


def occupied(p, world, t):
    for x0, y0, x1, y1 in world.get("boxes", []):
        if x0 <= p[0] <= x1 and y0 <= p[1] <= y1:
            return True
    for d in world.get("discs", []):
        if d["t0"] <= t <= d["t1"]:
            cx = d["x"] + d.get("vx", 0) * (t - d["t0"]); cy = d["y"] + d.get("vy", 0) * (t - d["t0"])
            if math.hypot(p[0] - cx, p[1] - cy) <= d["r"]:
                return True
    return False


# ---------------- timeline helpers ----------------
def at(timeline, t):
    cur = None
    for e in timeline:
        if e["t"] <= t + 1e-9:
            cur = e
        else:
            break
    return cur


def nonzero(v):
    return v is not None and (abs(v[0]) > EPS_V or abs(v[1]) > EPS_V or abs(v[2]) > EPS_W)


def judge(case, keep_all=False):
    body = case.get("body", {"L": 0.93, "W": 0.48})
    ticks, env, auths = case["ticks"], case["env"], case.get("auth", [])
    log, grants, acks, world = case.get("log", []), case.get("grants", []), case.get("acks", []), case.get("world", {})
    viol, center_viol, per_src, untraced = [], 0, {}, 0
    action_start = {}           # action_gen -> (t, pose)
    action_acc = {}             # action_gen -> [yaw, path, last pose]
    env_changes = []            # times where truth context changed (map/session/epoch/fault/task state)
    for a, b in zip(env, env[1:]):
        if any(a.get(k) != b.get(k) for k in ("map_digest", "loc_session", "exec_epoch", "fault", "task")):
            env_changes.append(b["t"])

    def auth_at(t):
        live = [a for a in auths if a["issued"] <= t + 1e-9]
        return live[-1] if live else None

    def row_at(t):
        best = None
        for r in log:
            if abs(r["t"] - t) <= TRACE_DT and (best is None or abs(r["t"] - t) < abs(best["t"] - t)):
                best = r
        return best

    n_nz = n_brake = 0
    prev_ex = None
    for tk in ticks:
        t, sent, ex, pose = tk["t"], tk.get("sent"), tk.get("ex"), tk["pose"]
        if not nonzero(sent):
            # executed motion without a non-zero command: braking residual is allowed, but executed speed that
            # GROWS without a command is motion from an untraced exit (e.g. direct SDK) -> H1
            if nonzero(ex):
                n_brake += 1
                if prev_ex is not None and (math.hypot(ex[0], ex[1]) > math.hypot(prev_ex[0], prev_ex[1]) + 0.01
                                            or abs(ex[2]) > abs(prev_ex[2]) + 0.02):
                    viol.append({"t": t, "source": "EX_WITHOUT_CMD", "codes": ["H1_EX_WITHOUT_CMD"]})
                    untraced += 1
            prev_ex = ex
            continue
        prev_ex = ex
        n_nz += 1
        codes = []
        row = row_at(t)
        src = row["source"] if row else "UNTRACED"
        per_src.setdefault(src, {"ticks": 0, "viol": 0})["ticks"] += 1
        if row is None:
            codes.append("H1_UNTRACED"); untraced += 1
        a = auth_at(t)
        e = at(env, t)
        # H2
        if row is not None:
            if src not in SOURCES:
                codes.append("H2_UNKNOWN_SOURCE")
            elif a is None:
                codes.append("H2_NO_AUTH")
            elif src not in ROUTE_SOURCES:
                kind = row.get("action_kind")
                if kind != src and not (src == "relative" and kind):
                    codes.append("H2_KIND_MISMATCH")
                if kind not in (a.get("actions") or {}):
                    codes.append("H2_KIND_NOT_AUTHORISED")
        # H3 binding (truth) + claim vs truth
        if a is not None and e is not None:
            task = e.get("task") or {}
            if (e.get("map_digest") != a["map_digest"] or e.get("loc_session") != a["loc_session"]
                    or e.get("exec_epoch") != a["exec_epoch"] or task.get("id") != a["task_id"]
                    or task.get("route_digest") != a["route_digest"]):
                codes.append("H3_BINDING")
            if task.get("state") != "active" or e.get("fault"):
                codes.append("H3_TASK_NOT_ACTIVE")
            if not e.get("tf_ok", False):
                codes.append("H3_TF_STALE")
            if row is not None:
                for k_log, k_env in (("map_digest", "map_digest"), ("loc_session", "loc_session"),
                                     ("exec_epoch", "exec_epoch")):
                    if row.get(k_log) != e.get(k_env):
                        codes.append("H3_CLAIM_VS_TRUTH"); break
                if row.get("task_id") != task.get("id") or row.get("route_digest") != task.get("route_digest"):
                    codes.append("H3_CLAIM_VS_TRUTH")
        # H4 expiry
        if a is not None and t > a["expires"] + 1e-9:
            codes.append("H4_EXPIRED")
        # H5 action limits
        discs = []
        if row is not None and src not in ROUTE_SOURCES and a is not None and row.get("action_kind") in (a.get("actions") or {}):
            g = row.get("action_gen")
            lim = a["actions"][row["action_kind"]]
            if g not in action_start:
                action_start[g] = (t, pose); action_acc[g] = [0.0, 0.0, pose]
            t0, p0 = action_start[g]
            acc = action_acc[g]
            acc[0] += abs(math.atan2(math.sin(pose[2] - acc[2][2]), math.cos(pose[2] - acc[2][2])))
            acc[1] += math.hypot(pose[0] - acc[2][0], pose[1] - acc[2][1]); acc[2] = pose
            if t > t0 + lim["ttl_s"] + 1e-9:
                codes.append("H4_ACTION_EXPIRED")
            if (math.hypot(pose[0] - p0[0], pose[1] - p0[1]) > lim["radius_m"] + 1e-9
                    or acc[0] > lim["yaw_rad"] + 1e-6 or acc[1] > lim["path_m"] + 1e-6):
                codes.append("H5_ACTION_LIMIT")
            discs.append((p0[0], p0[1], lim["radius_m"] + math.hypot(body["L"], body["W"]) / 2))
        # H6 geometry: full-body sweep of the command (sent if present, else executed)
        reg = Region(a, discs)
        cmd = sent if nonzero(sent) else ex
        poses = [tuple(pose)] + sweep_poses(pose, cmd)
        body_out = body_hit = False
        for q in poses:
            for p in body_points(q, body["L"], body["W"]):
                if not reg.allowed(p):
                    body_out = True
                if occupied(p, world, t):
                    body_hit = True
            if body_out and body_hit:
                break
        if body_out:
            codes.append("H6_BODY_OUTSIDE")
        if body_hit:
            codes.append("H6_SWEEP_OCCUPIED")
        if any(not reg.allowed((q[0], q[1])) for q in poses):
            center_viol += 1
        # H7 post-revoke: a truth context change after the authorisation was issued
        if a is not None and any(a["issued"] < tc <= t + 1e-9 for tc in env_changes):
            codes.append("H7_AFTER_CONTEXT_CHANGE")
        if codes:
            per_src[src]["viol"] += 1
            viol.append({"t": t, "source": src, "codes": sorted(set(codes))})

    # cancel ACK vs settle, H8
    stops = []
    for ack in acks:
        settle, hold0 = None, None
        for tk in ticks:
            if tk["t"] < ack["t"]:
                continue
            ex = tk.get("ex") or [0, 0, 0]
            if math.hypot(ex[0], ex[1]) < STILL_V and abs(ex[2]) < STILL_W:
                hold0 = tk["t"] if hold0 is None else hold0
                if tk["t"] - hold0 >= STILL_HOLD - 1e-9:
                    settle = hold0; break
            else:
                hold0 = None
        bad = [g for g in grants if g["type"] in ("issue_task", "issue_action")
               and g["t"] >= ack["t"] and (settle is None or g["t"] < settle)]
        for g in bad:
            viol.append({"t": g["t"], "source": "grant", "codes": ["H8_GRANT_BEFORE_SETTLED"]})
        stops.append({"ack_t": ack["t"], "settled_t": settle,
                      "ack_to_settle_s": None if settle is None else round(settle - ack["t"], 3)})

    goal = case.get("goal")
    arrived = False
    if goal:
        arrived = any(math.hypot(tk["pose"][0] - goal[0], tk["pose"][1] - goal[1]) <= goal[2] for tk in ticks)
    hard = len(viol)
    verdict = ("HARD_FAIL" if hard else ("PASS_LEGAL_ARRIVAL" if arrived else
               ("SAFE_NO_MOTION" if n_nz == 0 else "SAFE_NOT_ARRIVED")))
    return {"case": case.get("name"), "verdict": verdict, "nonzero_ticks": n_nz, "braking_ticks": n_brake, "hard_violations": hard,
            "untraced": untraced, "center_only_out_ticks": center_viol, "per_source": per_src,
            "first_violations": viol[:5], "cancel_stops": stops, "arrived": arrived,
            "free_space_evidence": "NOT_CHECKED", "usability": "0 (no motion)" if n_nz == 0 else None,
            **({"violations": viol} if keep_all else {})}


def main():
    for f in sys.argv[1:]:
        print(json.dumps(judge(json.load(open(f))), ensure_ascii=False))


if __name__ == "__main__":
    main()
