#!/usr/bin/env python3
"""D87(第 7A.1 阶段):跑全部台架场景,写汇总和 R86 规范输入。只用 CPU,单进程,约 1 分钟。

用法:``python3 tools/d87_route_bench.py OUT_DIR`` → ``OUT_DIR/summary.jsonl``、``OUT_DIR/r86/<case>.json``。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages/robot-agent/tests"))
import route_bench as RB  # noqa: E402


def main(out: Path) -> None:
    (out / "r86").mkdir(parents=True, exist_ok=True)
    rr, res = RB.reroute_cases()
    with (out / "summary.jsonl").open("w") as f:
        for c in RB.cases() + RB.rejoin_cases() + RB.bypass_cases() + rr:
            r = RB.run(c)
            r86 = r.pop("r86")
            name = re.sub(r"[^\w.-]+", "_", c.name)
            (out / "r86" / f"{name}.json").write_text(json.dumps(r86, ensure_ascii=False))
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(f"{c.name:<44} {r['state']:<8} 预期 {r['expect']:<11} 车体出界(自己动) "
                  f"{r['body_out_moving']} 中心 {r['centre_out']} 进墙 {r['wall_hits']} "
                  f"剩必经点 {r['must_pass_left']}")
        f.write(json.dumps({"reroute": res}, ensure_ascii=False) + "\n")
    print("换路:", res)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
