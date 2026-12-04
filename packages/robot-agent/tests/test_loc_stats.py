"""Phase 6 Shadow 统计(P1):许可签 / 不签按原因计时、续签与撤销次数、核对次数与耗时,定时报
``loc_stats`` 事件。只计数,不改判断。"""

from __future__ import annotations

import pytest
from test_relocalize import _goto, _事件
from test_runtime_localizer import _候选不等时间, 台子  # noqa: F401 - 夹具(autouse)跟着用

from nexwar_agent.loc_stats import REPORT_S, LocStats, reason_class


class 钟:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("why,cls", [
    ("定位不可信:没有已提交的会话", "定位不可信"),
    ("控制权不在我方(App 接管)", "控制权不在我方"),
    ("定位恢复后先保持 3 秒(还有 1.2 秒)", "定位恢复后先保持"),
    ("等导航回执:还没切到会话 4", "等导航回执"),
])
def test_原因归类_数字和细节不拆类(why, cls):
    assert reason_class(why) == cls


def test_签与不签按原因计时_撤销次数_定时上报一条():
    c, got = 钟(), []
    s = LocStats(c, emit=lambda k, d: got.append((k, d)))
    for why in ("", "", "控制权不在我方(App)", "控制权不在我方(App)", ""):
        s.permit(why)
        c.t += 1.0
    s.check("renew", "ok", 2.5)
    s.check("verify", "rejected", 0.8)
    snap = s.snapshot()["total"]
    assert snap["permit_signed_s"] == 2.0
    assert snap["permit_withheld_s"] == {"控制权不在我方": 2.0}
    assert snap["permit_renewals"] == 3 and snap["permit_revocations"] == 1
    assert snap["renew"] == {"ok": 1} and snap["renew_time"]["max_s"] == 2.5
    assert snap["verify"] == {"rejected": 1}
    assert got == []
    c.t += REPORT_S
    s.permit("")
    assert [k for k, _ in got] == ["loc_stats"]
    s.permit("")
    w = s.snapshot()["window"]
    assert w["renew"] == {} and w["permit_revocations"] == 0, "报完窗口清零,累计不清"
    assert s.snapshot()["total"]["renew"] == {"ok": 1}


def test_上报出错不影响代理():
    def boom(k, d):
        raise RuntimeError("发件箱满了")
    c = 钟()
    s = LocStats(c, emit=boom)
    c.t += REPORT_S + 1
    s.permit("")                                      # 不抛


@pytest.fixture
async def 台(tmp_path):
    t = await 台子().起(tmp_path)
    yield t
    await t.收()


async def test_端到端_真代理按拍计数_控制权丢了记成不签的原因(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.permit is not None
    t.dog.inject_control_lost()
    await t.拍(5)
    t.rt.loc_stats.report()
    await t.拍(2)
    ev = _事件(t.ears, "loc_stats")
    assert ev, t.ears.by.get("event")
    tot = ev[-1]["total"]
    assert tot["permit_renewals"] > 0 and tot["permit_revocations"] >= 1
    assert any(k.startswith("控制权不在我方") for k in tot["permit_withheld_s"]), tot
