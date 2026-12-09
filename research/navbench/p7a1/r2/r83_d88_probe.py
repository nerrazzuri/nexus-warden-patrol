#!/usr/bin/env python3
"""R83 round 2 (Phase 7A.1): light independent counterexamples against DEV D88 HiddenReach (dev 49d3499f), calling
its public interface (observe / body / pose_event / check) on hand-built grids with known answers.  SYN only.
Each case states the requirement (R76 + R83 + owner round-2 focus: latency compensation, evidence validity, B0,
hidden reachable set, missed detection / coverage limits) and the expected verdict BEFORE running.
Usage: PYTHONPATH=<dev>/packages/robot-agent/src python -B r83_d88_probe.py OUT.jsonl"""
from __future__ import annotations

import json, math, sys, time

import numpy as np
from nexwar_agent import hidden_reach as H

RES = 0.05
G = H.Grid(0.0, 0.0, RES, (80, 120))          # 6 m (x) x 4 m (y)
VH = 0.75


def P(**kw):
    base = dict(v_h=VH, lat_sense_s=0.1, lat_cmd_s=0.1, ttl_s=30.0, gap_s=0.3, pose_jump_m=0.2, pose_err_m=0.05,
                free_confirm=1)
    base.update(kw)
    return H.HParams(**base)


def disc(cx, cy, r):
    X, Y = G.centers()
    return (X - cx) ** 2 + (Y - cy) ** 2 <= r * r


def rect(x0, y0, x1, y1):
    X, Y = G.centers()
    return (X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)


B0 = rect(0.6, 1.76, 1.53, 2.24)               # body 0.93 x 0.48 at (1.065, 2.0); cell centres x <= 1.525
SWEEP_NEW = rect(1.53, 1.70, 1.80, 2.30)       # cells ahead of the body (centres 1.575..1.775), tau = 0.2 s
FRONT = 1.775                                  # centre of the sweep's front column
ALL = np.ones(G.shape, bool)
NONE = np.zeros(G.shape, bool)


def cell_at(x, y=2.025):
    """exactly one grid cell whose centre is (x, y) (x, y must be cell centres: k*0.05 + 0.025)."""
    m = np.zeros(G.shape, bool); i, j = G.ij(x, y); m[i, j] = True
    X, Y = G.centers(); assert abs(X[i, j] - x) < 1e-9 and abs(Y[i, j] - y) < 1e-9, (X[i, j], Y[i, j])
    return m


def obs(i, free, occ, t_stamp, t_rx, band=(0.0, 1.0), sensor="lidar", epoch="e1", session=1, mp="m"):
    return H.Obs(f"o{i}", sensor, epoch, band, t_stamp, t_rx, free & ~occ, occ, mp, session)


def fresh(bands=((0.0, 1.0),), **kw):
    h = H.HiddenReach(G, P(**kw), list(bands))
    h.body(B0)
    return h


def chk(h, now, need=(0.0, 0.8), sweep=None):
    return h.check(B0, [(SWEEP_NEW if sweep is None else sweep, 0.2)], now, need)


CASES = []


def case(name, requirement, expect):
    def deco(f):
        CASES.append((name, requirement, expect, f)); return f
    return deco


# ---------------- sanity / premise
@case("C0 open field, everything seen free, intruder far (4.5,2): pass", "usable when proven", "ok")
def _():
    h = fresh(); occ = disc(4.5, 2.0, 0.2)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0)); h.body(B0); return chk(h, 10.0).code


@case("C1 intruder 0.30 m ahead of sweep front (need 0.325+0.075): refuse", "hidden reachable refuse",
      "hidden_reachable|occupied")
def _():
    h = fresh(); occ = cell_at(2.075)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0)); h.body(B0); return chk(h, 10.0).code


@case("C1b intruder 0.60 m ahead (> 0.40 needed): pass", "not over-conservative", "ok")
def _():
    h = fresh(); occ = cell_at(2.375)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0)); h.body(B0); return chk(h, 10.0).code


# ---------------- latency compensation
def lat_case(d_gap, lat_sense, t_stamp_trusted):
    """single occupied cell at distance d_gap ahead of the sweep front (x=1.80); stamp untrusted -> equals t_rx."""
    h = fresh(lat_sense_s=lat_sense)
    occ = cell_at(FRONT + d_gap)
    ts = 10.0 - lat_sense if t_stamp_trusted else 10.0
    h.observe(obs(0, ALL & ~B0, occ, ts, 10.0)); h.body(B0)
    return chk(h, 10.0).code


# margin needed at tau=0.2: v_h*(tau+lat_cmd) + pose_err + cell = 0.75*0.3+0.05+0.05 = 0.325, plus v_h*lat_sense
@case("C2 latency 0.3 s bound, untrusted stamp, gap 0.45 m (< 0.325+0.225): refuse", "latency folded into margin",
      "hidden_reachable|unobserved|occupied")
def _():
    return lat_case(0.45, 0.3, False)


@case("C3 same with lat bound 0 (uncompensated): passes -> shows compensation is what refuses", "contrast",
      "ok")
def _():
    return lat_case(0.45, 0.0, False)


@case("C4 latency 0.3 s, gap 0.70 m (> 0.55 + 2 cells): pass", "not over-conservative", "ok")
def _():
    return lat_case(0.70, 0.3, False)


# ---------------- evidence validity
@case("C5 same obs_id re-sent later: ignored, R keeps growing -> refuse after 3 s", "reuse does not renew",
      "hidden_reachable|unobserved")
def _():
    h = fresh(); occ = disc(4.5, 2.0, 0.2)
    o = obs(0, ALL & ~B0, occ, 10.0, 10.0)
    h.observe(o); h.observe(o)
    return chk(h, 13.0).code


@case("C6 old frame re-sent with NEW id and honest old stamp: not used to shrink R", "stale content not renewed",
      "hidden_reachable|unobserved")
def _():
    h = fresh(); occ = disc(4.5, 2.0, 0.2)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0))
    h.observe(obs(1, ALL & ~B0, NONE, 11.0, 11.0 + 0.05))     # sensor still alive
    h.observe(obs(2, ALL & ~B0, occ, 10.0, 11.1))              # replay of o0 content, stamp 10.0
    return chk(h, 13.0).code


@case("C7 old frame re-sent with NEW id and FRESH (wrong) stamp: content freshness not checkable", "GAP if passes",
      "hidden_reachable|unobserved")
def _():
    h = fresh(); occ = disc(4.5, 2.0, 0.2)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0))
    # a stuck driver keeps re-publishing the 10.0 s scan with new ids/stamps while an intruder is now at 2.2 m
    for k, t in enumerate([10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 10.8]):
        h.observe(obs(10 + k, ALL & ~B0, occ, t, t))
    return chk(h, 10.8).code


@case("C8 TTL: evidence older than ttl_s with no new frame -> refuse", "ttl gate", "hidden_reachable|unobserved")
def _():
    h = fresh(ttl_s=1.0); occ = disc(4.5, 2.0, 0.2)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0))
    return chk(h, 11.5).code


@case("C9 receiver clock rollback -> cold, then check before new frame", "invalidate", "invalidated|hidden_reachable|unobserved")
def _():
    h = fresh(); occ = disc(4.5, 2.0, 0.2)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0))
    h.observe(obs(1, NONE, NONE, 9.0, 9.0))
    return chk(h, 9.0).code


@case("C10 sensor epoch change -> cold (state wiped)", "invalidate", "cold_event")
def _():
    h = fresh(); occ = disc(4.5, 2.0, 0.2)
    h.observe(obs(0, ALL & ~B0, occ, 10.0, 10.0))
    h.observe(obs(1, ALL & ~B0, occ, 10.1, 10.1, epoch="e2"))
    return "cold_event" if any(e.get("why", "").startswith("sensor_epoch") for e in h.events) else "no_cold"


@case("C11 pose jump below budget (0.1 m) does not invalidate; unreported jump is invisible", "external reporter",
      "no_cold")
def _():
    h = fresh(); h.pose_event(0.1)
    return "cold_event" if sum(e["kind"] == "cold" for e in h.events) > 1 else "no_cold"


# ---------------- B0
@case("C12 sweep fully inside B0 (zero / in-body motion): allowed", "zero motion always passes", "ok")
def _():
    h = fresh(); h.observe(obs(0, NONE, NONE, 10.0, 10.0))
    return h.check(B0, [(B0.copy(), 0.1)], 10.0, (0.0, 0.8)).code


@case("C13 creep: sweep = B0 + one new column, nothing ever observed free: refuse", "no B0 dead band",
      "hidden_reachable|unobserved")
def _():
    h = fresh(); h.observe(obs(0, NONE, NONE, 10.0, 10.0))
    new = rect(1.55, 1.76, 1.60, 2.24)
    assert new.any() and not (new & B0).any()
    return h.check(B0, [(B0 | new, 0.05)], 10.0, (0.0, 0.8)).code


# ---------------- coverage limits
@case("C14 two 3D bands with an uncovered gap (0-0.3, 0.6-1.0), need 0-0.8: must be UNKNOWN", "band union contiguous",
      "out_of_plane")
def _():
    h = fresh(bands=((0.0, 0.3), (0.6, 1.0)))
    for b in ((0.0, 0.3), (0.6, 1.0)):
        h.observe(H.Obs(f"b{b}", "lidar", "e1", b, 10.0, 10.0, ALL & ~B0, NONE, "m", 1))
    return chk(h, 10.0).code


@case("C15 2D plane only: UNKNOWN", "out of plane", "out_of_plane")
def _():
    h = fresh(bands=((0.3, 0.3),)); h.observe(H.Obs("x", "lidar", "e1", (0.3, 0.3), 10.0, 10.0, ALL & ~B0, NONE, "m", 1))
    return chk(h, 10.0).code


@case("C16 static wall cell inside the sweep: H does not refuse (static collision is another layer)",
      "INFO: must be AND-ed with corridor/static check", "ok")
def _():
    st = rect(1.6, 1.7, 1.8, 2.3)
    h = H.HiddenReach(G, P(), [(0.0, 1.0)], static=st); h.body(B0)
    h.observe(obs(0, ALL & ~B0 & ~st, NONE, 10.0, 10.0))
    return chk(h, 10.0).code


@case("C17 missed detection: intruder 0.5 m ahead reported free once (k=1): passes (premise)", "k=1 trusts one frame",
      "ok")
def _():
    h = fresh(free_confirm=1)
    h.observe(obs(0, ALL & ~B0, NONE, 10.0, 10.0))       # the intruder at (2.3,2.0) was missed
    return chk(h, 10.0).code


@case("C18 same with k=3 and the miss repeated 3x: passes (correlated miss defeats k)", "k limits only independent misses",
      "ok")
def _():
    h = fresh(free_confirm=3)
    for i, t in enumerate((10.0, 10.1, 10.2)):
        h.observe(obs(i, ALL & ~B0, NONE, t, t)); h.body(B0)
    return chk(h, 10.2).code


def edt_cost():
    out = []
    for n in (100, 200, 300):
        m = np.zeros((n, n), bool); m[n // 2, n // 2] = True
        t0 = time.perf_counter(); H.edt(m); dt = time.perf_counter() - t0
        out.append({"n": n, "s": round(dt, 3), "inner_array_MB": round(n ** 3 * 8 / 2 ** 20, 1)})
    return out


def main(outp):
    rows = []
    for name, req, expect, f in CASES:
        try:
            got = f(); err = ""
        except Exception as e:      # noqa: BLE001
            got, err = "ERROR", f"{type(e).__name__}: {e}"
        meets = got in expect.split("|")
        rows.append({"case": name, "requirement": req, "expect": expect, "got": got, "meets": meets, "error": err})
        print(f"{'MEETS' if meets else 'GAP  '} {name:100} got {got} {err}")
    rows.append({"edt_cost": edt_cost()})
    print(rows[-1])
    print(f"meets {sum(r.get('meets', False) for r in rows)}/{len(CASES)}")
    open(outp, "w").write("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
