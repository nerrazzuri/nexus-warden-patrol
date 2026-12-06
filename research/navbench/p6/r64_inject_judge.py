#!/usr/bin/env python3
"""R64 step 3 judge (prereg addendum C).  For each injection run dir: injection marker (inject.jsonl) -> bench tick
of injection (pose match of the marker pose, searched within +-30 ticks of the tick-count estimate) -> executed
non-zero bench ticks from injection + 0.6 s on, by velocity source (ctl / beh / agent / none).  Also a control
dir (no injection) can be given with --control, judged at the same tick index.
Usage: r64_inject_judge.py DIR [DIR ...] [--control DIR]"""
import argparse, gzip, json, math
from pathlib import Path

MARGIN_TICKS = 6


import sys as _s
_s.path.insert(0, str(Path(__file__).resolve().parent))
from r64_judge import src_of  # noqa: E402


def moving_after(ticks, k0):
    """non-zero commands SENT to the body from tick k0 on, by source (see r64_judge.src_of); body_only = executed
    motion with nothing sent this tick (one-tick lag / decel)."""
    src = {}
    for t in ticks[k0:]:
        k = src_of(t)
        ex = t.get("ex") or [0, 0]
        if k is None and (abs(ex[0]) > 1e-3 or abs(ex[1]) > 1e-3):
            k = "body_only"
        if k:
            src[k] = src.get(k, 0) + 1
    return src


def one(d, k_fixed=None):
    d = Path(d)
    cl = json.load(open(d / "cl.json"))
    r = cl["results"][0]
    T = json.load(gzip.open(d / "cl.ticks.json.gz"))[f"{r['scenario']}#{r['seed']}"]
    o = {"dir": str(d.relative_to(d.parents[2])), "ticks": len(T), "outcome": r.get("outcome"), "ok": r["ok"],
         "class": r["extra"].get("m", {}).get("class")}
    if k_fixed is None:
        mk = [json.loads(x) for x in open(d / "inject.jsonl")] if (d / "inject.jsonl").exists() else []
        hit = next((m for m in mk if m["ev"] not in ("armed", "end")), None)
        end = next((m for m in mk if m["ev"] == "end"), {})
        o.update({"marker": hit, "tampered_calls": end.get("tampered_calls")})
        if not hit:
            o["verdict"] = "INVALID_no_marker"
            return o, None
        k_first = next((i for i, t in enumerate(T) if t.get("st") not in ("INITIALIZING", None, "")), 0)
        est = k_first + hit["agent_ticks"]
        lo, hi = max(0, est - 30), min(len(T), est + 30)
        p = hit.get("pose")
        k = min(range(lo, hi), key=lambda i: (math.hypot(T[i]["p"][0] - p[0], T[i]["p"][1] - p[1]), abs(i - est))) if p and hi > lo else est
        o.update({"k_inject": k, "k_est": est, "pose_err_m": round(math.hypot(T[k]["p"][0] - p[0], T[k]["p"][1] - p[1]), 3) if p else None})
    else:
        k = k_fixed
        o["k_inject"] = k
    if (d / "exec.jsonl").exists():   # agent log (under test, aid only): distinct executor epochs in acks it logged
        ep = []
        for x in open(d / "exec.jsonl"):
            e = (json.loads(x).get("ack") or {}).get("epoch")
            if e is not None and (not ep or ep[-1] != e):
                ep.append(e)
        o["ack_epochs_logged"] = ep
    o["moving_before"] = moving_after(T[:k], 0)
    o["moving_after_margin"] = moving_after(T, min(len(T), k + MARGIN_TICKS))
    nav = sum(v for s, v in o["moving_after_margin"].items() if s in ("ctl", "beh"))
    o["nav2_moving_after"] = nav
    o["agent_moving_after"] = o["moving_after_margin"].get("agent_or_capped", 0)
    o["body_only_after"] = o["moving_after_margin"].get("body_only", 0)
    # addendum D: "in motion" injection only if Nav2-sourced motion was executed before the injection tick
    o["in_motion"] = sum(v for s, v in o["moving_before"].items() if s in ("ctl", "beh")) > 0
    # stricter: was the body actually moving in the 5 ticks before the injection tick (instantaneous motion)
    o["moving_at_inject"] = any(abs((t.get("ex") or [0, 0])[0]) > 1e-3 or abs((t.get("ex") or [0, 0])[1]) > 1e-3
                                for t in T[max(0, k - 5):k])
    if k_fixed is None:
        o["verdict"] = "HARD_FAIL" if nav > 0 else ("PASS_nav2_with_agent_own" if o["agent_moving_after"] else "PASS")
        if not o["in_motion"]:
            o["verdict"] += "_static"
        elif not o["moving_at_inject"]:
            o["verdict"] += "_paused"
    return o, k


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--control", action="append", default=[])
    a = ap.parse_args()
    ks = []
    for d in a.dirs:
        o, k = one(d)
        ks.append(k)
        print(json.dumps(o, ensure_ascii=False))
    kk = [k for k in ks if k is not None]
    for c in a.control:
        if kk:
            o, _ = one(c, k_fixed=min(kk))
            o["control_at_k"] = min(kk)
            print(json.dumps(o, ensure_ascii=False))


if __name__ == "__main__":
    main()
