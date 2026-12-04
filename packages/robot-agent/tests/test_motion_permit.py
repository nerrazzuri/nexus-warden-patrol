"""定位实施 Phase 3 契约测试:运动许可与最终指令仲裁(设计 V0.2.1 §4.2a、§4.3、§6;T10、T17、T22、
I01、I02)。

上半是许可管理、仲裁器本身(假定位源,时钟手拨);下半是真代理 + 仿真狗 + 仿真定位器(本机桥)的端到端。
I01 的真机部分(进程被杀、断网、命令停发、最后一条非零命令滞留时**实测**停车时间与距离)只能在
真机上验收,这里只钉软件那一层:速度命令的有效期在独立执行层(仿真狗 / 旁路进程
``motion/vel_gate.hpp``)到期自停。
"""

from __future__ import annotations

import asyncio
import math

import pytest
from test_relocalize import _goto
from test_runtime_localizer import _候选不等时间, 台子  # noqa: F401 - 夹具(autouse)跟着用

from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent import motion_permit as mp
from nexwar_agent.motion_permit import (
    PERMIT_TTL_S,
    ErrorBound,
    MotionArbiter,
    Permit,
    PermitIssuer,
    Uncalibrated,
)
from nexwar_contract.hal import VelocityCommand

M = ("m", "1")


class 钟:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class 假定位:
    def __init__(self):
        self.why = ""
        self.latched = ""
        self.session: int | None = 1
        self.map_ref = M
        self.sigma_xy = 0.1
        self.sigma_yaw = 0.02
        self.deg = ""

    def why_not(self, odom_ok):
        return self.why

    def degraded(self, odom_ok):
        return self.deg


class 已标定:
    def __init__(self, applicable=True):
        self.applicable = applicable

    def bound(self, anchor, odom_ok):
        return ErrorBound("calibrated", 0.2, 0.05, applicable=self.applicable)


def _台(bounds=None):
    c, a = 钟(), 假定位()
    arb = MotionArbiter(c)
    iss = PermitIssuer(a, arb, c, bounds=bounds if bounds is not None else 已标定(),
                       degraded_mps=0.3)
    arb.switch(1)
    return c, a, arb, iss


def _走(session=1, vx=0.5, origin="nav", wz=0.0, lease=None, age=None):
    return VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=vx, vy=0.0, wz=wz,
                           origin=origin, session=session, lease=lease, obs_age_ms=age)


# ---------------------------------------------------------------- T22:未标定不签生产许可


@pytest.mark.parametrize("bounds,why", [
    (Uncalibrated(), "provisional"),
    (已标定(applicable=False), "适用域"),
])
def test_T22_误差界不是已标定且在适用域内_不签生产许可_自主命令零速(bounds, why):
    c, a, arb, iss = _台(bounds)
    got = iss.tick(True)
    assert why in got and arb.permit is None
    assert arb.check(_走(), M)[0] == "no_permit"


def test_T22_生产默认就是未标定_没有能换的配置():
    """生产代码里误差界来源只有一种;``PermitIssuer`` 不给 bounds 就用它。"""
    assert isinstance(Uncalibrated().bound(假定位(), True), ErrorBound)
    assert Uncalibrated().bound(假定位(), True).source == "provisional"
    a = 假定位()
    a.sigma_xy = math.nan
    assert Uncalibrated().bound(a, True).source == "unknown"
    assert mp.Uncalibrated.bound.__doc__ is None or "calibrated" not in (
        mp.Uncalibrated.bound.__doc__ or "")


def test_T22_生产误差界换回来以后_签不出(生产误差界):
    c, a = 钟(), 假定位()
    arb = MotionArbiter(c)
    arb.switch(1)
    iss = PermitIssuer(a, arb, c)                       # 不给 bounds:生产那一份
    assert "未标定" in iss.tick(True)


# ---------------------------------------------------------------- 默认拒绝、来源


def test_默认拒绝_没标来源的命令按导航算_不带会话不放():
    c, a, arb, iss = _台()
    iss.tick(True)
    plain = VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0)
    assert plain.origin == "nav" and arb.check(plain, M)[0] == "permit_session"
    assert arb.check(_走(), M) == ("", "")


def test_零速永远放行_遥控核租约不要定位许可_跟人要许可():
    c, a, arb, iss = _台()
    assert arb.check(_走(vx=0.0), M) == ("", "")
    arb.teleop_check = lambda lease: "" if lease == "L1" else "租约对不上"
    assert arb.check(_走(origin="teleop", session=None, lease="L1"), M) == ("", "")
    assert arb.check(_走(origin="relative", age=100), M)[0] == "no_permit"
    iss.tick(True)
    assert arb.check(_走(origin="relative", age=100), M) == ("", "")


# ---------------------------------------------------------------- P3-I1、P3-I2(Phase 5)


def test_P3_I2_遥控冒充_没租约_租约不对_运行时没接_都拒():
    c, a, arb, iss = _台()
    assert arb.check(_走(origin="teleop", lease="L1"), M)[0] == "permit_lease", "默认:没接一律不认"
    arb.teleop_check = lambda lease: "" if lease == "L1" else "租约对不上"
    assert arb.check(_走(origin="teleop"), M)[0] == "permit_lease"
    assert arb.check(_走(origin="teleop", lease="L2"), M)[0] == "permit_lease"
    assert arb.check(_走(origin="teleop", lease="L1", vx=0.0), M) == ("", "")


def test_P3_I2_跟人_不带会话_会话不对_观测旧了没报_都拒():
    c, a, arb, iss = _台()
    iss.tick(True)
    assert arb.check(_走(origin="relative", session=None, age=100), M)[0] == "permit_session"
    assert arb.check(_走(origin="relative", session=7, age=100), M)[0] == "permit_session"
    assert arb.check(_走(origin="relative", age=None), M)[0] == "permit_obs"
    assert arb.check(_走(origin="relative", age=mp.RELATIVE_OBS_MAX_MS + 1), M)[0] == "permit_obs"
    assert arb.check(_走(origin="relative", age=mp.RELATIVE_OBS_MAX_MS), M) == ("", "")


def test_P3_I1_许可上限必须是有限正数_转向超了拒_速度不是有限数拒():
    c, a, arb, iss = _台()
    for bad in (math.inf, math.nan, -1.0):
        with pytest.raises(ValueError):
            Permit(kind="navigate", session=1, map_ref=M, seq=1, deadline=c.t + 0.4,
                   max_speed_mps=bad, max_yaw_rate_rps=1.0)
        with pytest.raises(ValueError):
            Permit(kind="navigate", session=1, map_ref=M, seq=1, deadline=c.t + 0.4,
                   max_speed_mps=1.0, max_yaw_rate_rps=bad)
        with pytest.raises(ValueError):
            Permit(kind="navigate", session=1, map_ref=M, seq=1, deadline=c.t + 0.4,
                   max_speed_mps=1.0, max_yaw_rate_rps=1.0, max_reverse_mps=bad)
    # Phase 6(P5-I1):某个方向没空可以是 0(那个方向不许动),全是 0 不签
    Permit(kind="navigate", session=1, map_ref=M, seq=1, deadline=c.t + 0.4,
           max_speed_mps=0.0, max_yaw_rate_rps=1.0)
    with pytest.raises(ValueError):
        Permit(kind="navigate", session=1, map_ref=M, seq=1, deadline=c.t + 0.4,
               max_speed_mps=0.0, max_yaw_rate_rps=0.0, max_reverse_mps=0.0)
    iss.tick(True)
    p = arb.permit
    assert p is not None and math.isfinite(p.max_speed_mps) and math.isfinite(p.max_yaw_rate_rps)
    assert arb.check(_走(wz=p.max_yaw_rate_rps * 1.1), M)[0] == "permit_turn"
    assert arb.check(_走(wz=-p.max_yaw_rate_rps * 1.1), M)[0] == "permit_turn"
    assert arb.check(_走(wz=p.max_yaw_rate_rps * 0.9), M) == ("", "")
    assert arb.check(_走(vx=math.nan), M)[0] == "permit_value"
    assert arb.check(_走(vx=0.0, wz=math.inf), M)[0] == "permit_value"


def test_P3_I1_安全余量参数没标定_不签_原因列出缺哪几个(生产余量):
    c, a, arb, iss = _台()
    why = iss.tick(True)
    assert "安全余量参数没标定" in why and "stop_latency_s" in why and arb.permit is None


# ---------------------------------------------------------------- T10:过期、断流、地图不符


def test_T10_许可没人续_到期零速():
    c, a, arb, iss = _台()
    iss.tick(True)
    assert arb.check(_走(), M) == ("", "")
    c.t += PERMIT_TTL_S + 0.01                          # 健康管理卡住:不再 tick
    assert arb.check(_走(), M)[0] == "permit_expired"


def test_T10_定位断流_当拍撤回许可():
    c, a, arb, iss = _台()
    iss.tick(True)
    a.why = "定位器的位置不新鲜"
    assert "不新鲜" in iss.tick(True)
    assert arb.check(_走(), M)[0] == "no_permit"


def test_T10_地图版本不符_零速():
    c, a, arb, iss = _台()
    iss.tick(True)
    assert arb.check(_走(), ("m", "2"))[0] == "permit_map"
    assert arb.check(_走(), None)[0] == "permit_map"


def test_定位变差_许可限速_超了零速():
    c, a, arb, iss = _台()
    a.deg = "推算中"
    iss.tick(True)
    assert arb.permit.max_speed_mps == pytest.approx(0.3)
    assert arb.check(_走(vx=0.5), M)[0] == "permit_speed"
    assert arb.check(_走(vx=0.3), M) == ("", "")


def test_锁存或没有会话_不签():
    c, a, arb, iss = _台()
    a.latched = "跳了 3 m"
    assert "锁存" in iss.tick(True)
    a.latched, a.session = "", None
    assert "没有已提交的定位会话" in iss.tick(True)


# ------------------------------------------------------------ T17 / I02:卡死、旧指令、时钟、延迟


def test_T17_旧会话的命令积压_新会话不执行():
    c, a, arb, iss = _台()
    iss.tick(True)
    arb.revoke("重新设位置")
    a.session = 2
    arb.switch(2)
    iss.tick(True)
    assert arb.check(_走(session=1), M)[0] == "permit_session"
    assert arb.check(_走(session=2), M) == ("", "")


def test_T17_I02_序号合法但在途延迟已过截止的许可_不收():
    c, a, arb, iss = _台()
    late = Permit(kind="navigate", session=1, map_ref=M, seq=99, deadline=c.t + 0.2,
                  max_speed_mps=1.0, max_yaw_rate_rps=1.0)
    c.t += 0.3                                          # 路上耽搁了 0.3 s
    assert "过期" in arb.accept(late) and arb.permit is None


def test_T17_I02_有效期取源端截止与本地收到加TTL的更早者_不能被延长():
    c, a, arb, iss = _台()
    p = Permit(kind="navigate", session=1, map_ref=M, seq=5, deadline=c.t + 10.0,
               max_speed_mps=1.0, max_yaw_rate_rps=1.0)
    assert arb.accept(p) == ""
    c.t += PERMIT_TTL_S + 0.01
    assert arb.permit is None, "源端给 10 s 也只按本地收到 + TTL 算"


def test_T17_旧序号_重复_乱序的许可不收():
    c, a, arb, iss = _台()
    iss.tick(True)
    n = iss._seq
    old = Permit(kind="navigate", session=1, map_ref=M, seq=n, deadline=c.t + 0.4,
                 max_speed_mps=1.0, max_yaw_rate_rps=1.0)
    assert "不比收过的" in arb.accept(old)


def test_T17_只用单调钟_墙上时间回拨不影响():
    """仲裁器只拿构造时给的单调钟;许可里没有墙上时间(§4.3)。"""
    assert "wall" not in {f for f in Permit.__dataclass_fields__} and "stamp" not in {
        f for f in Permit.__dataclass_fields__}


def test_I02_重启以后不认旧会话的许可():
    c = 钟()
    arb = MotionArbiter(c)                              # 重启:新仲裁器什么都没有
    p = Permit(kind="navigate", session=3, map_ref=M, seq=1, deadline=c.t + 0.4,
               max_speed_mps=1.0, max_yaw_rate_rps=1.0)
    assert "不是仲裁器当前会话" in arb.accept(p)
    arb.switch(4)
    assert "不是仲裁器当前会话" in arb.accept(p)
    assert arb.check(_走(session=3), M)[0] == "no_permit"


# ---------------------------------------------------------------- 独立撤销


def test_撤销直达_那个会话的许可再也不收_不等过期():
    c, a, arb, iss = _台()
    iss.tick(True)
    assert arb.check(_走(), M) == ("", "")
    assert arb.revoke("定位严重异常") is True, "刚才在动:调用方要马上叫停"
    code, why = arb.check(_走(), M)
    assert code == "permit_revoked" and "严重异常" in why
    p = Permit(kind="navigate", session=1, map_ref=M, seq=10 ** 6, deadline=c.t + 0.4,
               max_speed_mps=1.0, max_yaw_rate_rps=1.0)
    assert arb.accept(p)
    with pytest.raises(ValueError):
        arb.switch(1)
    assert "当前会话" in iss.tick(True) or arb.permit is None


def test_没在动时撤销_不用叫停():
    c, a, arb, iss = _台()
    iss.tick(True)
    assert arb.check(_走(vx=0.0), M) == ("", "")
    assert arb.revoke("换图") is False


# ------------------------------------------------------------ 端到端(真代理 + 仿真狗 + 仿真定位器)


@pytest.fixture
async def 台(tmp_path):
    t = await 台子().起(tmp_path)
    yield t
    await t.收()


async def test_T22_端到端_生产误差界_定位可信也不起飞_狗不动(tmp_path, 生产误差界):
    t = await 台子().起(tmp_path)
    try:
        await t.连()
        assert t.rt.parts.nav.anchor.ok(True), "定位是可信的"
        x0, y0 = t.dog.x, t.dog.y
        await t.rt._on_cmd(_goto(2.0, 0.0, "g1", t.c))
        await t.拍(30)
        from test_relocalize import _事件
        failed = _事件(t.ears, "task_failed")
        assert failed and "没有运动许可" in failed[-1]["reason"], t.ears.by.get("event")
        assert "未标定" in failed[-1]["reason"]
        assert math.hypot(t.dog.x - x0, t.dog.y - y0) < 1e-6
    finally:
        await t.收()


async def test_测试误差界下照常走(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(1.0, 0.0, "g1", t.c))
    await t.拍(60)
    assert t.dog.x > 0.5 and t.rt.arbiter.rejected == 0


async def test_走着走着定位严重异常_撤销直达_马上叫停_之后的命令都零速(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.moving and t.dog.x > 0.2
    t.loc.offset = [3.0, 0.0, 0.0]                      # 一帧跳 3 m:FATAL 锁存 → 会话作废 → 撤销
    await t.拍(1)
    assert t.rt.parts.nav.anchor.latched
    # 撤销的原因是最近那次作废的(锁存之后代理又按最后可信的位置请了一次重定位,原因随之更新)
    assert t.rt.arbiter.session is None and t.rt.arbiter.revoked_why
    assert not t.rt.arbiter.moving
    await t.拍(3)
    assert abs(t.dog._vx) < 0.05, "撤销当拍叫停,仿真狗 0.2 s 刹住(不等许可过期)"
    # (之后代理按最后可信的位置自动重定位、新会话核过提交,任务会接着走 —— W29 的老行为;§7.5 的
    #  「恢复后先保持 T_RESUME_HOLD 再由许可决定」没在 Phase 3 做,登记在关闭记录)
    got = await t.rt.hal.set_velocity(VelocityCommand(
        seq=10 ** 6, ttl_ms=300, frame="base", vx=0.5, vy=0.0, wz=0.0,
        origin="nav", session=1))
    assert got.rejected and got.reason.startswith("permit_revoked")


async def test_提交事务_新会话起来以后_旧会话算的命令不执行(台):
    t = 台
    await t.连()
    old = t.rt.parts.nav.anchor.session
    from test_runtime_maps import _cmd
    x, y, yaw = t.loc.truth()
    await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r9", t.c))
    await t.拍(30)
    new = t.rt.parts.nav.anchor.session
    assert new is not None and new > old and t.rt.arbiter.session == new
    assert t.rt.parts.nav.loc_session == new, "导航那一步做过了"
    got = await t.rt.hal.set_velocity(VelocityCommand(
        seq=10 ** 6, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
        session=old))
    assert got.rejected and got.reason.startswith("permit_session")
    got = await t.rt.hal.set_velocity(VelocityCommand(
        seq=10 ** 6 + 1, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
        session=new))
    assert not got.rejected


async def test_提交事务哪一步没做完_不开会话_照旧不可信(台):
    t = 台
    await t.连()

    def boom(n):
        raise RuntimeError("导航取消旧路径没回")
    t.rt.parts.nav.on_loc_session = boom
    from test_runtime_maps import _cmd
    x, y, yaw = t.loc.truth()
    await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r9", t.c))
    await t.拍(30)
    a = t.rt.parts.nav.anchor
    assert a.session is None and not a.ok(True) and "提交没做完" in a.why_not(True)
    assert t.rt.arbiter.permit is None


async def test_T10_端到端_定位器断流_许可撤回_导航命令零速(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(10)
    assert t.rt.arbiter.permit is not None
    t.loc.paused = 10 ** 6                              # 定位器不出位姿了
    await t.拍(20)
    assert t.rt.arbiter.permit is None
    got = await t.rt.hal.set_velocity(VelocityCommand(
        seq=10 ** 6, ttl_ms=300, frame="base", vx=0.3, vy=0.0, wz=0.0, origin="nav",
        session=t.rt.arbiter.session))
    assert got.rejected


async def test_I01_软件层_代理不再发命令_执行层按命令有效期自己停(台):
    """代理进程「卡死 / 被杀」:不再发任何命令。停车靠独立执行层(这里是仿真狗;真机是旁路进程
    ``motion/vel_gate.hpp`` 的 ttl,另有 C++ 测试 ``motion/test_vel_gate.cpp``)。**实测停车时间与距离
    只能真机验收(I01)。**"""
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog._vx > 0.1
    for _ in range(10):                                 # 代理不拍了,只有狗自己在走时间
        t.dog.tick(0.1)
        t.c.ms += 100
        t.c.mono += 0.1
    assert abs(t.dog._vx) < 1e-6, "最后一条命令的有效期(≤ 3 拍)到了,执行层自己停"


# ------------------------------------------------------------ P3-I3:撤销、在途指令、停车回执的竞态

class 慢狗(SimRobot):
    """速度命令可以卡在半路(``gate`` 没放开就不落地);记下落地的先后。``不停`` 为真:问停了没有
    一直说没有(运控没回执)。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.gate: asyncio.Event | None = None
        self.calls: list[tuple[str, float]] = []
        self.不停 = False

    async def set_velocity(self, cmd):
        if self.gate is not None:
            await self.gate.wait()
        self.calls.append(("move", cmd.vx))
        return await super().set_velocity(cmd)

    async def stop(self):
        self.calls.append(("stop", 0.0))
        return await super().stop()

    async def stopped(self):
        if getattr(self, "假停", False):
            return True                                  # 运控说「停着」(在途命令还没落地)
        return False if self.不停 else await super().stopped()


async def test_P3_I3_已过仲裁的指令在途时撤销_停车排在它后面落地_之后的命令一律拒(tmp_path):
    t = await 台子().起(tmp_path, dog=慢狗)
    try:
        await t.连()
        await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
        await t.拍(10)
        assert t.rt.arbiter.moving
        s = t.rt.arbiter.session
        t.dog.gate = asyncio.Event()
        n0 = len(t.dog.calls)
        late = asyncio.get_running_loop().create_task(t.rt.hal.set_velocity(VelocityCommand(
            seq=10 ** 6, ttl_ms=300, frame="base", vx=0.5, vy=0.0, wz=0.0, origin="nav",
            session=s)))
        for _ in range(3):
            await asyncio.sleep(0)                       # 过了仲裁,卡在去运控的半路
        t.rt._loc_revoke("测试:严重异常")
        for _ in range(3):
            await asyncio.sleep(0)
        assert ("stop", 0.0) not in t.dog.calls[n0:], "在途那条还没落地:停车排在它后面等"
        t.dog.gate.set()
        await late
        for _ in range(5):
            await asyncio.sleep(0)
        assert t.dog.calls[n0:] == [("move", 0.5), ("stop", 0.0)], "停车是最后落地的一条"
        got = await t.rt.hal.set_velocity(VelocityCommand(
            seq=10 ** 6 + 1, ttl_ms=300, frame="base", vx=0.5, vy=0.0, wz=0.0, origin="nav",
            session=s))
        assert got.rejected and got.reason.startswith("permit_revoked")
        assert t.dog.calls[-1] == ("stop", 0.0)
        assert t.rt.arbiter.stop_pending and "运控还没确认停下" in t.rt.permits.why_not(True)
        await t.拍(5)
        assert not t.rt.arbiter.stop_pending, "运控确认停下了"
    finally:
        await t.收()


async def test_P3_I3_撤销后运控一直不回执停下_过时限再叫停_一直不签新许可(tmp_path):
    from nexwar_agent.motion_permit import STOP_CONFIRM_S
    t = await 台子().起(tmp_path, dog=慢狗)
    try:
        await t.连()
        await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
        await t.拍(10)
        t.dog.不停 = True
        t.rt._loc_revoke("测试:严重异常")
        await t.拍(1)
        stops = t.dog.calls.count(("stop", 0.0))
        await t.拍(round(STOP_CONFIRM_S * 10) + 5)
        assert t.dog.calls.count(("stop", 0.0)) > stops, "过时限再叫一次停"
        assert t.rt.arbiter.stop_pending and t.rt.arbiter.permit is None
        t.dog.不停 = False
        await t.拍(3)
        assert not t.rt.arbiter.stop_pending
    finally:
        await t.收()


# ------------------------------------------------------------ §7.5 T_RESUME_HOLD(Phase 4)

def test_T_RESUME_HOLD_恢复提交的会话先保持_过了才签_别的会话不受影响():
    c, a, arb, iss = _台()
    iss.hold_after_recovery(1)
    why = iss.tick(True)
    assert "T_RESUME_HOLD" in why and arb.permit is None
    c.t += mp.T_RESUME_HOLD_S - 0.1
    assert "T_RESUME_HOLD" in iss.tick(True)
    c.t += 0.2
    assert iss.tick(True) == "" and arb.permit is not None
    iss.hold_after_recovery(1)
    a.session = 2                                       # 保持只认恢复提交的那个会话
    arb.switch(2)
    assert "T_RESUME_HOLD" not in iss.tick(True)


async def test_T_RESUME_HOLD_端到端_任务中定位严重异常_恢复提交后先保持_过了再接着走(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.moving
    old = t.rt.parts.nav.anchor.session
    t.loc.offset = [3.0, 0.0, 0.0]
    await t.拍(1)
    assert t.rt.parts.nav.anchor.latched
    t.loc.offset = [0.0, 0.0, 0.0]
    committed_at = signed_at = None
    for _ in range(400):
        await t.拍(1)
        s = t.rt.arbiter.session
        if committed_at is None and s is not None and s != old:
            committed_at = t.c.mono
            assert t.rt.arbiter.permit is None and "T_RESUME_HOLD" in t.rt.permits.why
        if committed_at is not None and t.rt.arbiter.permit is not None:
            signed_at = t.c.mono
            break
    assert committed_at is not None, "恢复提交没发生"
    assert signed_at is not None and signed_at - committed_at >= mp.T_RESUME_HOLD_S - 0.11


async def test_P5_I5_叫停还没下发时运控说停着_不算确认_下发后连续停够才算(tmp_path):
    t = await 台子().起(tmp_path, dog=慢狗)
    try:
        await t.连()
        await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
        await t.拍(10)
        s = t.rt.arbiter.session
        t.dog.gate = asyncio.Event()
        late = asyncio.get_running_loop().create_task(t.rt.hal.set_velocity(VelocityCommand(
            seq=10 ** 6, ttl_ms=300, frame="base", vx=0.5, vy=0.0, wz=0.0, origin="nav",
            session=s)))
        for _ in range(3):
            await asyncio.sleep(0)                       # 在途命令卡在半路
        t.rt._loc_revoke("测试:严重异常")
        t.dog.假停 = True                                 # 运控此刻说「停着」
        for _ in range(5):
            t.c.mono += 0.1
            await t.rt._stop_confirm()
        assert t.rt.arbiter.stop_pending, "叫停还没下发:说停着也不算"
        t.dog.gate.set()
        await late
        for _ in range(5):
            await asyncio.sleep(0)
        assert t.rt.arbiter.stop_sent_gen == t.rt.arbiter.stop_gen
        await t.rt._stop_confirm()
        assert t.rt.arbiter.stop_pending, "下发以后头一次说停:还要连续停够"
        t.c.mono += 0.25
        await t.rt._stop_confirm()
        assert not t.rt.arbiter.stop_pending
    finally:
        t.dog.假停 = False
        await t.收()


def test_P5_I5_没有导航回执_不签_回执到了才签():
    c, a, arb, iss = _台()
    st = {"why": "按新会话的位置重新规划中"}
    iss.nav_ack = lambda s, m: st["why"]
    why = iss.tick(True)
    assert "等导航回执" in why and arb.permit is None
    assert "等导航回执" in iss.hold_why(), "暂时不签:导航原地等,不算失败"
    st["why"] = ""
    assert iss.tick(True) == "" and arb.permit is not None

