#!/usr/bin/env python3
"""R65: classify every MOVING contact (Km) in R56 / R65 tick logs by what the agent did in the 2 s (20 ticks) before the
first contact tick: NO_REACTION (sent == raw every tick, no cap, no intercept: the agent never acted on the mover),
CAPPED (sent speed < raw on some tick but contact anyway), STOPPED_LATE (an intercept / zero command before contact).
Contact tick = first tick with 'contact' truthy, or min mover_clear <= 0.0. Usage: r65_signature.py"""
import glob, gzip, json
from collections import Counter
C = Counter(); ex = []
for f in sorted(glob.glob("p5/r56*/*/cl.ticks.json.gz") + glob.glob("p6/r65*/**/cl.ticks.json.gz", recursive=True)):
    T = json.load(gzip.open(f))
    var = f.split("/")[1] + "/" + "/".join(f.split("/")[2:-1])
    for key, t in T.items():
        ci = next((i for i, x in enumerate(t) if x.get("contact") or (x.get("mover_clear") is not None and x["mover_clear"] <= 0.0)), None)
        if ci is None:
            continue
        w = t[max(0, ci - 20):ci]
        capped = any(x.get("sent") and x.get("raw") and x["sent"][0] < x["raw"][0] - 0.02 for x in w)
        stopped = any(x.get("icpt") or (x.get("sent") and abs(x["sent"][0]) < 0.02 and x.get("raw") and abs(x["raw"][0]) > 0.05) for x in w)
        moving = any(abs((x.get("ex") or [0, 0])[0]) > 0.05 for x in t[max(0, ci - 2):ci + 1])
        sig = "STOPPED_LATE" if stopped else "CAPPED" if capped else "NO_REACTION"
        kind = "mover" if any(x.get("mover_clear") is not None for x in w) else "static?"
        C[(var.split("/rep")[0], sig, "moving" if moving else "standing")] += 1
        if sig == "NO_REACTION":
            ex.append((var, key))
for k in sorted(C):
    print(k, C[k])
print("NO_REACTION runs:", ex)
