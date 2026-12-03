"""定位器包测试共用的夹具。

**定位实施 Phase 4**:人给的位置只当先验,代理(``BridgeLocalizer``)提交前要独立核对(生产由代理运行时
拿点云套图核)。这里几条集成测试把真代理的定位源接到定位器上,没有运行时、没有点云:换成测试替身「一律
核过」(``OFFLINE_VERIFY``),测的是核对之外的那些规矩。生产代码里 ``OFFLINE_VERIFY`` 是 ``None``。"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _测试核对(monkeypatch):
    try:
        from nexwar_agent import bridge_localizer
    except ImportError:                                  # 没装代理包:用不着
        return
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", lambda pose: (True, "测试替身"))
