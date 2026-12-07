import json
for name,path,rate in [("D72","/media/liang/E/navbench-wt/d72-runs/smoke-map/rec.jsonl",1),("r2","/media/liang/E/navbench-wt/d73-runs/smoke/run2-rate1/rec.jsonl",1),("r3","/media/liang/E/navbench-wt/d73-runs/smoke/rec.jsonl",.5)]:
    idn=[json.loads(l)["d"] for l in open(path) if '"ident"' in l]
    c=[d["consumed"] for d in idn]
    out=[]
    for a,b,d in zip(c,c[1:],idn[1:]):
        g=(b["hdr_ns"]-a["hdr_ns"])/1e9
        if g>=0.8:
            out.append((d["out_seq"],round(g,1),round((b["recv_mono_ns"]-a["recv_mono_ns"])/1e9*rate,2),round((b["consume_mono_ns"]-b["recv_mono_ns"])/1e6,1),round((a["consume_mono_ns"]-a["recv_mono_ns"])/1e6,1), round((d["pub_mono_ns"]-a["recv_mono_ns"])/1e9,2)))
    print(name,"(out_seq, hdr_gap_s, recv_gap_bag_s, consume_lat_ms_after, consume_lat_ms_before, prev_recv->this_pub_s)")
    for o in out: print("  ",o)
    # processing time per frame: pub - consume
    pt=sorted((d["pub_mono_ns"]-d["consumed"]["consume_mono_ns"])/1e6 for d in idn)
    print("  proc ms p50/p95/max",round(pt[len(pt)//2],1),round(pt[int(.95*len(pt))],1),round(pt[-1],1))
