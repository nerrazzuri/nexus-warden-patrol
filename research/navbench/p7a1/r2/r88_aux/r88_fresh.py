import gzip, json, sys
from pathlib import Path
def q(a,p):
    s=sorted(a); return round(s[min(len(s)-1,int(p*len(s)))],1) if s else None
for a in sys.argv[1:]:
    d=Path(a); ticks=next(iter(json.load(gzip.open(d/"cl.ticks.json.gz")).values()))
    prof=json.load(open(d/"profile_raw.json")); cmds=prof["cmds"]
    st=[t for t in ticks if t.get("sent") is not None]
    fresh=[]; tail=[]
    for k in range(len(st)-1):
        iv=(cmds[k+1][0]-cmds[k][0])*1e3; t=st[k]
        if t["st"]!="ACTIVE" or t.get("raw") is None: continue
        if t["raw_state"]=="" and abs(t["raw"][0]-t["sent"][0])<1e-3 and abs(t["raw"][1]-t["sent"][1])<1e-3: fresh.append(iv)
        else: tail.append(iv)
    psi=[s["psi_mem"].split()[1] for s in prof["samples"]]
    spw=[(s["k"], round(s["sim_s"]-prof["samples"][0]["sim_s"],1), round(s["wall"]-prof["samples"][0]["wall"],1)) for s in prof["samples"]]
    print(d.name,"fresh_ctl n",len(fresh),"p50",q(fresh,.5),"p95",q(fresh,.95),"max",round(max(fresh)),"ge295",sum(x>=295 for x in fresh),
          "| ctl_tagged_not_fresh n",len(tail),"p50",q(tail,.5),"ge295",sum(x>=295 for x in tail))
    print("   psi_mem avg10 samples:",psi)
    print("   (k, sim_s, wall_s) samples:",spw)
