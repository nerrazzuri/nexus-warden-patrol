#!/usr/bin/env python3
"""R89 round-2: independent read-only audit of recorded Super-LIO outputs (rec.jsonl) through DEV IdentBinder,
layer by layer. Reference for pose error = D73 run3 (0.5x, PASS per DEV) at the SAME header stamp (exact match).
Usage: r89_d83_replay_audit.py REF_rec.jsonl rec.jsonl [...]
"""
from __future__ import annotations

import json
import math
import sys

from nexwar_agent.native_ident import IdentBinder
from nexwar_contract.identbridge import Ident
from nexwar_contract.src_ident import from_superlio


def load(path):
    return [json.loads(x) for x in open(path, encoding="utf-8")]


def audit(path, ref):
    rows = load(path)
    t = [0.0]
    b = IdentBinder(lambda: t[0])
    b.set_sessions("replay", "replay")
    pose_of, ident_of = {}, {}
    for d in rows:                                   # same feeding as DEV tool, independent bookkeeping
        t[0] = d["rx"] / 1e9
        if d["k"] == "odom":
            pose_of.setdefault(int(d["stamp_ns"]), d["p"])
            b.on_pose(int(d["stamp_ns"]))
        elif d["k"] == "ident":
            s = from_superlio(d["d"])
            ident_of.setdefault(s.out_stamp_ns, d["d"])
            b.on_ident(Ident(s, s.out_stamp_ns, "replay", "replay"))
    t[0] += 10.0
    b.expire()
    proven = [x for x in b.results if x.proven]
    odom = [d for d in rows if d["k"] == "odom"]
    idents = [d["d"] for d in rows if d["k"] == "ident"]
    cons = [d["consumed"] for d in idents if d.get("consumed")]
    # identity layer
    neg_proven = sum(1 for x in proven if x.stamp_ns < 0)
    out_rng = []
    imu0 = 0
    for x in proven:
        c = (ident_of.get(x.stamp_ns) or {}).get("consumed")
        if not c:
            continue
        if c["imu_n"] == 0:
            imu0 += 1
        if not (c["start_ns"] - 1 <= x.stamp_ns <= c["end_ns"] + 1):
            out_rng.append((x.stamp_ns - c["end_ns"]) / 1e6)
    stamps = [int(d["stamp_ns"]) for d in odom]
    back = sum(1 for a, c in zip(stamps, stamps[1:]) if c <= a)
    # input layer (sensor-time gaps between consecutive consumed lidar frames)
    seqs = [c["in_seq"] for c in cons]
    seq_gap = sum(max(0, b2 - a - 1) for a, b2 in zip(seqs, seqs[1:]))
    dts = [(c2["start_ns"] - c1["end_ns"]) / 1e9 for c1, c2 in zip(cons, cons[1:])]
    gaps_1 = sum(1 for g in dts if g > 1.0)
    gaps_2 = sum(1 for g in dts if g > 2.0)
    first_seq = seqs[0] if seqs else None
    span = (cons[-1]["end_ns"] - cons[0]["start_ns"]) / 1e9 if cons else 0
    backlog_max = max((c.get("backlog", 0) for c in cons), default=None)
    dropped_old = sum(d.get("dropped_old", 0) for d in idents)
    # freshness layer: engine publish latency vs consume (same engine clock)
    pub_lat = sorted((d["pub_mono_ns"] - d["consumed"]["recv_mono_ns"]) / 1e6 for d in idents if d.get("consumed"))
    # pose layer: error vs reference at the same stamp
    errs = []
    for x in proven:
        if x.stamp_ns in ref and x.stamp_ns > 0:
            p, q = pose_of[x.stamp_ns], ref[x.stamp_ns]
            errs.append(math.hypot(p[0] - q[0], p[1] - q[1]))
    errs.sort()

    def pct(v, f):
        return None if not v else round(v[min(len(v) - 1, int(f * len(v)))], 3)
    return {
        "file": path, "odom": len(odom), "ident": len(idents), "consumed_null": len(idents) - len(cons),
        "dev_proven": len(proven), "dev_codes": b.stats()["codes"],
        "L1_identity": {"proven_with_negative_stamp": neg_proven, "proven_stamp_outside_input_range": len(out_rng),
                        "outside_range_ms_max": max(out_rng, default=None),
                        "proven_with_imu_n0": imu0, "pose_stamp_nonincreasing_steps": back},
        "L2_input": {"first_in_seq": first_seq, "consumed_frames": len(cons), "in_seq_gap_total": seq_gap,
                     "dev_tracker_gaps": b.tracker.gaps, "sensor_gaps_gt1s": gaps_1, "sensor_gaps_gt2s": gaps_2,
                     "sensor_gap_max_s": round(max(dts, default=0), 3), "consumed_span_s": round(span, 2),
                     "engine_backlog_field_max(ignored_by_D83)": backlog_max,
                     "engine_dropped_old_sum(ignored_by_D83)": dropped_old},
        "L3_fresh": {"dev_max_fresh_gap_s": round(b.max_fresh_gap_s, 3),
                     "engine_recv_to_pub_ms_p50_p95_max": [pct(pub_lat, .5), pct(pub_lat, .95),
                                                           round(pub_lat[-1], 1) if pub_lat else None]},
        "L4_pose_vs_ref": {"proven_with_ref": len(errs), "err_m_p50_p95_max": [pct(errs, .5), pct(errs, .95),
                                                                               round(errs[-1], 3) if errs else None],
                           "proven_err_gt_0.5m": sum(e > 0.5 for e in errs),
                           "proven_err_gt_2m": sum(e > 2.0 for e in errs)},
    }


if __name__ == "__main__":
    ref = {int(d["stamp_ns"]): d["p"] for d in load(sys.argv[1]) if d["k"] == "odom"}
    for p in sys.argv[2:]:
        print(json.dumps(audit(p, ref), ensure_ascii=False))
