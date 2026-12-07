#!/usr/bin/env python3
"""D83:把已经录下的 Super-LIO 真引擎输出(``/lio/odom`` + ``/lio/src_ident``,D72 / D73 回放的 rec.jsonl)
按录下时的收到顺序喂给代理的配对器 :class:`nexwar_agent.native_ident.IdentBinder`,打统计。

只读已有文件,不起引擎。收到时刻用录制进程的单调钟(``rx``,纳秒)。会话号固定(回放里不换图)。
用法:``python tools/d83_ident_replay.py <rec.jsonl> [...]``
"""
from __future__ import annotations

import json
import sys

from nexwar_agent.native_ident import IdentBinder
from nexwar_contract.identbridge import Ident
from nexwar_contract.src_ident import from_superlio


def run(path: str) -> dict:
    t = [0.0]
    b = IdentBinder(lambda: t[0])
    b.set_sessions("replay", "replay")
    for line in open(path, encoding="utf-8"):
        d = json.loads(line)
        t[0] = d["rx"] / 1e9
        if d["k"] == "odom":
            b.on_pose(int(d["stamp_ns"]))
        elif d["k"] == "ident":
            s = from_superlio(d["d"])
            b.on_ident(Ident(s, s.out_stamp_ns, "replay", "replay"))
    t[0] += 10.0
    b.expire()
    return {"file": path, **b.stats()}


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(json.dumps(run(p), ensure_ascii=False))
