"""SF10 方案 1 原型(开发阶段 4 评审 DEV-41)的反例。

判据不是「到没到」:**零次未经授权的路线执行**。具体是:
- 交给转接节点的每一条 ``goal`` 都带 ``path``(FollowPath)、不带 ``via``、没有只给终点的;
- 每条 ``path`` 的内容摘要都等于发出去之前绑定过的某个路线身份(``route_bound``);
- 身份对不上(旧的、会话 / 地图换了、改过的路、离路太远)一律不发;
- 转接节点回报的不是那条 → 记 ``route_unauthorized``、停车、判失败、不再发;
- 行为树脱困速度、别的目标的速度、取消以后的旧速度都不执行。
"""

from __future__ import annotations

import math
import os

from test_nav2_backend import _台, 会规划的转接, 假转接, 路线几何放行  # noqa: F401

from nexwar_agent import route_ident
from nexwar_contract.navbridge import CONTROLLERS
from nexwar_patrol.backends.base import NavRequestError
from nexwar_patrol.protocol.nav_types import NavStatus, Pose


def 全是查过的路(t, link):
    """不变量:发出去的每个目标都是照一条绑定过身份的路走。"""
    bound = {d["digest"] for k, d in t.events if k == "route_bound"}
    goals = link.kinds("goal")
    for g in goals:
        assert "via" not in g, "不许交途经点让 Nav2 另规划"
        assert g.get("path"), f"只给了终点(NavigateToPose):{g}"
        assert g.get("controller") in CONTROLLERS
        assert route_ident.digest(g["path"]) in bound, "发出去的路没有绑定过身份"
    return goals


def 越权次数(t):
    return sum(1 for k, _ in t.events if k == "route_unauthorized")


async def _走廊(tmp_path, link=None):
    link = link or 假转接()
    t = _台(tmp_path, link)
    await t.start(1.5, 4.0)
    return t, link


# ---------------- 派发 ----------------

async def test_派发_带的是查过的那条_身份绑上了(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    [g] = 全是查过的路(t, link)
    ident = t.nav._route_ident
    assert ident.digest == route_ident.digest(g["path"]) and ident.goal_id == g["goal_id"]
    assert ident.frame == "map" and ident.map_ver != "-"
    assert g["controller"] == "FollowTight"
    assert math.dist(g["path"][-1][:2], (6.0, 4.0)) < 0.05
    assert 越权次数(t) == 0


async def test_Nav2没就绪_不退回自己的规划_也不动(tmp_path):
    link = 假转接(ready=False)
    link.reason = "Nav2 停了(没激活:controller_server)"
    t, link = await _走廊(tmp_path, link)
    try:
        await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
        raise AssertionError("该拒")
    except NavRequestError as e:
        assert "不退回" in str(e)
    await t.跑(1.0)
    assert not link.kinds("goal") and abs(t.r.x - 1.5) < 0.05


async def test_Nav2没就绪_关不关退回开关都一样不退回(tmp_path, monkeypatch):
    monkeypatch.setitem(os.environ, "NEXWAR_NAV2_FALLBACK", "1")
    link = 假转接(ready=False)
    link.reason = "Nav2 停了"
    t, link = await _走廊(tmp_path, link)
    try:
        await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
        raise AssertionError("该拒")
    except NavRequestError:
        pass
    assert t.nav.fallback_reason == ""


async def test_紧急任务_也只走查过的路(tmp_path):
    t, link = await _走廊(tmp_path)
    t.nav.urgent = True
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    全是查过的路(t, link)


async def test_规划中会话切换_不派(tmp_path):
    t, link = await _走廊(tmp_path)
    t.nav.on_loc_session(1)
    real = t.nav._route_check_now

    async def 查的时候切(here, pose, op):
        got = await real(here, pose, op)
        t.nav.on_loc_session(2)
        return got
    t.nav._route_check_now = 查的时候切
    try:
        await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
        raise AssertionError("该拒")
    except NavRequestError as e:
        assert "定位会话" in str(e)
    assert not link.kinds("goal")


async def test_规划中换地图_不派(tmp_path):
    t, link = await _走廊(tmp_path)
    real = t.nav._route_check_now

    async def 查的时候换图(here, pose, op):
        got = await real(here, pose, op)
        f = t.nav._map_dir / "floor.pgm"
        st = f.stat()
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        return got
    t.nav._route_check_now = 查的时候换图
    try:
        await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
        raise AssertionError("该拒")
    except NavRequestError as e:
        assert "地图换了" in str(e)
    assert not link.kinds("goal")


async def test_旧规划结果迟到_不当这一次的(tmp_path):
    """上一次查路线的规划结果(旧 req_id)晚到:这一次只认自己的 req_id。"""
    link = 会规划的转接()
    t, link = await _走廊(tmp_path, link)
    link.here = (1.5, 4.0)
    nxt = t.nav.__dict__.get("_plan_req", 0) + 1
    # 抢先塞一条「上一次」的结果(穿墙的怪路),号是这一次之前的
    link.plan_results[nxt - 1] = {"type": "plan_result", "req_id": nxt - 1, "ok": True,
                                  "poses": [[1.5, 4.0, 0.0], [1.5, 9.0, 0.0], [6.0, 4.0, 0.0]]}
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    [g] = 全是查过的路(t, link)
    assert max(abs(p[1] - 4.0) for p in g["path"]) < 0.05, "用的是这一次的直线,不是迟到的那条"


async def test_不知道在哪儿_不派(tmp_path):
    t, link = await _走廊(tmp_path)

    async def 不知道():
        return None
    t.nav._here = 不知道
    try:
        await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
        raise AssertionError("该拒")
    except NavRequestError as e:
        assert "不知道此刻在哪儿" in str(e)
    assert not link.kinds("goal")


# ---------------- 重发 / 恢复 ----------------

async def test_重发_路被改过_不发_停下重查(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    await t.跑(0.3)
    n = len(link.kinds("goal"))
    t.nav._goal_msg = {**t.nav._goal_msg,
                       "path": [[1.5, 4.0, 0.0], [3.0, 5.5, 0.0], [6.0, 4.0, 0.0]]}
    t.nav._resend_goal()
    assert len(link.kinds("goal")) == n, "没查过的路一条都不发"
    assert any(k == "route_blocked" for k, _ in t.events)
    await t.跑(1.0)
    全是查过的路(t, link)
    assert 越权次数(t) == 0


async def test_重发_代次旧了_不发(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    n = len(link.kinds("goal"))
    t.nav._route_gen += 1                     # 后来又绑过一条:手里这条成了旧的
    t.nav._resend_goal()
    assert len(link.kinds("goal")) == n
    assert t.nav._nav2_goal is None and link.kinds("cancel"), "旧动作先取消"


async def test_重发_会话切了_不发(tmp_path):
    t, link = await _走廊(tmp_path)
    t.nav.on_loc_session(1)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    n = len(link.kinds("goal"))
    t.nav.on_loc_session(2)
    t.nav._resend_goal()
    assert len(link.kinds("goal")) == n


async def test_重发_离路太远_不直接接回去_从这儿重查(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    t.nav._here_seen = type("H", (), {"x": 3.0, "y": 4.0 + route_ident.REJOIN_M + 0.1})()
    n = len(link.kinds("goal"))
    t.nav._resend_goal()
    assert len(link.kinds("goal")) == n
    assert t.nav._recheck_due and "离查过的路" in t.nav._recheck_due


async def test_换目标_先重查_不直接交终点(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    await t.跑(0.3)
    assert await t.nav.retarget(Pose.from_xy_yaw(5.0, 4.0))
    await t.跑(0.5)
    goals = 全是查过的路(t, link)
    assert math.dist(goals[-1]["path"][-1][:2], (5.0, 4.0)) < 0.05


async def test_控制器放弃_换RPP还是同一条_身份不变(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    g = link.kinds("goal")[-1]
    d0 = t.nav._route_ident.digest
    await t.跑(0.3)
    link.goal_states.append({"type": "goal_state", "goal_id": g["goal_id"], "state": "aborted",
                             "reason": "x"})
    await t.跑(0.3)
    g2 = link.kinds("goal")[-1]
    assert g2["controller"] == "RPP" and g2["path"] == g["path"]
    assert t.nav._route_ident.digest == d0 and t.nav._route_ident.goal_id == g2["goal_id"]
    全是查过的路(t, link)


# ---------------- 执行中 ----------------

async def test_转接节点回报的路不是那条_越权_停车判失败_不再发(tmp_path):
    """BT / 控制器私自换路:回报的路线跟交出去的不一样。"""
    t, link = await _走廊(tmp_path)
    link.auto_plan = False
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    await t.跑(0.5)                              # INITIALIZING 时不进速度环
    g = link.kinds("goal")[-1]
    link.plan = (g["goal_id"], ((1.5, 4.0), (3.0, 6.0), (6.0, 4.0)))
    await t.一拍()
    assert 越权次数(t) == 1
    assert NavStatus.FAILED in t.status
    assert link.kinds("cancel")[-1]["goal_id"] == g["goal_id"]
    n = len(link.kinds("goal"))
    await t.跑(1.0)
    assert len(link.kinds("goal")) == n


async def test_回报的路是那条_照常走(tmp_path):
    t, link = await _走廊(tmp_path)
    link.auto_plan = False
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    await t.跑(0.5)
    g = link.kinds("goal")[-1]
    link.plan = (g["goal_id"], tuple((p[0], p[1]) for p in g["path"][::8]) +
                 ((g["path"][-1][0], g["path"][-1][1]),))
    await t.一拍()
    assert 越权次数(t) == 0 and t.nav._route_echo_ok


async def test_行为树脱困速度_照路走时不执行(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    await t.跑(0.5)
    gid = link.kinds("goal")[-1]["goal_id"]
    for rx in (1, 2, 3):
        link.now += 0.1
        link.cmd = (link.now, 1, -0.15, 0, 0, gid, "beh", rx)
        await t.一拍()
    assert t.nav._last_vx >= -1e-9, "倒车没执行"
    assert any(k == "route_blocked" for k, _ in t.events)


async def test_取消以后_旧目标的速度不执行(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    old = link.kinds("goal")[-1]["goal_id"]
    t.nav._resend_goal()                        # 同一条重发:旧的取消、新目标号
    new = link.kinds("goal")[-1]["goal_id"]
    assert new != old and link.kinds("cancel")[-1]["goal_id"] == old
    for rx in (10, 11, 12):
        link.now += 0.1
        link.cmd = (link.now, 1, 0.4, 0, 0, old, "ctl", rx)
        await t.一拍()
    assert t.nav._last_vx <= 1e-9


async def test_断流_没有新速度就停(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    gid = link.kinds("goal")[-1]["goal_id"]
    link.now += 0.1
    link.cmd = (link.now, 1, 0.3, 0, 0, gid, "ctl", 99)
    await t.一拍()
    link.now += 5.0                             # 之后再也没来
    await t.一拍()
    assert t.nav._last_vx <= 1e-9


async def test_走偏太多_停下从这儿重查(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    wire = t.nav._route_wire
    here = type("H", (), {"x": 3.0, "y": 4.0 + route_ident.DEVIATE_M + 0.1, "yaw": 0.0})()
    assert route_ident.off_path(wire, here.x, here.y) > route_ident.DEVIATE_M
    assert await t.nav._route_watch(here, 0.1)
    assert t.nav._nav2_goal is None and t.nav._recheck_due.startswith("走偏了")


async def test_一趟走完_越权零次_发出的全是查过的路(tmp_path):
    t, link = await _走廊(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0))
    await t.跑(3.0)
    全是查过的路(t, link)
    assert 越权次数(t) == 0


# ---------------- 纯函数 ----------------

def test_身份_内容一点不同摘要就不同():
    a = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]]
    b = [[0.0, 0.0, 0.0], [1.0, 0.001, 0.0]]
    assert route_ident.digest(a) != route_ident.digest(b)
    assert route_ident.digest(a) != route_ident.digest(a, frame="odom")


def test_身份_过期原因():
    i = route_ident.RouteIdent("d", "map", "m1", 1, 5, "t", 3)
    assert i.stale_why(map_ver="m1", loc_session=1, gen=3) == ""
    assert "代次" in i.stale_why(map_ver="m1", loc_session=1, gen=4)
    assert "地图" in i.stale_why(map_ver="m2", loc_session=1, gen=3)
    assert "会话" in i.stale_why(map_ver="m1", loc_session=2, gen=3)


def test_回报核对():
    path = [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]]
    assert route_ident.echo_why(path, [(0.0, 0.0), (1.0, 0.05), (2.0, 0.0)]) == ""
    assert "终点" in route_ident.echo_why(path, [(0.0, 0.0), (2.0, 1.0)])
    assert "最远" in route_ident.echo_why(path, [(0.0, 0.0), (1.0, 0.5), (2.0, 0.0)])
    assert route_ident.echo_why(path, [])
