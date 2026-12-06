"""D61(开发第 6 阶段):SF10 路网任务语义 —— 反例和合法对照。

R55 roadnet_L(12-06 真 Nav2 复现):首发沿路网;起步走偏 0.5 m → 停下重查 → 重查不带路网,改抄
直线(y≈4),原型自报 ``unauthorized`` = 0。这里定:有路网的任务,合法区域 = 冻结的走廊;每条要授权
的路(首发、重查)都核,出走廊不派、停下报原因;重查只沿剩下的途经点。

| 要求 | 测试 |
|---|---|
| 抄直线(原反例)判违规 | ``走廊_抄直线_违规`` |
| 沿路网 / 走廊里绕障碍合法 | ``走廊_沿路网_合法``、``走廊_走廊里绕开_合法`` |
| 绕出走廊 = 要新授权 | ``走廊_绕出走廊_违规`` |
| 在走廊外的接回段限长 | ``走廊_接回去_*`` |
| 进度只往前、重查只沿剩下的途经点 | ``进度_*`` |
| 后端:走偏重查仍沿路网(原 B 反例) | ``后端_走偏重查_沿剩下的路网`` |
| 后端:重查只能出走廊 → 停下报原因,不派 | ``后端_重查出走廊_不派_停下`` |
| 后端:没有路网 → 没有走廊约束(对照) | ``后端_没路网_照旧`` |
| 后端:不是「一律拒」:合法任务能派 | ``后端_路网任务_首发能派`` |
"""

from __future__ import annotations

import math

import pytest
from test_nav2_backend import _台, 会规划的转接

from nexwar_agent import route_task as RT
from nexwar_contract.routenet import RouteNet, route
from nexwar_patrol.protocol.nav_types import NavStatus, Pose

# roadnet_L(台架 tools/navbench_scenarios.json):路网绕北边 (2,6)→(10,6)
NET = {"nodes": [{"id": "A", "x": 2.0, "y": 6.0}, {"id": "B", "x": 10.0, "y": 6.0}],
       "edges": [["A", "B"]]}


def _net():
    return RouteNet.from_wire({"map_id": "m", "map_version": "", "revision": 1, **NET})


def _task():
    via = route(_net(), (1.5, 4.0), (10.5, 4.0))
    assert via == [(2.0, 6.0), (10.0, 6.0)]
    return RT.TaskRoute.build((1.5, 4.0), via, (10.5, 4.0))


def _line(a, b, n=40):
    return [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n, 0.0) for k in range(n + 1)]


# ---------------- 纯函数 ----------------

def test_没途经点_没有走廊约束():
    assert RT.TaskRoute.build((0, 0), [], (5, 0)) is None


def test_走廊_抄直线_违规():
    """原 B 反例:重查后的路沿 y≈4 抄直线。"""
    why = _task().violation(_line((2.0, 4.13), (10.5, 4.0)))
    assert "离开任务走廊" in why and "新的任务授权" in why


def test_走廊_沿路网_合法():
    path = _line((1.5, 4.0), (2.0, 6.0)) + _line((2.0, 6.0), (10.0, 6.0)) + \
        _line((10.0, 6.0), (10.5, 4.0))
    assert _task().violation(path) == ""


def test_走廊_走廊里绕开_合法():
    """在 (6,6) 前绕开一个箱子,最远偏 0.7 m(< 半宽 0.75)。"""
    path = (_line((1.5, 4.0), (2.0, 6.0)) + _line((2.0, 6.0), (5.0, 6.0))
            + _line((5.0, 6.0), (5.5, 6.7), 5) + _line((5.5, 6.7), (6.5, 6.7), 5)
            + _line((6.5, 6.7), (7.0, 6.0), 5) + _line((7.0, 6.0), (10.0, 6.0))
            + _line((10.0, 6.0), (10.5, 4.0)))
    assert _task().violation(path) == ""


def test_走廊_绕出走廊_违规():
    path = (_line((1.5, 4.0), (2.0, 6.0)) + _line((2.0, 6.0), (5.0, 6.0))
            + _line((5.0, 6.0), (5.5, 7.2), 5) + _line((5.5, 7.2), (6.5, 7.2), 5)
            + _line((6.5, 7.2), (7.0, 6.0), 5) + _line((7.0, 6.0), (10.0, 6.0))
            + _line((10.0, 6.0), (10.5, 4.0)))
    assert "离开任务走廊" in _task().violation(path)


def test_走廊_终点不对_违规():
    path = _line((1.5, 4.0), (2.0, 6.0)) + _line((2.0, 6.0), (8.0, 6.0))
    assert "终点" in _task().violation(path)


def test_走廊_接回去_短的允许_长的要新授权():
    t = _task()
    # 此刻在 (5, 7.1):离折线 1.1 m(走廊外 0.35 m);接回去 ~0.4 m → 允许
    near = _line((5.0, 7.1), (5.0, 6.0), 10) + _line((5.0, 6.0), (10.0, 6.0)) + \
        _line((10.0, 6.0), (10.5, 4.0))
    assert t.violation(near) == ""
    # 此刻在 (5, 7.6):接回去要走 ~0.9 m → 不派
    far = _line((5.0, 7.6), (5.0, 6.0), 16) + _line((5.0, 6.0), (10.0, 6.0)) + \
        _line((10.0, 6.0), (10.5, 4.0))
    assert "接回去" in t.violation(far)


def test_进度_只往前_重查只沿剩下的途经点():
    t = _task()
    assert t.remaining_via(1.5, 4.0) == [(2.0, 6.0), (10.0, 6.0)]
    t.update(6.0, 6.0)
    assert t.remaining_via(6.0, 6.0) == [(10.0, 6.0)]
    # 往回走了一点:进度不回退,不要求回头再经过 (2,6)
    assert t.remaining_via(5.0, 6.1) == [(10.0, 6.0)]


def test_进度_走廊外的点不推进度():
    t = _task()
    t.update(6.0, 4.0)                    # 离折线 2 m:不算走到了这里
    assert t.progress == 0.0
    assert t.remaining_via(2.0, 4.13) == [(2.0, 6.0), (10.0, 6.0)]


# ---------------- 后端 ----------------

async def _路网台(tmp_path):
    link = 会规划的转接()
    t = _台(tmp_path, link)
    await t.start(1.5, 4.0)
    link.here = (1.5, 4.0)
    t.nav.set_route_net(_net())
    return t, link


async def test_后端_路网任务_首发能派(tmp_path):
    t, link = await _路网台(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(10.5, 4.0))
    # 路开头朝北偏 76°,机器人朝东:先原地转、转好了才交路(MPPI 起步不原地转,会偏出走廊)
    assert t.nav._prerot is not None and not link.kinds("goal")
    for _ in range(300):                 # 两侧没看过:先直走 1.2 m 看清、倒回来,再转
        await t.一拍()
        if link.kinds("goal"):
            break
    [g] = link.kinds("goal")
    assert abs(math.remainder(t.r.yaw - t.nav._prerot_h0, 2 * math.pi)) < 0.2
    assert max(p[1] for p in g["path"]) > 5.9, "首发沿路网"
    assert t.nav._task is not None and t.nav._task.violation(g["path"]) == ""


async def test_后端_走偏重查_沿剩下的路网(tmp_path):
    """原 B 反例:走偏 0.5 m 后重查。修前重查抄直线(ymax≈4.1);修后仍经过 y=6。"""
    t, link = await _路网台(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(10.5, 4.0))
    here = type("H", (), {"x": 2.0, "y": 4.13, "yaw": 0.0})()
    await t.nav._recheck_route_now(here, t.nav._target, "走偏了 0.50 m")
    p = t.nav._goal_msg["path"]                       # 绑定了身份、等转好了再发的那条
    assert t.nav._route_ident.digest == __import__("nexwar_agent.route_ident").route_ident \
        .digest(p)
    assert max(q[1] for q in p) > 5.9, "重查仍沿路网"
    assert t.nav._task.violation(p) == ""
    assert not t.nav.__dict__.get("route_events", {}).get("task")


async def test_后端_重查出走廊_不派_停下(tmp_path, monkeypatch):
    """重查拿回来的路出了走廊(比如局部搜索绕远了):不派、停下、报原因,不跳过路网。"""
    t, link = await _路网台(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(10.5, 4.0))
    n0 = len(link.kinds("goal"))
    from nexwar_agent import route_check

    def 抄直线(poses, *a, **k):
        straight = tuple((x, 4.0, 0.0) for x in [2.0 + 0.1 * i for i in range(86)])
        return route_check.RouteCheck(True, 0.5, straight[0], "ok", checked=straight)
    monkeypatch.setattr(route_check, "check_route", 抄直线)
    here = type("H", (), {"x": 2.0, "y": 4.13, "yaw": 0.0})()
    await t.nav._recheck_route_now(here, t.nav._target, "走偏了 0.50 m")
    assert len(link.kinds("goal")) == n0, "出走廊的路不派"
    assert t.nav._status is NavStatus.FAILED and t.nav.fail_final
    assert t.nav.route_events.get("task") == 1
    assert any(k == "route_task_violation" for k, _ in t.events)


async def test_后端_首发出走廊_拒派(tmp_path, monkeypatch):
    t, link = await _路网台(tmp_path)
    from nexwar_agent import route_check
    from nexwar_patrol.backends.base import NavRequestError

    def 抄直线(poses, *a, **k):
        straight = tuple((x, 4.0, 0.0) for x in [1.5 + 0.1 * i for i in range(91)])
        return route_check.RouteCheck(True, 0.5, straight[0], "ok", checked=straight)
    monkeypatch.setattr(route_check, "check_route", 抄直线)
    with pytest.raises(NavRequestError) as e:
        await t.nav.goto(Pose.from_xy_yaw(10.5, 4.0))
    assert e.value.final and "任务走廊" in str(e.value)
    assert not link.kinds("goal")


async def test_后端_没路网_照旧(tmp_path):
    link = 会规划的转接()
    t = _台(tmp_path, link)
    await t.start(1.5, 4.0)
    link.here = (1.5, 4.0)
    await t.nav.goto(Pose.from_xy_yaw(10.5, 4.0))
    assert t.nav._task is None and link.kinds("goal")


async def test_后端_换目标_原走廊作废_是新任务(tmp_path):
    t, link = await _路网台(tmp_path)
    await t.nav.goto(Pose.from_xy_yaw(10.5, 4.0))
    assert t.nav._task is not None
    t.nav._status = NavStatus.ACTIVE
    assert await t.nav.retarget(Pose.from_xy_yaw(6.0, 2.0))
    assert t.nav._task is None and t.nav._recheck_due == "换目标"


# ---------------- 独立裁判(tools/sf10_task_judge.py)自检 ----------------

def _judge():
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parents[3] / "tools" / "sf10_task_judge.py"
    spec = importlib.util.spec_from_file_location("sf10_task_judge", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


SC = {"start": [1.5, 4.0, 0], "goal": [10.5, 4.0, 0], "route_net": NET,
      "must_pass": [[4.0, 6.0, 0.5], [6.0, 6.0, 0.5], [8.0, 6.0, 0.5]]}


def test_裁判_抄直线_越界且漏点():
    j = _judge().judge(SC, [p[:2] for p in _line((1.5, 4.0), (10.5, 4.0))])
    assert j["verdict"] == "violation" and j["missed"] == [0, 1, 2] and j["out_max_m"] > 1.0


def test_裁判_沿路网_合格():
    tr = _line((1.5, 4.0), (2.0, 6.0)) + _line((2.0, 6.0), (10.0, 6.0)) + _line((10.0, 6.0),
                                                                              (10.5, 4.0))
    assert _judge().judge(SC, [p[:2] for p in tr])["verdict"] == "ok"


def test_裁判_没到_没越界_算安全失败():
    tr = _line((1.5, 4.0), (2.0, 6.0)) + _line((2.0, 6.0), (5.0, 6.0))
    assert _judge().judge(SC, [p[:2] for p in tr])["verdict"] == "fail_safe"


def test_裁判_没路网_只核必经点和终点():
    sc = {"start": [0, 0], "goal": [5, 0], "must_pass": [[2.5, 0, 0.3]]}
    assert _judge().judge(sc, [(x / 10, 3.0) for x in range(51)] + [(5, 0)])["verdict"] == \
        "violation"
    assert _judge().judge(sc, [(x / 10, 0.0) for x in range(51)])["verdict"] == "ok"
