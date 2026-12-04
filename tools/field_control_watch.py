#!/usr/bin/env python3
"""现场控制权持续监视(Phase 6 L1/L2;用户 12-04:「持续确认实际控制来源,而不是开始时只查一次」)。

在笔记本上跑,**只读**:经 ssh 同时跟两条日志,哪一条都不改机器人。

1. Orin 旁路 ``journalctl -u nexwar_sidecar -f``:``held=0/1`` 心跳、``控制权被别的主控拿走``、
   ``TakeControlAck SUCCESS/FAILURE``、``重抢回了控制权``。build 39 就有,不用装新版本。
2. 厂家板(RK3588)``robot_remote.stdout``:``Session X is now master`` / ``set client X as master``
   —— **谁是 master 以这一条为准**(12-03 用它坐实了 App 端 192.168.144.11 拿着控制权)。厂家板的钟
   慢了约 230 天,启动时用 ``date`` 量一次钟差换算成笔记本的钟。

每次变化写一行 JSONL(``t`` = 笔记本 Unix 秒),``field_run_check.py --control-log`` 拿它核录包那段
时间控制权是否一直在 Orin。控制权不在 Orin、或两条来源说法不一致时,终端打红字:**停止运动采集**。

用法::

    python3 tools/field_control_watch.py --out runs/field-logs/ctl-$(date +%m%d-%H%M).jsonl
    # 默认 --orin robot@192.168.168.100 --vendor robot@192.168.234.1;ssh 免密要先配好
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ORIN_IP = "192.168.168.100"
VENDOR_LOG = "ls -td /userdata/log/robot-launch-log-*/ | head -1"
RE_VENDOR_TS = re.compile(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\]")
RE_MASTER = re.compile(r"(?:Session (\S+) is now master|set client (\S+) as master)")
RE_REFUSED = re.compile(r"Current master session (\S+) is of (\w+) type, cannot be preempted")
RE_HELD = re.compile(r"held=([01])")
#: 厂家板日志的钟是板子本地时间(马来西亚 +08,无时区标记)。
VENDOR_TZ = timezone(timedelta(hours=8))


def parse_vendor(line: str, offset_s: float) -> dict | None:
    """厂家板 ``robot_remote`` 一行 → 事件(``t`` 已换成笔记本的钟);不相关的回 None。"""
    m = RE_VENDOR_TS.search(line)
    if not m:
        return None
    vt = vendor_stamp(m[1])
    mm = RE_MASTER.search(line)
    if mm:
        who = (mm[1] or mm[2]).split(":")[0]
        return {"t": vt + offset_s, "src": "vendor", "master": who}
    mr = RE_REFUSED.search(line)
    if mr:
        return {"t": vt + offset_s, "src": "vendor", "master": mr[1].split(":")[0],
                "refused": True, "master_type": mr[2]}
    return None


def parse_sidecar(line: str) -> dict | None:
    """``journalctl -o short-unix`` 的旁路一行 → 事件(``t`` = Orin 的钟,调用方再换)。"""
    head, _, msg = line.partition(" ")
    try:
        t = float(head)
    except ValueError:
        return None
    if "控制权被别的主控拿走" in msg:
        return {"t": t, "src": "sidecar", "held": False, "why": "OnControlLost"}
    if "TakeControlAck: FAILURE" in msg:
        return {"t": t, "src": "sidecar", "held": False, "why": msg.split("FAILURE", 1)[1].strip()}
    if "重抢回了控制权" in msg or "控制权拿回来了" in msg:
        return {"t": t, "src": "sidecar", "held": True, "why": "retake"}
    h = RE_HELD.search(msg)
    if h and "心跳" in msg:
        return {"t": t, "src": "sidecar", "held": h[1] == "1", "why": "heartbeat"}
    return None


class State:
    """两条来源合起来的当前判断。"""

    def __init__(self) -> None:
        self.master: str | None = None
        self.held: bool | None = None
        self.since = time.time()

    def apply(self, e: dict) -> bool:
        changed = False
        if "master" in e and e["master"] != self.master:
            self.master, changed = e["master"], True
        if "held" in e and e["held"] != self.held:
            self.held, changed = e["held"], True
        if changed:
            self.since = e["t"]
        return changed

    def verdict(self) -> tuple[bool, str]:
        if self.master is None and self.held is None:
            return False, "还没读到控制权(两条日志都没来)"
        if self.master is not None and self.master != ORIN_IP:
            return False, f"master 是 {self.master}(不是 Orin {ORIN_IP})"
        if self.held is False:
            return False, "旁路说没握着控制权"
        if self.master is None:
            return True, "旁路说握着(厂家板 master 还没读到)"
        return True, f"master = Orin,旁路 held={int(bool(self.held))}"


async def _ssh(target: str, cmd: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5",
        target, cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)


def vendor_stamp(s: str) -> float:
    """厂家板日志里那种本地时刻字符串 → 秒(按 :data:`VENDOR_TZ` 读;钟差也用同一个函数量,
    板子时区设成什么都抵消掉)。"""
    return datetime.strptime(s[:26], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=VENDOR_TZ).timestamp()


async def clock_offset(target: str, vendor: bool = False) -> float:
    """``本机钟 − 对方钟``(秒),取往返中点;差 0.1 s 量级。厂家板按它日志的格式量。"""
    t0 = time.time()
    p = await _ssh(target, "date '+%Y-%m-%d %H:%M:%S.%N'" if vendor else "date +%s.%N")
    out, _ = await p.communicate()
    t1 = time.time()
    last = out.decode().strip().splitlines()[-1]
    return (t0 + t1) / 2 - (vendor_stamp(last) if vendor else float(last))


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).isoformat(timespec="milliseconds")


async def _follow(target: str, cmd: str, parse, shift: float, q: asyncio.Queue, tag: str) -> None:
    while True:
        p = await _ssh(target, cmd)
        assert p.stdout is not None
        async for raw in p.stdout:
            e = parse(raw.decode(errors="replace").rstrip())
            if e is not None:
                e["t"] += shift
                await q.put(e)
        await q.put({"t": time.time(), "src": tag, "link": "lost"})
        await asyncio.sleep(3)                      # 断了就重连;断的这段在日志里留一行


async def run(a: argparse.Namespace) -> None:
    off_v = await clock_offset(a.vendor, vendor=True)
    off_o = await clock_offset(a.orin)
    out = open(a.out, "a", encoding="utf-8")
    hdr = {"t": time.time(), "src": "watch", "vendor_offset_s": round(off_v, 3),
           "orin_offset_s": round(off_o, 3), "orin": a.orin, "vendor": a.vendor}
    out.write(json.dumps(hdr, ensure_ascii=False) + "\n")
    out.flush()
    print(f"钟差:笔记本 − 厂家板 = {off_v:.1f} s;笔记本 − Orin = {off_o:.3f} s")
    q: asyncio.Queue = asyncio.Queue()
    vcmd = f'f="$({VENDOR_LOG})robot_remote.stdout"; tail -n 400 -F "$f"'
    scmd = "journalctl -u nexwar_sidecar -f -n 50 -o short-unix --no-hostname"
    asyncio.create_task(_follow(a.vendor, vcmd, lambda s: parse_vendor(s, 0.0), off_v, q, "vendor"))
    asyncio.create_task(_follow(a.orin, scmd, parse_sidecar, off_o, q, "sidecar"))
    st = State()
    last_print = 0.0
    while True:
        try:
            e = await asyncio.wait_for(q.get(), timeout=10)
        except asyncio.TimeoutError:
            e = None
        if e is not None:
            changed = st.apply(e) if "link" not in e else True
            e = {**e, "iso": _iso(e["t"]), "master": st.master, "held": st.held}
            if changed or e.get("refused"):
                out.write(json.dumps(e, ensure_ascii=False) + "\n")
                out.flush()
        ok, why = st.verdict()
        now = time.time()
        if e is not None and ("link" in e or changed) or now - last_print > 10:
            last_print = now
            mark = "\033[32m控制权 OK\033[0m" if ok else \
                "\033[41;97m 控制权不在 Orin:停止运动采集 \033[0m"
            link = f"(日志 {e['src']} 断了,重连中)" if e is not None and "link" in e else ""
            print(f"{_iso(now)} {mark} {why}{link}", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--orin", default=f"robot@{ORIN_IP}")
    ap.add_argument("--vendor", default="robot@192.168.234.1")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(run(a))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
