"""D70:成套升级与回滚 —— 站点这一头。

| 情况 | 期望 |
|---|---|
| 狗回滚 / 部分升级停在没有安全联锁的代理(级别 < 4,或没报级别)
  | 自主任务明确拒,原因可诊断;遥控等不受这一条拦 |
| 想登记 3 级的升级包(拿老包回滚) | 站点不登记(回滚绕不过新锁存) |
| 狗比站点新(5 级) | 报「站点太老」,升级包不登记 |
"""
from __future__ import annotations

import pytest
from test_site_dispatcher import (
    target,
    台,  # noqa: F401 - 夹具
)
from test_site_releases import cat, 做包  # noqa: F401 - 夹具

from nexwar_contract.compat import INTERLOCK_LEVEL, agent_verdict
from nexwar_site.dispatcher import DispatchRefused
from nexwar_site.releases import ReleaseCatalogError


def _级别(t, level):
    tasks = t.site.clients["A"].capabilities.tasks
    if level is None:
        tasks.pop("compat", None)
    else:
        tasks["compat"] = {"level": level}


async def test_现在的代理_有联锁_照派(台):  # noqa: F811
    t = 台
    await t.run(3)
    assert t.site.clients["A"].capabilities.tasks["compat"]["level"] == INTERLOCK_LEVEL
    assert "安全联锁" not in t.site.dispatchable("A", "goto")


@pytest.mark.parametrize("level", [3, 2, None])
async def test_回滚到没有联锁的代理_自主任务明确拒_遥控不拦(台, level):  # noqa: F811
    t = 台
    await t.run(3)
    _级别(t, level)
    for kind in ("goto", "patrol"):                  # 仿真狗不报 standoff
        why = t.site.dispatchable("A", kind)
        assert "没有安全联锁" in why and f"兼容级别 {level or 1}" in why, why
    assert "安全联锁" not in t.site.dispatchable("A", "teleop")
    with pytest.raises(DispatchRefused, match="没有安全联锁"):
        await t.send(t.site.goto("A", target(1.0), 0.8, issued_by="alice"))
    assert (await t.dog.odometry()).x == pytest.approx(0.0, abs=1e-6)


def test_拿3级的老包回滚_站点不登记(cat, tmp_path):  # noqa: F811
    with pytest.raises(ReleaseCatalogError, match="过旧"):
        cat.add(做包(tmp_path, "2026-12-01-aaaaa3", compat=3))


def test_级别规矩_3级太老_5级站点太老():
    assert agent_verdict(3) == "agent_too_old"
    assert agent_verdict(INTERLOCK_LEVEL) == "ok"
    assert agent_verdict(INTERLOCK_LEVEL + 1) == "site_too_old"
