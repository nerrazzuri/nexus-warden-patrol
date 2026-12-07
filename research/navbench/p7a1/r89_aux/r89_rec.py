import json,sys,collections,statistics as st
def pct(xs,q):
    s=sorted(xs); return s[min(len(s)-1,int(q*len(s)))] if s else None
for name,path in [("D72-map","/media/liang/E/navbench-wt/d72-runs/smoke-map/rec.jsonl"),
                  ("D73-r1-badinit","/media/liang/E/navbench-wt/d73-runs/smoke/run1-bad-init/rec.jsonl"),
                  ("D73-r2-1x","/media/liang/E/navbench-wt/d73-runs/smoke/run2-rate1/rec.jsonl"),
                  ("D73-r3-0.5x","/media/liang/E/navbench-wt/d73-runs/smoke/rec.jsonl")]:
    R=[json.loads(l) for l in open(path)]
    od=[r for r in R if r["k"]=="odom"]; idn=[r["d"] for r in R if r["k"]=="ident"]
    sc=collections.Counter(o["stamp_ns"] for o in od); ic=collections.Counter(d["odom_stamp_ns"] for d in idn)
    dup_od=sum(v for v in sc.values() if v>1); dup_id=sum(v for v in ic.values() if v>1)
    od_no_id=sum(1 for s in sc if s not in ic); id_no_od=sum(1 for s in ic if s not in sc)
    outs=[d["out_seq"] for d in idn]
    cons=[d["consumed"] for d in idn if d["consumed"]]
    ins=[c["in_seq"] for c in cons]; hdr=[c["hdr_ns"] for c in cons]
    # frame gaps in bag units (0.1s period)
    gaps=[round((b-a)/1e8) for a,b in zip(hdr,hdr[1:])]
    gc=collections.Counter(gaps)
    insg=[b-a for a,b in zip(ins,ins[1:])]
    # stamp == imu_last ?
    eq_imu=sum(1 for d in idn if d["consumed"] and abs(d["odom_stamp_ns"]-d["consumed"]["imu_last_ns"])<1000)
    imu_n=[c["imu_n"] for c in cons]
    # odom rx order vs stamp order
    st_rx=[o["stamp_ns"] for o in sorted(od,key=lambda o:o["rx"])]
    nonmono=sum(1 for a,b in zip(st_rx,st_rx[1:]) if b<=a)
    span_s=(hdr[-1]-hdr[0])/1e9
    bag_frames_span=round(span_s/0.1)+1
    # wall time of outputs (pub mono) vs bag span
    pm=[d["pub_mono_ns"] for d in idn]; wall=(pm[-1]-pm[0])/1e9
    # big jumps in pose
    jumps=[ (((b["p"][0]-a["p"][0])**2+(b["p"][1]-a["p"][1])**2)**.5, (b["stamp_ns"]-a["stamp_ns"])/1e9) for a,b in zip(od,od[1:])]
    vmax=max(j/dt for j,dt in jumps if dt>0)
    print(json.dumps(dict(run=name,odom=len(od),ident=len(idn),uniq_od_stamps=len(sc),dup_odom_rows=dup_od,dup_ident_rows=dup_id,
      od_stamp_without_ident=od_no_id,ident_without_od=id_no_od,out_seq_first_last=(outs[0],outs[-1]),out_seq_contig=outs==list(range(1,len(outs)+1)),
      consumed_null=len(idn)-len(cons),in_seq_first_last=(ins[0],ins[-1]),in_seq_gap_hist=dict(collections.Counter(insg)),
      hdr_gap_frames_hist=dict(sorted(gc.items())),max_hdr_gap_s=max(gaps)/10,consumed_span_s=round(span_s,2),
      first_hdr=hdr[0],last_hdr=hdr[-1],bag_frames_in_span_est=bag_frames_span,odom_stamp_eq_imu_last=eq_imu,
      imu_n_min_p50_max=(min(imu_n),pct(imu_n,.5),max(imu_n)),pub_wall_span_s=round(wall,1),rx_stamp_nonmono=nonmono,
      backlog_hist=dict(sorted(collections.Counter(c["backlog"] for c in cons).items())),dropped_old_last=idn[-1]["dropped_old"],
      max_speed_mps=round(vmax,2),first_p=od[0]["p"],last_p=od[-1]["p"]),ensure_ascii=False))
