#!/usr/bin/env python3
"""3D P0 round-4 r4-check, odometry continuity contract (prereg s7, item 2). Function level, real BridgeLocalizer.
Cases: (a) source stamps advance, values change (healthy control); (b) source stamps STOP (frozen driver);
(c) source stamps advance but values identical while the base really moves (stuck values, re-stamped);
(d) D1 Max today: no source stamp; (e) a candidate failing verify inside the anchor window, health UNKNOWN.
Usage: v4_checks_agent.py OUT_JSONL
"""
import asyncio, json, sys, time
from types import SimpleNamespace as _NS
from nexwar_agent import runtime as RT
from nexwar_agent.bridge_localizer import BridgeLocalizer
from nexwar_agent.loc3d_lifecycle import TrustedPose, predict

ROWS = []
clk = {"t": 100.0}
mono = lambda: clk["t"]


def feed(bl, n, *, stamp0=None, dstamp=0.02, dx=0.0, x0=0.0, frame="odom"):
    for i in range(n):
        clk["t"] += 0.02
        st = None if stamp0 is None else int((stamp0 + i * dstamp) * 1e9)
        bl.update((x0 + dx * i, 0.0, 0.0), True, stamp_ns=st, frame_id=frame if stamp0 is not None else None)


def case(name, bl, t_anchor, truth_x):
    h = bl.odom_health()
    p, why = predict(t_anchor, odom=tuple(bl._odom), segment=bl._odom_seg, path=bl._path, turned=bl._turned,
                     now=mono(), map_key=("m", "1", "D1"), odom_health=h, odom_id=bl._odom_id)
    ROWS.append({"case": name, "health": h["status"], "why": h.get("why"), "prediction": None if p is None else round(p.pose[0], 3),
                 "truth_x": truth_x, "why_not": why})


def anchor(bl, x):
    return TrustedPose(pose=(x, 0.0, 0.0), odom=tuple(bl._odom), segment=bl._odom_seg, path=bl._path, turned=bl._turned,
                       at=mono(), map_key=("m", "1", "D1"), session=1, how="verify", odom_id=bl._odom_id)


# (a) healthy
bl = BridgeLocalizer(monotonic=mono); feed(bl, 5, stamp0=1.0, dx=0.0)
ta = anchor(bl, 10.0); feed(bl, 50, stamp0=1.1, dx=0.02, x0=0.0)
case("a_source_stamps_moving", bl, ta, 10.0 + 0.02 * 49)
# (b) stamps stop for 2 s (frozen driver), values identical
bl = BridgeLocalizer(monotonic=mono); feed(bl, 5, stamp0=1.0)
tb = anchor(bl, 10.0)
for i in range(100):
    clk["t"] += 0.02; bl.update((0.0, 0.0, 0.0), True, stamp_ns=int(1.08e9), frame_id="odom")
case("b_source_stamps_frozen_2s", bl, tb, "unknown (base may have moved)")
# (c) stamps advance, values stuck at 0 while the base truly drives 1.0 m
bl = BridgeLocalizer(monotonic=mono); feed(bl, 5, stamp0=1.0)
tc = anchor(bl, 10.0); feed(bl, 50, stamp0=1.1, dx=0.0)
case("c_stamps_advance_values_stuck_base_moved_1m", bl, tc, 11.0)
# (d) D1 Max today
bl = BridgeLocalizer(monotonic=mono); feed(bl, 5); td = anchor(bl, 10.0); feed(bl, 50, dx=0.02)
case("d_d1max_read_time", bl, td, 10.0 + 0.02 * 49)


# (e) verify fails for a candidate inside the anchor window; does the anchor get dropped with UNKNOWN health?
async def e(health):
    async def _v(pose):
        return _NS(ok=False, why="对不上(RES)", detail={}, ambiguous=False)
    t = TrustedPose(pose=(10.0, 5.0, 0.0), odom=(0.0, 0.0, 0.0), segment=3, path=100.0, turned=2.0, at=time.monotonic(),
                    map_key=("hall", "1", "D1"), session=1, how="verify")
    rt = _NS(shadow3d=object(), _sh_trusted=t, _sh_anchor={}, _sh_attempts={}, verifier=_NS(verify=_v),
             loc_stats=_NS(check=lambda *a, **k: None), _mono=time.monotonic, _verify_next=0.0)
    for n in ("_sh_drop", "_sh_drop_if_in_window", "_sh_predict", "_sh_attempt_of"):
        setattr(rt, n, getattr(RT.AgentRuntime, n).__get__(rt))
    rt._sh_map_identity = lambda a: ("hall", "1", "tree_sha256/v1", "D1")
    rt._shadow_offer = lambda *a, **k: None
    a = _NS(verify_fix=None, verify_failed=lambda g, w: None, map_ref=("hall", "1"), _odom=(0.0, 0.0, 0.0),
            _odom_seg=3, _path=100.0, _turned=2.0, _odom_id=None, odom_health=lambda: health)
    await RT.AgentRuntime._verify(rt, a, (2, (10.5, 5.0, 0.0)))
    return rt._sh_trusted is not None


for hs in ("VALID", "UNKNOWN"):
    ROWS.append({"case": f"e_failed_verify_in_anchor_window[health={hs}]", "anchor_kept": asyncio.run(e({"status": hs}))})

with open(sys.argv[1], "w") as fh:
    for r in ROWS:
        fh.write(json.dumps(r, ensure_ascii=False) + "\n"); print(json.dumps(r, ensure_ascii=False))
