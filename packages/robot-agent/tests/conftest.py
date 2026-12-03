"""测试共用的夹具。

**运动许可的误差界(定位实施 Phase 3,T22)**:生产只有「未标定」一种来源,签不出生产运动许可 —— 机器人
自主不许动,这是预期。这里的测试大多测的是导航、任务、跟人这些**在许可之上**的行为,所以默认换成一份测试
替身:定位可信时说「已标定、在适用域内」。这只在测试进程里;生产代码里没有能换它的配置。测 T22 本身的
用例(``test_motion_permit.py``)用 ``生产误差界`` 夹具换回生产那一份。"""

from __future__ import annotations

import pytest

from nexwar_agent import motion_permit


class 测试用已标定:
    """测试替身:有有限 σ 就说已标定、在适用域内。"""

    def bound(self, anchor, odom_ok):
        b = motion_permit.Uncalibrated().bound(anchor, odom_ok)
        if b.source == "unknown":
            return b
        return motion_permit.ErrorBound("calibrated", b.position_m, b.yaw_rad, applicable=True)


@pytest.fixture(autouse=True)
def _测试误差界(monkeypatch):
    monkeypatch.setattr(motion_permit, "PRODUCTION_BOUNDS", 测试用已标定())


@pytest.fixture
def 生产误差界(monkeypatch):
    monkeypatch.setattr(motion_permit, "PRODUCTION_BOUNDS", motion_permit.Uncalibrated())
