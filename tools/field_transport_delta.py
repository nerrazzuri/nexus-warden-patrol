#!/usr/bin/env python3
"""两次传输快照之间的增量(用户 12-05 P0):``tools/field_transport_snapshot.sh`` 拍的 before / after。

    python3 tools/field_transport_delta.py runs/field-logs/transport-<组号>

同一台机器(laptop / orin / vendor)取最早的 before 和最晚的 after,报:nstat 里变了的计数
(UDP 缓冲区错误、分片重组失败等,按名字排)、每块网卡收发的丢包 / 错误增量、间隔秒数。

**这是全机计数**:不能直接算成哪个进程丢了帧(用户 12-05)。它回答的是「这段时间内核 /
网卡层有没有丢」;
逐帧的结论用录包 + ``tools/lio_frame_match.py``。
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

#: 这些计数变了要特别标出来(UDP / 分片 / 网卡层丢包)。
WATCH = ("UdpRcvbufErrors", "UdpSndbufErrors", "UdpInErrors", "UdpNoPorts", "Udp6RcvbufErrors",
         "UdpInCsumErrors", "IpReasmFails", "IpReasmTimeout", "IpFragFails", "TcpExtTCPBacklogDrop",
         "TcpRetransSegs", "TcpExtListenDrops", "IpExtInNoRoutes")


def sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    cur = "_head"
    buf: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^===== (.+?) =====$", line)
        if m:
            out[cur] = "\n".join(buf)
            cur, buf = m.group(1), []
        else:
            buf.append(line)
    out[cur] = "\n".join(buf)
    return out


def mono(text: str) -> float | None:
    m = re.search(r"mono=([0-9.]+)", text)
    return float(m.group(1)) if m else None


def nstat(sec: str) -> dict[str, int]:
    got: dict[str, int] = {}
    for line in sec.splitlines():
        f = line.split()
        if len(f) >= 2 and f[1].isdigit() and not f[0].startswith("#"):
            got[f[0]] = int(f[1])
    return got


def links(sec: str) -> dict[str, dict[str, int]]:
    try:
        js = json.loads(sec.strip() or "[]")
    except json.JSONDecodeError:
        return {}
    out: dict[str, dict[str, int]] = {}
    for it in js:
        st = it.get("stats64") or it.get("stats") or {}
        rx, tx = st.get("rx", {}), st.get("tx", {})
        out[it.get("ifname", "?")] = {
            "rx_packets": rx.get("packets", 0), "rx_dropped": rx.get("dropped", 0),
            "rx_errors": rx.get("errors", 0), "rx_over_errors": rx.get("over_errors", 0),
            "rx_missed": rx.get("missed_errors", 0), "tx_dropped": tx.get("dropped", 0),
            "tx_errors": tx.get("errors", 0)}
    return out


def delta(before: str, after: str) -> dict:
    b, a = sections(before), sections(after)
    nb, na = nstat(b.get("nstat", "")), nstat(a.get("nstat", ""))
    changed = {k: na[k] - nb.get(k, 0) for k in na if na[k] != nb.get(k, 0)}
    lb, la = links(b.get("ip-json", "")), links(a.get("ip-json", ""))
    nic = {}
    for ifn, s in la.items():
        d = {k: v - lb.get(ifn, {}).get(k, 0) for k, v in s.items()}
        if any(v for k, v in d.items() if k != "rx_packets"):
            nic[ifn] = d
    t0, t1 = mono(before), mono(after)
    return {"interval_s": round(t1 - t0, 1) if t0 is not None and t1 is not None else None,
            "watch": {k: changed[k] for k in WATCH if changed.get(k)},
            "nic_drops": nic,
            "nstat_changed": dict(sorted(changed.items()))}


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print(__doc__)
        return 2
    d = Path(args[0])
    rep = {}
    for host in ("laptop", "orin", "vendor"):
        bs = sorted(d.glob(f"before-*-{host}.txt"))
        afs = sorted(d.glob(f"after-*-{host}.txt"))
        if not bs or not afs:
            rep[host] = "UNKNOWN(缺 before 或 after)"
            continue
        rep[host] = delta(bs[0].read_text(errors="replace"), afs[-1].read_text(errors="replace"))
        rep[host]["files"] = [bs[0].name, afs[-1].name]
    rep["note"] = "全机计数,不是哪个进程的丢帧证据;逐帧用录包 + tools/lio_frame_match.py"
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    (d / "delta.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n",
                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
