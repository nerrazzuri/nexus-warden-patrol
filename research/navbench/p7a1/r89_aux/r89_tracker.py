import sys,json,collections
sys.dont_write_bytecode=True
sys.path.insert(0,"/media/liang/E/navbench-wt/p7a1-dev/packages/contract/src")
from nexwar_contract.src_ident import from_superlio, SrcIdentTracker
for name,path in [("D72","/media/liang/E/navbench-wt/d72-runs/smoke-map/rec.jsonl"),("r1","/media/liang/E/navbench-wt/d73-runs/smoke/run1-bad-init/rec.jsonl"),("r2","/media/liang/E/navbench-wt/d73-runs/smoke/run2-rate1/rec.jsonl"),("r3","/media/liang/E/navbench-wt/d73-runs/smoke/rec.jsonl")]:
    idn=[json.loads(l)["d"] for l in open(path) if '"ident"' in l]
    clk=[0]
    tr=SrcIdentTracker(mono_ns=lambda: clk[0])
    res=collections.Counter(); bad_stamp_proven=0; zero_imu_proven=0
    for d in idn:
        clk[0]=d["pub_mono_ns"]
        c=tr.feed(from_superlio(d))
        res["proven" if c.proven else ("ok_unproven" if c.ok else "rejected")]+=1
        if c.proven and d["odom_stamp_ns"]<0: bad_stamp_proven+=1
        if c.proven and d["consumed"]["imu_n"]==0: zero_imu_proven+=1
    print(name,dict(res),"tracker_gaps",tr.gaps,"reject_codes",tr.counts,"proven_with_stamp<0",bad_stamp_proven,"proven_with_imu_n=0",zero_imu_proven)
