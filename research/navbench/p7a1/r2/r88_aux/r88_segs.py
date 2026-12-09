import gzip, json, sys, collections
from pathlib import Path
for a in sys.argv[1:]:
    d = Path(a)
    ticks = next(iter(json.load(gzip.open(d / "cl.ticks.json.gz")).values()))
    def seg(i0, i1):
        s = ticks[i0:i1 + 1]
        return {"n": len(s), "sent": collections.Counter(tuple(t["sent"][:2]) if t["sent"] else None for t in s).most_common(6),
                "raw_state": collections.Counter(t["raw_state"] for t in s).most_common(4),
                "verd": collections.Counter(t["verd"] for t in s).most_common(4),
                "pose0": s[0]["p"], "pose1": s[-1]["p"]}
    # find phases: raw None, then ctl moving, then tail with raw != sent
    print(d.name)
    print("  seg A 3-152:", seg(3, 152))
    if d.name.startswith("g1"):
        print("  seg B 263-289:", seg(263, 289))
        print("  tail 344-371:", seg(344, 371))
    else:
        print("  tail 431-460:", seg(431, 460))
    print("  raw_state all:", collections.Counter(t["raw_state"] for t in ticks))
