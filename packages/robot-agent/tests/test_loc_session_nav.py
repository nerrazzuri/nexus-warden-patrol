"""定位实施 P3-I4:定位会话提交事务里导航那一步 —— 旧会话上算的路径 / 速度作废,按新会话重新规划,
新路线就绪之前不动(设计 V0.2.1 §4.2a)。"""

from __future__ import annotations

from test_nav2_backend import _台, 假转接
from test_obstacle_avoid import 台子

from nexwar_patrol.protocol.nav_types import NavStatus, Pose


async def test_规划后端_会话切换_旧路径作废_原地等新路径_规划出来接着走(tmp_path):
    import asyncio
    t = 台子(tmp_path)
    await t.start(1.5, 4.0)
    await t.nav.goto(Pose.from_xy_yaw(8.0, 4.0))
    await t.跑(1.0)
    assert t.nav._last_vx > 0.1, "先走起来"
    old_epoch = t.nav._epoch
    t.nav._replan_out = ("ok", ("旧", "旧"), old_epoch)        # 切换前算好、还没装的
    real, gate = t.nav._plan_from_here, asyncio.Event()

    async def slow(*a, **kw):                                   # 规划要一阵子
        await gate.wait()
        return await real(*a, **kw)
    t.nav._plan_from_here = slow
    t.nav.on_loc_session(7)
    assert t.nav.loc_session == 7 and t.nav._epoch == old_epoch + 1
    assert t.nav._replan_out is None, "切换前算好的结果丢掉"
    assert t.nav._replan is not None, "按新会话重新规划"
    for _ in range(5):
        await t.一拍()
    assert t.nav._last_vx == 0.0, "新路径出来之前原地等"
    gate.set()
    await t.跑(30.0)
    assert NavStatus.SUCCEED in t.status, "新路径装上、走到了"


async def test_规划后端_会话切换时没在走_不规划(tmp_path):
    t = 台子(tmp_path)
    await t.start(1.5, 4.0)
    t.nav.on_loc_session(3)
    assert t.nav._replan is None and t.nav.loc_session == 3


async def test_Nav2_会话切换_切换前收到的速度不认_要切换后的新路线_比它晚到的速度才认(tmp_path,
                                                                    monkeypatch):
    from nexwar_agent.bridges import nav2_nav
    monkeypatch.setattr(nav2_nav, "UTURN_MAX", 0)
    link = 假转接()
    link._rx = 0
    t = _台(tmp_path, link)
    await t.start(1.5, 4.0)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    gid = link.kinds("goal")[-1]["goal_id"]
    link.plan_rx = {gid: 1}

    def cmd(rx, vx=0.4):
        link.now += 0.1
        link._rx = rx
        link.cmd = (link.now, 1, vx, 0.0, 0.0, gid, "ctl", rx)

    for rx in range(2, 12):
        cmd(rx)
        await t.一拍()
    assert t.nav._last_vx > 0.1, "切换前照常走"
    t.nav.on_loc_session(9)
    assert link.cmd is None
    for _ in range(3):                         # 切换前收到的那条又被重读(没有新速度来)
        link.now += 0.1
        link.cmd = (link.now, 1, 0.4, 0.0, 0.0, gid, "ctl", 11)
        await t.一拍()
    assert t.nav._last_vx == 0.0, "切换前收到的速度不认"
    for rx in (12, 13):
        cmd(rx)
        await t.一拍()
    assert t.nav._last_vx == 0.0, "切换后到的速度,但还没有切换后的新路线:不认"
    link._rx = 14
    link.plan, link.plan_last_rx = (gid, ((6.0, 4.0),)), 14       # Nav2 按新坐标重新出的路线
    cmd(15)
    await t.一拍()
    cmd(16)
    await t.一拍()
    assert t.nav._last_vx > 0.1, "新路线之后到的速度照用"


async def test_Nav2_会话切换后_别的目标的新路线不算(tmp_path, monkeypatch):
    from nexwar_agent.bridges import nav2_nav
    monkeypatch.setattr(nav2_nav, "UTURN_MAX", 0)
    link = 假转接()
    link._rx = 5
    t = _台(tmp_path, link)
    await t.start(1.5, 4.0)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    gid = link.kinds("goal")[-1]["goal_id"]
    link.plan_rx = {gid: 1}
    t.nav.on_loc_session(2)
    link.plan, link.plan_last_rx = (gid - 1, ((6.0, 4.0),)), 7      # 上一个目标的
    for rx in (8, 9, 10):
        link.now += 0.1
        link._rx = rx
        link.cmd = (link.now, 1, 0.4, 0.0, 0.0, gid, "ctl", rx)
        await t.一拍()
    assert t.nav._last_vx == 0.0
