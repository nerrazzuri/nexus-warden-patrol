import gzip, json, sys, collections
from pathlib import Path
d = Path(sys.argv[1])
ticks = next(iter(json.load(gzip.open(d / "cl.ticks.json.gz")).values()))
cmds = json.load(open(d / "profile_raw.json"))["cmds"]
st = [t for t in ticks if t.get("sent") is not None]
idx = [i for i, t in enumerate(ticks) if t.get("sent") is not None]
late = []
for k in range(len(st) - 1):
    iv = (cmds[k + 1][0] - cmds[k][0]) * 1e3
    t = st[k]
    if t["st"] == "ACTIVE" and t.get("raw") is not None and iv >= 295:
        late.append((idx[k], round(iv), t["raw"], t["sent"], t["verd"], t["raw_state"], t.get("icpt"), t.get("icpt_tier")))
# also count 'ignored' heuristic: raw present but sent != raw
ign = [i for i, t in enumerate(ticks) if t.get("raw") is not None and t.get("sent") is not None and (abs(t["raw"][0]-t["sent"][0])>1e-3 or abs(t["raw"][1]-t["sent"][1])>1e-3)]
print(d.name, "ctl-tagged late:", len(late), "tick idx range", [l[0] for l in late][:40])
for l in late[:6] + late[-3:]:
    print("  ", l)
print("  raw!=sent ticks:", len(ign), ign[:40])
print("  verd counts among late:", collections.Counter(l[4] for l in late), "raw_state:", collections.Counter(l[5] for l in late))
# consecutive identical raw (stale cmd repeated) among ctl ticks
rep = sum(1 for i in range(1, len(ticks)) if ticks[i].get("raw") and ticks[i-1].get("raw") and ticks[i]["raw"] == ticks[i-1]["raw"])
print("  ticks whose raw equals previous tick's raw:", rep)
