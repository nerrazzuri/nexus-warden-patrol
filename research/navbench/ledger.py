#!/usr/bin/env python3
"""Navigation-benchmark experiment ledger + run wrapper (research only, never used by production).

Every run appends one JSON line to docs/research/navigation-benchmark/04-experiment-ledger.jsonl:
code version (commit + dirty files), command, inputs (dataset id / path / hash source), host load before/after,
/usr/bin/time resource numbers, exit code, declared status and result paths.

Status vocabulary (prompt §8): PASS FAIL XFAIL NOT_RUN INVALID NOT_APPLICABLE (+ DONE for pure measurement runs
whose interpretation lives in the results report). A run is INVALID when input completeness / repeatability
cannot be shown; the wrapper never upgrades a status on its own.

Usage:
  ledger.py run --exp B08-CI1-agent --cap B08 --layer CI-1 --out runs/navigation-benchmark/x -- <cmd...>
  ledger.py note --exp ... --cap ... --layer ... --status NOT_RUN --notes "why"
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs/research/navigation-benchmark/04-experiment-ledger.jsonl"
STATUSES = {"PASS", "FAIL", "XFAIL", "NOT_RUN", "INVALID", "NOT_APPLICABLE", "DONE"}


def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True).stdout.strip()


def code_state() -> dict:
    dirty = [ln[3:] for ln in _git("status", "--porcelain").splitlines() if ln.strip()]
    return {"commit": _git("rev-parse", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": dirty[:50], "dirty_count": len(dirty)}


def host_state() -> dict:
    load = os.getloadavg()
    st = os.statvfs("/")
    return {"host": socket.gethostname(), "ncpu": os.cpu_count(), "load1": round(load[0], 2),
            "load5": round(load[1], 2), "root_free_gb": round(st.f_bavail * st.f_frsize / 2**30, 1),
            "ros_domain_id": os.environ.get("ROS_DOMAIN_ID"),
            "rmw": os.environ.get("RMW_IMPLEMENTATION"),
            "ros_localhost_only": os.environ.get("ROS_LOCALHOST_ONLY")}


def _parse_time_v(text: str) -> dict:
    out = {}
    pats = {"user_s": r"User time \(seconds\): ([\d.]+)", "sys_s": r"System time \(seconds\): ([\d.]+)",
            "max_rss_mb": r"Maximum resident set size \(kbytes\): (\d+)", "cpu_pct": r"Percent of CPU this job got: (\d+)%"}
    for k, p in pats.items():
        m = re.search(p, text)
        if m:
            v = float(m.group(1))
            out[k] = round(v / 1024, 1) if k == "max_rss_mb" else v
    return out


def append(rec: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")


def base(args) -> dict:
    return {"exp_id": args.exp, "capability": args.cap, "layer": args.layer,
            "inputs": [json.loads(i) if i.startswith("{") else {"path": i} for i in (args.input or [])],
            "config": args.config, "notes": args.notes, "code": code_state()}


def cmd_run(args) -> int:
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    run_id = f"{args.exp}-{dt.datetime.now().strftime('%Y%m%dT%H%M%S')}"
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    before = host_state()
    t0 = time.time()
    tv = out / "time-v.txt"
    with (out / "stdout.txt").open("w") as so, (out / "stderr.txt").open("w") as se:
        p = subprocess.run(["/usr/bin/time", "-v", "-o", str(tv), *cmd], stdout=so, stderr=se,
                           cwd=args.cwd or ROOT)
    rec = base(args)
    rec.update({"run_id": run_id, "started": dt.datetime.fromtimestamp(t0).isoformat(timespec="seconds"),
                "wall_s": round(time.time() - t0, 1), "cmd": " ".join(shlex.quote(c) for c in cmd),
                "exit_code": p.returncode, "host_before": before, "host_after": host_state(),
                "resources": _parse_time_v(tv.read_text()) if tv.exists() else {},
                "results_path": str(out), "status": args.status or ("DONE" if p.returncode == 0 else "FAIL")})
    if rec["status"] not in STATUSES:
        raise SystemExit(f"bad status {rec['status']}")
    append(rec)
    print(json.dumps({k: rec[k] for k in ("run_id", "exit_code", "wall_s", "status", "results_path")}, ensure_ascii=False))
    return p.returncode


def cmd_note(args) -> int:
    if args.status not in STATUSES:
        raise SystemExit(f"bad status {args.status}")
    rec = base(args)
    rec.update({"run_id": f"{args.exp}-{dt.datetime.now().strftime('%Y%m%dT%H%M%S')}",
                "started": dt.datetime.now().isoformat(timespec="seconds"), "status": args.status,
                "metrics": json.loads(args.metrics) if args.metrics else {}, "results_path": args.out})
    append(rec)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="sub", required=True)
    for name in ("run", "note"):
        s = sub.add_parser(name)
        s.add_argument("--exp", required=True)
        s.add_argument("--cap", required=True)
        s.add_argument("--layer", required=True, help="CI-1 | L1-replay | L2-sim | L3-hil | L4-field | offline-analysis")
        s.add_argument("--input", action="append")
        s.add_argument("--config")
        s.add_argument("--notes")
        s.add_argument("--status")
        s.add_argument("--out")
        if name == "run":
            s.add_argument("--cwd")
            s.add_argument("cmd", nargs=argparse.REMAINDER)
        else:
            s.add_argument("--metrics")
    a = ap.parse_args()
    return cmd_run(a) if a.sub == "run" else cmd_note(a)


if __name__ == "__main__":
    sys.exit(main())
