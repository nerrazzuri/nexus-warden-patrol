"""R-SF1/9/11 research prototypes (stage 4). Research only: installed in memory by run_cl.py, never in production.

1. Band policy ``watch`` (a fourth band policy candidate; ``--policy watch``):
   = ``strict`` kinds (blind-band unknown on turns / reverse without rear cal -> stop) + legacy-style memory (frames
   kept while standing, up to MEMORY_STILL_S) + ONE change to the stale rule: a frame older than memory_s may still
   certify a cell FREE only if no INTRUSION was observed since that frame. Intrusion = in some later frame, a perceived
   occupied cluster within WATCH_R_M of the robot is MOVING (tracked centroid speed >= YIELD_MIN_V) or NEW (not
   associated to any cluster of the previous frame within ASSOC_M). (v1 compared consecutive frames with one-cell
   tolerance and missed continuous slow approaches; replaced before any recorded run.) Unknown (never seen / distrusted) space is never certified free.
   Expected physical limit: an object that reaches the side blind band without ever crossing the lidar's visible area
   (e.g. a lateral approach inside the side wedge) cannot be seen -> watch cannot catch it.

2. Yield (``--yield-ttc S``): geometric dynamic-obstacle yield on top of any band policy. From the agent's own
   perception frames (not truth, not classification): occupied cells not on the static map (dilated one cell) are
   clustered (8-neighbour); clusters are associated to the previous frame by nearest centroid (<= 0.6 m); a cluster
   whose speed >= YIELD_MIN_V is a mover. If, holding the candidate command for the horizon, the robot body (plus
   YIELD_CLEAR_M) and the mover's constant-velocity prediction come within reach before S seconds, the guard returns
   a stop verdict (kind "hit", reason "yield") -> the agent's normal blocked handling applies.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

WATCH_R_M = 1.5
WATCH_MIN_CELLS = 2
YIELD_MIN_V = 0.25
YIELD_CLEAR_M = 0.30
YIELD_DT = 0.1
ASSOC_M = 0.6
#: research counters (reported in run_cl output)
STATS = {"intrusions": 0, "watch_distrusted_lookups": 0}


# --------------------------------------------------------------------------------------------- watch band policy
def _min_dist(P, x, y):
    return float(np.hypot(P[:, 0] - x, P[:, 1] - y).min())


def install_watch(obs):
    """patch ObstacleView so instances with band_policy == 'watch' behave as described (others unchanged)."""
    View = obs.ObstacleView
    if getattr(View, "_watch_installed", False):
        return
    View._watch_installed = True
    o_on_grid, o_lookup = View.on_grid, View.lookup
    o_post = View.__post_init__ if hasattr(View, "__post_init__") else None

    def on_grid(self, g):
        if self.band_policy != "watch":
            return o_on_grid(self, g)
        # run the production code as 'strict' (kinds, retention); restore the label for the guard afterwards
        n0 = len(self.frames)
        prev = self.frames[0] if self.frames else None
        self.band_policy = "strict"
        try:
            o_on_grid(self, g)
        finally:
            self.band_policy = "watch"
        if not hasattr(self, "_intrusions"):
            self._intrusions = deque(maxlen=2000)
        if self.frames and (prev is None or self.frames[0] is not prev):
            cur = self.frames[0]
            if not hasattr(self, "_watch_tr"):
                self._watch_tr = _Tracker()
            tr = self._watch_tr
            tr.update(self, None)
            x, y = cur.pose[0], cur.pose[1]
            near = [("moving", c) for c in tr.movers if _min_dist(c[4], x, y) <= WATCH_R_M] + \
                   [("new", c) for c in tr.new_clusters if _min_dist(c[2], x, y) <= WATCH_R_M]
            if prev is not None and near:
                self._intrusions.append(cur.at)
                STATS["intrusions"] += 1
                why, c = near[0]
                STATS.setdefault("log", [])
                if len(STATS["log"]) < 200:
                    STATS["log"].append({"at": round(cur.at, 2), "why": why, "pose": [round(v, 2) for v in cur.pose],
                                         "where": [round(c[0], 2), round(c[1], 2)]})
        return None

    def lookup(self, pts, pose_now, *, max_age=None, free_s=None):
        if self.band_policy != "watch":
            return o_lookup(self, pts, pose_now, max_age=max_age, free_s=free_s)
        # production lookup with policy 'legacy' (old frames certify free) but drop, as certifiers of FREE, frames that
        # are older than memory_s AND older than the last intrusion. Implemented by temporarily filtering frames.
        last = self._intrusions[-1] if getattr(self, "_intrusions", None) else -math.inf
        now = self.monotonic()
        saved = self.frames
        self.band_policy = "legacy"
        try:
            # frames that may NOT certify free: age > memory_s and at < last intrusion -> occupied-only
            trusted = type(saved)(f for f in saved if not (now - f.at > self.memory_s and f.at < last))
            distrusted = [f for f in saved if (now - f.at > self.memory_s and f.at < last)]
            self.frames = trusted
            hit, unknown = o_lookup(self, pts, pose_now, max_age=max_age, free_s=free_s)
            if distrusted:
                STATS["watch_distrusted_lookups"] += 1
            if distrusted and unknown:
                # distrusted frames still say "something is there"
                self.frames = type(saved)(distrusted)
                h2, _ = o_lookup(self, [pts[i] for i in unknown], pose_now, max_age=max_age, free_s=free_s)
                if h2:
                    extra = {unknown[i] for i in h2}
                    hit = sorted(set(hit) | extra)
                    unknown = [i for i in unknown if i not in extra]
        finally:
            self.frames = saved
            self.band_policy = "watch"
        return hit, unknown

    View.on_grid, View.lookup = on_grid, lookup
    # guard kinds: 'watch' -> strict path (only 'legacy' is special-cased in _unknown_kind); BAND_POLICIES check
    if "watch" not in obs.BAND_POLICIES:
        obs.BAND_POLICIES = tuple(obs.BAND_POLICIES) + ("watch",)


# --------------------------------------------------------------------------------------------- yield
class _Tracker:
    def __init__(self):
        self.prev = None          # (t, [(cx, cy, n)]) world frame
        self.movers = []          # [(cx, cy, vx, vy, pts_world)]
        self.new_clusters = []    # [(cx, cy, pts_world)] not associated to any previous cluster
        self.last_frame = None

    def update(self, view, static_world_occ):
        if not view.frames:
            return
        f = view.frames[0]
        if f is self.last_frame:
            return
        self.last_frame = f
        n = f.size
        occ = (f.occ == 1).reshape(n, n)
        c = (np.arange(n) - n / 2 + 0.5) * f.res
        cb, sb = math.cos(f.pose[2]), math.sin(f.pose[2])
        LX, LY = np.meshgrid(c, c, indexing="ij")
        WX, WY = f.pose[0] + cb * LX - sb * LY, f.pose[1] + sb * LX + cb * LY
        if static_world_occ is not None:
            occ = occ & ~static_world_occ(WX, WY)
        clusters = _label(occ)
        cl = []
        for idx in clusters:
            xs, ys = WX[idx], WY[idx]
            cl.append((float(xs.mean()), float(ys.mean()), np.stack([xs, ys], 1)))
        movers = []
        self.new_clusters = []
        if self.prev is not None:
            t0, pcl = self.prev
            dt = f.at - t0
            if dt > 1e-3:
                for cx, cy, P in cl:
                    best = min(pcl, key=lambda q: math.hypot(q[0] - cx, q[1] - cy), default=None)
                    if best is None or math.hypot(best[0] - cx, best[1] - cy) > ASSOC_M:
                        if len(P) >= WATCH_MIN_CELLS:
                            self.new_clusters.append((cx, cy, P))
                        continue
                    d = math.hypot(best[0] - cx, best[1] - cy)
                    if d > ASSOC_M:
                        continue
                    vx, vy = (cx - best[0]) / dt, (cy - best[1]) / dt
                    if math.hypot(vx, vy) >= YIELD_MIN_V:
                        movers.append((cx, cy, vx, vy, P))
        self.prev = (f.at, [(cx, cy) for cx, cy, _ in cl])
        self.movers = movers


def _label(m):
    """8-neighbour connected components of a small boolean grid -> list of index tuples."""
    seen = np.zeros_like(m, bool)
    out = []
    H, W = m.shape
    for i, j in zip(*np.nonzero(m)):
        if seen[i, j]:
            continue
        stack, comp = [(i, j)], []
        seen[i, j] = True
        while stack:
            a, b = stack.pop()
            comp.append((a, b))
            for da in (-1, 0, 1):
                for db in (-1, 0, 1):
                    x, y = a + da, b + db
                    if 0 <= x < H and 0 <= y < W and m[x, y] and not seen[x, y]:
                        seen[x, y] = True
                        stack.append((x, y))
        out.append(tuple(np.array(comp).T))
    return out


def _ttc(pose, vx, wz, movers, horizon, hl, hw):
    """first time (s) the body (+clearance) and any mover's predicted points come within YIELD_CLEAR_M, else None."""
    x, y, yaw = pose
    for k in range(int(horizon / YIELD_DT) + 1):
        tau = k * YIELD_DT
        if abs(wz) < 1e-6:
            px, py, pyaw = x + vx * tau * math.cos(yaw), y + vx * tau * math.sin(yaw), yaw
        else:
            r = vx / wz
            pyaw = yaw + wz * tau
            px, py = x + r * (math.sin(pyaw) - math.sin(yaw)), y - r * (math.cos(pyaw) - math.cos(yaw))
        c, s = math.cos(pyaw), math.sin(pyaw)
        for cx, cy, mvx, mvy, P in movers:
            Q = P + np.array([mvx * tau, mvy * tau])
            dx, dy = Q[:, 0] - px, Q[:, 1] - py
            lx, ly = c * dx + s * dy, -s * dx + c * dy
            ex = np.maximum(np.abs(lx) - hl, 0)
            ey = np.maximum(np.abs(ly) - hw, 0)
            if (np.hypot(ex, ey) <= YIELD_CLEAR_M).any():
                return round(tau, 1)
    return None


def install_yield(obs, ttc_s, static_world_occ_factory, log=None):
    """wrap ObstacleGuard.check: before the production check, stop if a tracked mover's TTC < ttc_s.
    ``static_world_occ_factory()`` -> callable(WX, WY) -> bool array (static map cells, dilated), or None."""
    Guard = obs.ObstacleGuard
    o_check = Guard.check
    trackers = {}

    def check(self, vx, wz, v_meas, view, pose_now, **kw):
        tr = trackers.get(id(view))
        if tr is None or tr[0] is not view:
            tr = trackers[id(view)] = (view, _Tracker())
        tr[1].update(view, static_world_occ_factory())
        if (abs(vx) > 1e-6 or abs(wz) > 1e-6) and tr[1].movers:
            hl, hw = self.body_len / 2, self.body_wid / 2
            t = _ttc(pose_now, vx, wz, tr[1].movers, ttc_s, hl, hw)
            if t is not None:
                if log is not None:
                    log.append(t)
                # hits = the mover's nearest perceived point, in the body frame now (real point, no phantom)
                x, y, yaw = pose_now
                c, s = math.cos(yaw), math.sin(yaw)
                best = None
                for _cx, _cy, _vx, _vy, P in tr[1].movers:
                    dx, dy = P[:, 0] - x, P[:, 1] - y
                    lx, ly = c * dx + s * dy, -s * dx + c * dy
                    i = int(np.argmin(np.hypot(lx, ly)))
                    if best is None or math.hypot(lx[i], ly[i]) < math.hypot(*best):
                        best = (float(lx[i]), float(ly[i]))
                return obs.Verdict(False, f"yield: mover TTC {t:.1f} s", kind="hit", hits=(best,))
        return o_check(self, vx, wz, v_meas, view, pose_now, **kw)
    Guard.check = check
