import json
P0=1776401023199374914  # prior stamp
for name,path,rate in [("D72-map","/media/liang/E/navbench-wt/d72-runs/smoke-map/rec.jsonl",1.0),
                  ("r1","/media/liang/E/navbench-wt/d73-runs/smoke/run1-bad-init/rec.jsonl",1.0),
                  ("r2","/media/liang/E/navbench-wt/d73-runs/smoke/run2-rate1/rec.jsonl",1.0),
                  ("r3","/media/liang/E/navbench-wt/d73-runs/smoke/rec.jsonl",0.5)]:
    R=[json.loads(l) for l in open(path)]
    idn=[r["d"] for r in R if r["k"]=="ident"]
    c0=idn[0]["consumed"]
    print("==",name,"first hdr - prior stamp s:",round((c0["hdr_ns"]-P0)/1e9,2))
    # lag: wall recv elapsed*rate minus bag elapsed
    lags=[]
    for d in idn:
        c=d["consumed"]
        lags.append(((c["recv_mono_ns"]-c0["recv_mono_ns"])*rate-(c["hdr_ns"]-c0["hdr_ns"]))/1e9)
    print(" recv lag(bag-s, + = engine received later than schedule) first/min/max/last:",round(lags[0],2),round(min(lags),2),round(max(lags),2),round(lags[-1],2))
    zero=[(i,d["out_seq"],round((d["consumed"]["hdr_ns"]-c0["hdr_ns"])/1e9,2),d["consumed"]["imu_n"],d["odom_stamp_ns"]-d["consumed"]["hdr_ns"]) for i,d in enumerate(idn) if d["consumed"]["imu_n"]==0]
    print(" zero-imu consumptions:",len(zero),zero[:12])
    # imu coverage gaps: imu_first - start
    late=[(d["out_seq"],round((d["consumed"]["imu_first_ns"]-d["consumed"]["start_ns"])/1e6)) for d in idn if d["consumed"]["imu_n"]>0 and d["consumed"]["imu_first_ns"]-d["consumed"]["start_ns"]>-0e6 and d["consumed"]["imu_first_ns"]>d["consumed"]["start_ns"]+20e6]
    print(" consumptions whose first IMU > start+20ms:",len(late),late[:8])
    for d in idn[:6]:
        c=d["consumed"]; print("  out",d["out_seq"],"in",c["in_seq"],"hdr+",round((c["hdr_ns"]-c0["hdr_ns"])/1e9,2),"recv_wall+",round((c["recv_mono_ns"]-c0["recv_mono_ns"])/1e9,2),"imu_n",c["imu_n"],"backlog",c["backlog"])
