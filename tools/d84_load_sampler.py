#!/usr/bin/env python3
"""D84 负载采样器(1 Hz):负载、可用内存、PSI(内存 / CPU / IO 的 some / full avg10)、磁盘剩余、
指定 PID 的 CPU 时间。触发停止条件就写 ``STOP`` 标记文件(写明哪一条)并退出 3,由编排脚本按记录的
PID 停实验。

停止条件(W1 申请 §4):可用内存 < 4 GiB;PSI 内存 full avg10 > 40% **连续两次**;磁盘剩余 < 10 GB;
别的进程把 1 分钟负载顶到 > ``--max-load``(默认 8)**连续 5 次**
(只报,由所有者决定;``--load-stop`` 才停)。

用法:d84_load_sampler.py OUT_JSONL STOP_FILE --disk /media/liang/E [--pids 1,2,3] [--max-load 8]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path


def psi(kind: str) -> dict:
    out = {}
    try:
        for ln in Path(f"/proc/pressure/{kind}").read_text().splitlines():
            parts = ln.split()
            out[parts[0]] = float(parts[1].split("=")[1])
    except OSError:
        pass
    return out


def mem_avail_gib() -> float:
    for ln in Path("/proc/meminfo").read_text().splitlines():
        if ln.startswith("MemAvailable:"):
            return int(ln.split()[1]) / 1024 / 1024
    return float("nan")


def pid_cpu(pid: int) -> float | None:
    try:
        f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return None


def check(s: dict, hist: dict, a) -> str:
    """返回停止原因(空串 = 不停)。hist 记连续计数。"""
    if s["mem_avail_gib"] < 4.0:
        return f"可用内存 {s['mem_avail_gib']:.2f} GiB < 4"
    hist["psi"] = hist.get("psi", 0) + 1 if s["psi_mem"].get("full", 0.0) > 40.0 else 0
    if hist["psi"] >= 2:
        return "PSI 内存 full avg10 > 40% 连续两次"
    if s["disk_free_gb"] < 10.0:
        return f"磁盘剩余 {s['disk_free_gb']:.1f} GB < 10"
    hist["load"] = hist.get("load", 0) + 1 if s["load1"] > a.max_load else 0
    if hist["load"] >= 5:
        s["load_alarm"] = True
        if a.load_stop:
            return f"1 分钟负载 {s['load1']:.1f} > {a.max_load} 连续 5 次"
    return ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("stop")
    ap.add_argument("--disk", default="/")
    ap.add_argument("--pids", default="")
    ap.add_argument("--max-load", type=float, default=8.0)
    ap.add_argument("--load-stop", action="store_true")
    ap.add_argument("--period", type=float, default=1.0)
    ap.add_argument("--max-samples", type=int, default=0)
    a = ap.parse_args(argv)
    pids = [int(p) for p in a.pids.split(",") if p]
    hist: dict = {}
    n = 0
    with open(a.out, "a") as f:
        while True:
            s = {"t_mono_ns": time.monotonic_ns(), "load1": os.getloadavg()[0],
                 "mem_avail_gib": round(mem_avail_gib(), 3), "psi_mem": psi("memory"),
                 "psi_cpu": psi("cpu"), "psi_io": psi("io"),
                 "disk_free_gb": round(shutil.disk_usage(a.disk).free / 1e9, 2),
                 "pid_cpu_s": {str(p): pid_cpu(p) for p in pids}}
            why = check(s, hist, a)
            s["stop"] = why
            f.write(json.dumps(s, ensure_ascii=False) + "\n")
            f.flush()
            if why:
                Path(a.stop).write_text(why + "\n")
                return 3
            n += 1
            if a.max_samples and n >= a.max_samples:
                return 0
            time.sleep(a.period)


if __name__ == "__main__":
    sys.exit(main())
