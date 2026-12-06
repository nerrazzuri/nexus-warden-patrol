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


# ------------------------------------------------------------ 定位实施 Phase 4:候选的独立核对
# 生产拿点云套图核(仿真台子大多没有感知的点云 → 核不了 = 人给的位置永远不提交)。测导航、任务这些
# 许可之上的行为时换成测试替身「一律核过」;测核对本身的用例用 ``生产核对`` 换回生产那一份。

class 测试用一律核过:
    def __init__(self, rt):
        self.rt = rt
        self.asked: list[tuple[float, float, float]] = []

    async def verify(self, pose):
        from nexwar_agent.prior_verify import Verification
        self.asked.append(tuple(pose))
        return Verification(True, "测试替身:一律核过")


@pytest.fixture(autouse=True)
def _测试核对(monkeypatch):
    """运行时那一路(后台核)和定位源单测那一路(``OFFLINE_VERIFY``,没有运行时)都换成一律核过。"""
    from nexwar_agent import bridge_localizer, prior_verify
    monkeypatch.setattr(prior_verify, "PRODUCTION", 测试用一律核过)
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY",
                        lambda pose: (True, "测试替身:一律核过"))


@pytest.fixture
def 生产核对(monkeypatch):
    from nexwar_agent import bridge_localizer, prior_verify
    monkeypatch.setattr(prior_verify, "PRODUCTION", prior_verify.GlobalLocVerifier)
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", None)


@pytest.fixture
def 运行时核对(monkeypatch):
    """只留运行时后台核那一路(测试替身一律核过):测运行时的接线。"""
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", None)


# ------------------------------------------------------------ 定位实施 Phase 5:安全余量参数
# 生产全部未标定(签不出许可)。测许可之上的行为时换成一份「已标定」的测试替身,上限给得宽(不改变原有
# 行为);测余量本身的用例用 ``生产余量`` 换回生产那一份。

def 测试用余量():
    from nexwar_agent.safety_margin import PARAMS, MarginModel, Param
    v = {"swept_half_width_m": 0.3, "heading_lever_m": 0.5, "map_error_m": 0.0,
         "perception_error_m": 0.0, "stop_latency_s": 0.2, "brake_decel_mps2": 2.0,
         "max_speed_mps": 3.0, "max_yaw_rate_rps": 3.0, "front_margin_m": 0.0,
         "yaw_decel_rps2": 3.0}
    assert set(v) == set(PARAMS)
    # require_space=False:测许可之上行为的用例大多没装近场感知(没有空间证据);生产那一份必须有
    # (评审 P5-I1,测余量本身的用例按生产要求测)
    return MarginModel({k: Param(x, True, "测试替身") for k, x in v.items()}, require_space=False)


@pytest.fixture(autouse=True)
def _测试余量(monkeypatch):
    from nexwar_agent import safety_margin
    monkeypatch.setattr(safety_margin, "PRODUCTION_MARGIN", 测试用余量())


@pytest.fixture
def 生产余量(monkeypatch):
    from nexwar_agent import safety_margin
    monkeypatch.setattr(safety_margin, "PRODUCTION_MARGIN",
                        safety_margin.MarginModel({k: safety_margin.Param()
                                                   for k in safety_margin.PARAMS}))



# ---- 测试隔离 T-ISO-1(用户 12-05):集成测试不读宿主机的盘 -------------------------------------
# 台式机根分区到 90% 时,代理起飞前的存储检查(生产判据,正确)拒绝所有任务,站点派单测试成片失败,
# 测的不是代码。这里只把测试里**默认**的盘读数换成「一半已用」;要测盘满的用例自己传 ``disk_usage``,
# 不受影响。生产默认值仍是 ``shutil.disk_usage``(``test_T_ISO_1_生产默认仍读真盘`` 守着)。

def _半满(_path):
    return (10**12, 5 * 10**11, 5 * 10**11)


@pytest.fixture(autouse=True)
def _测试隔离_宿主磁盘(monkeypatch):
    from nexwar_agent import outbox, recording
    for fn in (outbox.Outbox.__init__, recording.Recorder.__init__):
        kw = dict(fn.__kwdefaults__ or {})
        if kw.get("disk_usage") is not None:
            kw["disk_usage"] = _半满
            monkeypatch.setattr(fn, "__kwdefaults__", kw)


@pytest.fixture(autouse=True)
def _测试隔离_故障锁存文件(monkeypatch):
    """SF4 阶段 4:生产上锁存文件不存在 = 锁着(要人确认一次)。测试的 store_dir 都是新建的空目录,
    默认按「没锁」起;生产行为由 test_sf4_latch_persist 显式改回 latch 再测,
    源码默认值由守卫测试核对。"""
    from nexwar_agent import fault_latch
    monkeypatch.setattr(fault_latch, "MISSING_POLICY", "clean")
    # D53:测试里的假定位器大都不带源端采样身份;生产值(True)由 test_d53_* 的守卫测试核对
    from nexwar_agent import motion_permit
    monkeypatch.setattr(motion_permit, "REQUIRE_SRC_PROOF", False)
