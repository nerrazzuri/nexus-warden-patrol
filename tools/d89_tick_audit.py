#!/usr/bin/env python3
"""D89(第 7A.1 阶段):拿 D78 已有跑次的逐拍日志,把「每拍墙钟间隔」按**这一拍速度从哪来**拆开。

只读已有文件,不跑新实验。输入是一个 D78 跑次目录(``profile_raw.json`` 的 ``cmds`` = 每次
``_send`` 的墙钟时刻 + 速度;``exec.jsonl`` = 同一拍代理记的来源 ``src``:``ctl`` = Nav2 控制器,
``agent`` = 代理自己,零速度单列)。

对齐方式:两份都是每拍一条,取尾部等长对齐;用速度一致的比例报告对齐率(不到 90% 的结论要打折)。
用法:``python3 tools/d89_tick_audit.py RUN_DIR [RUN_DIR ...]`` → 每个跑次一行 JSON。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

CAP_MS = 295.0          # 测试台每拍等 Nav2 出速度的上限是 60 × 5 ms = 0.3 s(tools/navbench.py)


def _q(a: list[float], p: float) -> float | None:
    if not a:
        return None
    a = sorted(a)
    return round(a[min(len(a) - 1, int(p * len(a)))], 1)


def audit(run: Path) -> dict:
    cmds = json.loads((run / "profile_raw.json").read_text())["cmds"]
    ex = [json.loads(x) for x in (run / "exec.jsonl").read_text().splitlines() if x.strip()]
    n = min(len(cmds), len(ex))
    cmds, ex = cmds[-n:], ex[-n:]
    align = sum(abs(c[1] - round(e["vx"], 3)) < 0.01 for c, e in zip(cmds, ex, strict=True)) / n
    by: dict[str, list[float]] = {}
    for i in range(n - 1):
        k = ex[i]["src"] if (ex[i]["vx"] or ex[i]["wz"]) else "zero"
        by.setdefault(k, []).append((cmds[i + 1][0] - cmds[i][0]) * 1e3)
    return {"run": run.name, "ticks": n, "align": round(align, 2),
            "by_src": {k: {"n": len(v), "p50_ms": _q(v, .5), "p95_ms": _q(v, .95),
                           "cap_hits": sum(x >= CAP_MS for x in v)} for k, v in sorted(by.items())}}


if __name__ == "__main__":
    for a in sys.argv[1:]:
        print(json.dumps(audit(Path(a)), ensure_ascii=False))
