import json,math
H={s:(p,q) for s,p,q in json.load(open("/tmp/claude-1000/s/465347536984/scratchpad/hist.json"))}
t0=min(H)
for name,path in [("r2","/media/liang/E/navbench-wt/d73-runs/smoke/run2-rate1/rec.jsonl"),("r3","/media/liang/E/navbench-wt/d73-runs/smoke/rec.jsonl"),("r1","/media/liang/E/navbench-wt/d73-runs/smoke/run1-bad-init/rec.jsonl")]:
    R=[json.loads(l) for l in open(path)]
    od={r["stamp_ns"]:r["p"] for r in R if r["k"]=="odom"}
    idn=[r["d"] for r in R if r["k"]=="ident"]
    print("==",name)
    prev=None
    for d in idn:
        c=d["consumed"]; s=d["odom_stamp_ns"]
        dx=None
        if s in H: p=od[s]; dx=round(math.hypot(p[0]-H[s][0][0],p[1]-H[s][0][1]),2)
        gap=round((c["hdr_ns"]-prev)/1e8) if prev else None
        prev=c["hdr_ns"]
        t=round((c["hdr_ns"]-t0)/1e9,1)
        if (gap and gap>=8) or c["imu_n"]==0 or (name!="r3" and 10<=t<=22 and d["out_seq"]%3==0):
            print(f"  out{d['out_seq']} t={t} gap_frames={gap} imu_n={c['imu_n']} backlog={c['backlog']} dxy={dx}")
