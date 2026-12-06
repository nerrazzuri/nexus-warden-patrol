#!/usr/bin/env python3
"""R65: tick-level comparison of sfd_cross seed 2004 runs (R56 dev contact vs stage-6 repeats).
Per run: first ACTIVE tick, first moving tick, min mover clearance (time, robot pose, executed speed there), first tick
with a danger verdict / intercept, speeds (raw / sent / executed) in the 3 s (30 ticks @10 Hz) before min clearance.
Usage: r65_ticks.py NAME=TICKS_GZ:KEY [...]"""
import gzip, json, sys
for a in sys.argv[1:]:
    name, rest = a.split("=", 1)
    f, key = rest.rsplit(":", 1)
    t = json.load(gzip.open(f))[key]
    act = next((i for i, x in enumerate(t) if x.get("st") == "ACTIVE"), None)
    mov = next((i for i, x in enumerate(t) if abs((x.get("ex") or [0, 0])[0]) > 0.05), None)
    cl = [(x.get("mover_clear"), i) for i, x in enumerate(t) if x.get("mover_clear") is not None]
    mc, im = min(cl) if cl else (None, None)
    dang = next((i for i, x in enumerate(t) if x.get("sent_danger") or x.get("raw_danger") or x.get("icpt")), None)
    print(f"== {name}: ticks {len(t)} active@{act} moving@{mov} min_clear {mc} @tick {im} first_danger/icpt@{dang}")
    if im is not None:
        for i in range(max(0, im - 30), min(len(t), im + 3), 3):
            x = t[i]
            print(f"  t{i:3d} p={x['p']} ex={x.get('ex')} raw={x.get('raw')} sent={x.get('sent')} st={x.get('st')} "
                  f"verd={x.get('verd')!r} rawst={x.get('raw_state')!r} icpt={x.get('icpt')} clr={x.get('mover_clear')}")
