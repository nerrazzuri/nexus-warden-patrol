import json,math
H={s:(p,q) for s,p,q in json.load(open("/tmp/claude-1000/s/465347536984/scratchpad/hist.json"))}
hs=sorted(H)
def pct(xs,q):
    s=sorted(xs); return round(s[min(len(s)-1,int(q*len(s)))],3) if s else None
for name,path in [("r1","/media/liang/E/navbench-wt/d73-runs/smoke/run1-bad-init/rec.jsonl"),("r2","/media/liang/E/navbench-wt/d73-runs/smoke/run2-rate1/rec.jsonl"),("r3","/media/liang/E/navbench-wt/d73-runs/smoke/rec.jsonl")]:
    R=[json.loads(l) for l in open(path)]
    od=[r for r in R if r["k"]=="odom"]
    neg=[o for o in od if o["stamp_ns"]<1e18]
    valid=[o for o in od if o["stamp_ns"]>1e18]
    same=[(o["stamp_ns"],math.hypot(o["p"][0]-H[o["stamp_ns"]][0][0],o["p"][1]-H[o["stamp_ns"]][0][1])) for o in valid if o["stamp_ns"] in H]
    notin=[o["stamp_ns"] for o in valid if o["stamp_ns"] not in H]
    d=[x for _,x in same]; t0=hs[0]
    print("==",name,"odom",len(od),"stamp<0 (invalid -1s)",len(neg),"stamps",sorted({o['stamp_ns'] for o in neg}),"valid",len(valid),"same-stamp",len(same),"valid-not-in-hist",len(notin))
    print("  dxy P50/P95/max",pct(d,.5),pct(d,.95),round(max(d),3), " frac<0.1m",round(sum(x<0.1 for x in d)/len(d),3)," frac<0.5m",round(sum(x<0.5 for x in d)/len(d),3))
    # error vs time buckets of 5s
    b={}
    for s,x in same: b.setdefault(int((s-t0)/5e9)*5,[]).append(x)
    print("  per-5s median dxy:",{k:round(sorted(v)[len(v)//2],2) for k,v in sorted(b.items())})
    print("  first 5 same-stamp (t-t0, dxy):",[(round((s-t0)/1e9,1),round(x,2)) for s,x in same[:5]])
    # hist outputs coverage: hist stamps in the replay span that replay did NOT produce
    lo,hi=same[0][0],same[-1][0]
    hspan=[s for s in hs if lo<=s<=hi]
    print("  hist outputs in replay span",len(hspan),"replay covers",len(same),"=",round(len(same)/len(hspan),3))
    if notin: print("  not-in-hist examples (offset to nearest hist ms):",[round(min(abs(s-h) for h in hs)/1e6,1) for s in notin[:10]])
