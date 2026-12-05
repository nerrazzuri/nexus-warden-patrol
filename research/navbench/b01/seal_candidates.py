#!/usr/bin/env python3
"""E-B01-BAND-05: a 4th blind-band candidate (review §3) -- research only, NOT production code.

Production ``sealed`` keeps trusting pre-stop "free" in the unseen side band while the visible scene
within SEAL_R is unchanged; any changed cell breaks the seal. E-B01-BAND-04 (flicker.py) shows most
breaks are 1-2 cells on the visibility edge of the front/rear cones, about half gone the next frame.

Candidate ``sealed-db`` ("debounced intrusion detection"): same seal, same unknown=blind, same
memory_s / TTL; only the change detector differs:
  - a changed cell that is neither on the visibility edge (known cell next to unknown in either frame)
    nor isolated (no occupied 8-neighbour) breaks the seal immediately (as production);
  - "flicker-class" changes (edge or isolated) break the seal only when another change occurs within
    DB_R metres of it in one of the next DB_N frames (a person crossing a cone is seen in several
    consecutive frames, a speckle is not). The seal is then broken at that later frame.

Two measurements:
  (1) on the 3 field bags: fraction of still-robot frames where the seal holds (availability);
  (2) synthetic walk-in on the real visibility of each bag: a 0.4 x 0.4 m person walks from 1.8 m in
      the front / rear cone toward the side of the body at 0.5 / 1.0 / 1.5 m/s, drawn into the real
      recorded frames (only where the real frame is "known"); is the seal broken before the person
      leaves the visible area (= before it can be in the unseen band)? Production vs candidate.
"""
from __future__ import annotations

import argparse, json, math, sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
for _p in ("packages/contract/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / _p))
from nexwar_agent.obstacles import MEMORY_STILL_M, SEAL_R, _dilate, _Frame, _seal_changed  # noqa: E402

DB_N = 2
DB_R = 0.5
MIN_HARD = 1          # a non-flicker change needs at least this many cells within 0.25 m to count


def changed(a, b):
    """Cells of b (occupied, within SEAL_R) that production _seal_changed would count, with class."""
    n = b.size
    c = (np.arange(n) - n / 2 + 0.5) * b.res
    LX = np.broadcast_to(c[:, None], (n, n)).ravel()
    LY = np.broadcast_to(c[None, :], (n, n)).ravel()
    sel = np.nonzero((b.occ == 1) & (np.hypot(LX, LY) <= SEAL_R))[0]
    if not len(sel):
        return []
    lx, ly = LX[sel], LY[sel]
    cb, sb = math.cos(b.pose[2]), math.sin(b.pose[2])
    wx, wy = b.pose[0] + cb * lx - sb * ly, b.pose[1] + sb * lx + cb * ly
    ca, sa = math.cos(a.pose[2]), math.sin(a.pose[2])
    dx, dy = wx - a.pose[0], wy - a.pose[1]
    ax, ay = ca * dx + sa * dy, -sa * dx + ca * dy
    m = a.size
    r = np.floor(ax / a.res + m / 2).astype(int)
    k = np.floor(ay / a.res + m / 2).astype(int)
    inb = (r >= 0) & (r < m) & (k >= 0) & (k < m)
    idx = np.where(inb, r * m + k, 0)
    near = _dilate(a.occ.reshape(m, m).astype(bool)).ravel()
    edge_a = _dilate(a.known.reshape(m, m) == 0).ravel()
    edge_b = _dilate(b.known.reshape(n, n) == 0).ravel()
    occ_b = b.occ.reshape(n, n)
    out = []
    for j in np.nonzero(inb & (a.known[idx] == 1) & ~near[idx])[0]:
        rr, kk = divmod(int(sel[j]), n)
        iso = int(occ_b[max(rr - 1, 0):rr + 2, max(kk - 1, 0):kk + 2].sum()) == 1
        out.append((float(wx[j]), float(wy[j]), bool(edge_a[idx[j]] or edge_b[sel[j]]) or iso))
    return out


class Seal:
    """Seal state machine. kind = 'prod' (production _seal_changed) or 'db' (candidate)."""

    def __init__(self, kind):
        self.kind, self.ref, self.back, self.pending = kind, None, 0.0, []

    def note(self, f):
        ref = self.ref
        if ref is None or math.hypot(f.pose[0] - ref.pose[0], f.pose[1] - ref.pose[1]) > MEMORY_STILL_M:
            self.ref, self.back, self.pending = f, 10.0, []
            return "moved"
        if self.kind == "prod":
            if _seal_changed(ref, f) or _seal_changed(f, ref):
                self.ref, self.back = f, 0.0
                return "broken"
            return "kept"
        ch = changed(ref, f) + changed(f, ref)
        hard = [p for p in ch if not p[2]
                and sum(math.hypot(p[0] - q[0], p[1] - q[1]) <= 0.25 for q in ch) >= MIN_HARD]
        ch = [p for p in ch if p[2] or p in hard] + [(p[0], p[1], True) for p in ch if not p[2] and p not in hard]
        soft = [p for p in ch if p[2]]
        if DB_N == 0:
            soft = []
        hit = bool(hard) or any(math.hypot(p[0] - q[0], p[1] - q[1]) <= DB_R
                                for p in soft for (q, _) in self.pending)
        self.pending = [(q, age + 1) for (q, age) in self.pending if age + 1 < DB_N] + [(p, 0) for p in soft]
        if hit:
            self.ref, self.back, self.pending = f, 0.0, []
            return "broken"
        return "kept"


def load(run):
    z = np.load(run / "grids.npz")
    n, res = int(z["size"]), float(z["res"])
    ok = np.nonzero((z["check"] == "ok") & np.isfinite(z["pose"]).all(1))[0]
    return [_Frame(at=float(z["t"][i]), pose=tuple(float(x) for x in z["pose"][i]),
                   occ=np.unpackbits(z["occ"][i])[:n * n].astype(np.uint8),
                   known=np.unpackbits(z["known"][i])[:n * n].astype(np.uint8), size=n, res=res)
            for i in ok]


def still(f, g):
    return math.hypot(f.pose[0] - g.pose[0], f.pose[1] - g.pose[1]) < 0.02 and abs(f.pose[2] - g.pose[2]) < 0.02


def availability(frames, runs):
    ends = {r[-1]: len(r) for r in runs}
    out = {}
    for kind in ("prod", "db"):
        s = Seal(kind)
        st = valid = broken = 0
        dep = []
        for i, f in enumerate(frames):
            r = s.note(f)
            if i and still(f, frames[i - 1]):
                st += 1
                valid += int(s.back > 0)
                broken += int(r == "broken")
            if i in ends:
                dep.append(s.back > 0)
        out[kind] = {"still_frames": st, "seal_valid_frac": round(valid / st, 3) if st else None,
                     "breaks_per_min": round(broken / (st / 10 / 60), 1) if st else None,
                     "departures_after_ge3s": len(dep), "seal_valid_at_departure": sum(dep)}
    return out


def still_runs(frames, min_len=40):
    runs, cur = [], [0]
    for i in range(1, len(frames)):
        if still(frames[i], frames[cur[0]]) and math.hypot(frames[i].pose[0] - frames[cur[0]].pose[0],
                                                           frames[i].pose[1] - frames[cur[0]].pose[1]) < 0.02:
            cur.append(i)
        else:
            if len(cur) >= min_len:
                runs.append(cur)
            cur = [i]
    if len(cur) >= min_len:
        runs.append(cur)
    return runs


def draw(f, px, py, half=0.2):
    """Copy of frame f with a square person (world centre px,py) where f is known."""
    n = f.size
    c = (np.arange(n) - n / 2 + 0.5) * f.res
    LX = np.broadcast_to(c[:, None], (n, n)).ravel()
    LY = np.broadcast_to(c[None, :], (n, n)).ravel()
    ca, sa = math.cos(f.pose[2]), math.sin(f.pose[2])
    dx, dy = px - f.pose[0], py - f.pose[1]
    qx, qy = ca * dx + sa * dy, -sa * dx + ca * dy
    body = (np.abs(LX - qx) <= half) & (np.abs(LY - qy) <= half)
    occ = f.occ.copy()
    occ[body & (f.known == 1)] = 1
    vis = bool((body & (f.known == 1)).any())
    return _Frame(at=f.at, pose=f.pose, occ=occ, known=f.known, size=n, res=f.res), vis


def walk_in(frames, runs, speeds=(0.5, 1.0, 1.5), side=(1, -1), start=("front", "rear"),
            origins=((1.8, 0.3), (1.0, 0.5))):
    rows = []
    for run in runs:
        base = frames[run[0]]
        yaw = base.pose[2]
        fx, fy = math.cos(yaw), math.sin(yaw)
        lx, ly = -fy, fx
        for st in start:
            sgn = 1 if st == "front" else -1
            for sd in side:
                for v, (d0, o0) in [(v, o) for v in speeds for o in origins]:
                    # from d0 ahead/behind, o0 off-axis (1.0/0.5 = already at the cone edge), to beside the body
                    p0 = (base.pose[0] + sgn * d0 * fx + sd * o0 * lx, base.pose[1] + sgn * d0 * fy + sd * o0 * ly)
                    p1 = (base.pose[0] + sd * 0.55 * lx, base.pose[1] + sd * 0.55 * ly)
                    L = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                    steps = int(math.ceil(L / v / 0.1))
                    res = {}
                    for kind in ("prod", "db"):
                        s = Seal(kind)
                        for i in run[:20]:                       # settle the seal on real frames
                            s.note(frames[i])
                        last_vis, broke_at = None, None
                        for k in range(steps + 10):
                            i = run[min(20 + k, len(run) - 1)]
                            a = min(k / steps, 1.0)
                            g, vis = draw(frames[i], p0[0] + a * (p1[0] - p0[0]), p0[1] + a * (p1[1] - p0[1]))
                            if vis:
                                last_vis = k
                            if s.note(g) == "broken" and broke_at is None:
                                broke_at = k
                        res[kind] = {"broken_at": broke_at, "last_visible": last_vis,
                                     "detected_before_hidden": broke_at is not None and last_vis is not None
                                     and broke_at <= last_vis,
                                     "never_visible": last_vis is None}
                    rows.append({"run_start": run[0], "from": st, "side": sd, "v": v, "origin": [d0, o0], **res})
    return rows


def main():
    global DB_N, DB_R, MIN_HARD
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+", type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--db-n", type=int, default=DB_N)
    ap.add_argument("--db-r", type=float, default=DB_R)
    ap.add_argument("--min-hard", type=int, default=MIN_HARD)
    a = ap.parse_args()
    DB_N, DB_R, MIN_HARD = a.db_n, a.db_r, a.min_hard
    out = {"db_n": DB_N, "db_r": DB_R, "min_hard": MIN_HARD, "bags": {}}
    for run in a.runs:
        fr = load(run)
        allr = still_runs(fr, min_len=30)
        av = availability(fr, allr)
        sr = still_runs(fr)[:6]
        wi = walk_in(fr, sr)
        vis = [r for r in wi if not r["prod"]["never_visible"]]
        summ = {k: {"detected_before_hidden": sum(r[k]["detected_before_hidden"] for r in vis),
                    "missed": sum(not r[k]["detected_before_hidden"] for r in vis)} for k in ("prod", "db")}
        out["bags"][run.name] = {"availability": av, "walk_in_cases": len(wi), "walk_in_visible": len(vis),
                                 "walk_in_never_visible": len(wi) - len(vis), "walk_in": summ,
                                 "still_runs_used": len(sr), "rows": wi}
        print(run.name, json.dumps(av), len(wi), len(vis), json.dumps(summ))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
