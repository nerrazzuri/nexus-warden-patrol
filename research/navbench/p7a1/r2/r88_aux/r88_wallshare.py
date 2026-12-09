import gzip, json, sys
from pathlib import Path
for a in sys.argv[1:]:
    d=Path(a); ticks=next(iter(json.load(gzip.open(d/"cl.ticks.json.gz")).values()))
    cmds=json.load(open(d/"profile_raw.json"))["cmds"]; st=[t for t in ticks if t.get("sent") is not None]
    S={"fresh_ctl":0.0,"takeover_rawnone":0.0,"takeover_stale_ctl":0.0,"other":0.0}
    for k in range(len(st)-1):
        iv=cmds[k+1][0]-cmds[k][0]; t=st[k]
        if t["st"]!="ACTIVE": S["other"]+=iv
        elif t.get("raw") is None: S["takeover_rawnone"]+=iv
        elif t["raw_state"]=="" and abs(t["raw"][0]-t["sent"][0])<1e-3 and abs(t["raw"][1]-t["sent"][1])<1e-3: S["fresh_ctl"]+=iv
        else: S["takeover_stale_ctl"]+=iv
    tot=sum(S.values()); sim=len(st)*0.1
    print(d.name, {k:round(v,1) for k,v in S.items()}, "total",round(tot,1),"s; takeover share",round((S["takeover_rawnone"]+S["takeover_stale_ctl"])/tot,3), "sim_s(sent ticks*0.1)",round(sim,1),"sim/wall",round(sim/tot,2), "sim/wall excl takeover",round(sim/S["fresh_ctl"],2) if S["fresh_ctl"] else None)
