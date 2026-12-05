"""E-B09-FI-01 / SF4 端到端故障注入(研究目录,不在仓库测试树):排程巡逻途中仿真 HAL 报一个致命故障,
看机器人停不停、任务结束没有、多久。

期望(规范 / 引擎规则表 ``engine/safety.py:112-116``:``FaultEvent(fatal)`` → ABORT):停下、任务中止。
设计 W00c5a:狗只上报故障事实(``robot_fault``),判定在站点;站点只按文字认「跌倒」。
本测试**记录实际行为**,不断言期望 —— 结论写进 ``work/fi-matrix.md``。

复用站点测试的台子与 autouse 夹具(从 ``packages/site-node/tests/conftest.py`` 按路径导入,
包括许可 / 核对 / 余量 / 测试盘这些测试替身),与仓库里站点测试的条件一致。
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SITE_TESTS = REPO / "packages" / "site-node" / "tests"
sys.path.insert(0, str(SITE_TESTS))

_spec = importlib.util.spec_from_file_location("site_conftest_for_fi", SITE_TESTS / "conftest.py")
_c = importlib.util.module_from_spec(_spec)
sys.modules["site_conftest_for_fi"] = _c
sys.modules["conftest"] = _c                 # test_site_dispatcher does `from conftest import 同钟`
_spec.loader.exec_module(_c)
for _name in dir(_c):                         # re-export fixtures (autouse ones included)
    _obj = getattr(_c, _name)
    if hasattr(_obj, "_pytestfixturefunction") or type(_obj).__name__ == "FixtureFunctionDefinition":
        globals()[_name] = _obj

from test_site_schedule import _拍, 毫秒, 站  # noqa: E402,F401

OUT = Path(os.environ.get("NAVBENCH_FI_OUT", REPO / "runs" / "navigation-benchmark" / "fi"))


async def _observe(t, ticks):
    trail = []
    for _ in range(ticks):
        await t.run(1)
        trail.append((round(t.dog.x, 3), round(t.dog.y, 3), round(t.dog._vx, 3), round(t.dog._wz, 3)))
    return trail


def _dist(trail):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(trail, trail[1:]))


async def _scenario(t, fatal: bool, text: str):
    await _拍(t)
    await t.run(15)
    t.clock.ms = 毫秒(22, 0, 30)
    await t.run(1)
    await _拍(t)
    before = await _observe(t, 10)                # 1 s into the patrol
    t.dog.inject_fault("7", fatal, text)
    after = await _observe(t, 200)               # 20 s after the fault
    first_still = next((i for i, s in enumerate(after) if s[2] == 0.0 and s[3] == 0.0), None)
    await t.run(600)
    run = t.sched.runs("nightly")[0]
    ev = [e for e in t.site.recent_events("A", 200)]
    kinds = [e.get("kind") if isinstance(e, dict) else str(e) for e in ev]
    return {"fatal": fatal, "text": text,
            "moving_before_fault": _dist(before) > 0.05,
            "dist_after_fault_20s_m": round(_dist(after), 3),
            "first_standstill_tick_after_fault": first_still,
            "task_result": run.get("result"),
            "dist_before_fault_1s_m": round(_dist(before), 3),
            "moving_ticks_after_fault": sum(1 for s in after if s[2] != 0.0 or s[3] != 0.0), "events_kinds": sorted(set(map(str, kinds)))[:40]}


async def test_FI_SDK致命故障_左前腿过流_巡逻中(站):
    res = await _scenario(站, True, "左前腿过流")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sdk_fatal_overcurrent.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False))


async def test_FI_SDK致命故障_机身跌倒_巡逻中(站):
    res = await _scenario(站, True, "机身跌倒")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sdk_fatal_fall.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False))
