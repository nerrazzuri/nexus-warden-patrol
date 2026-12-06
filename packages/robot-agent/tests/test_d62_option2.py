"""D62(开发第 6 阶段):SF10 方案 2 原型 —— 握手、授权、扫掠、转接节点的候选 / 冻结地图。"""
from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pytest

from nexwar_agent import motion_auth as MA
from nexwar_agent import option2 as O2
from nexwar_contract import navbridge as NB


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _map(tmp_path, name="m"):
    d = tmp_path / name
    d.mkdir()
    (d / "floor.pgm").write_bytes(b"P5 4 4 255\n" + bytes(16))
    (d / "meta.yaml").write_text("resolution: 0.05\n")
    return d


def _walls(blocked_boxes=(), size=200, res=0.05):
    b = np.zeros((size, size), dtype=bool)
    for x0, y0, x1, y1 in blocked_boxes:
        b[int(y0 / res):int(math.ceil(y1 / res)), int(x0 / res):int(math.ceil(x1 / res))] = True
    return b, res, (0.0, 0.0)


def _o2(tmp_path, walls=None, view=None, unknown="front"):
    clk = Clock()
    here = SimpleNamespace(x=3.0, y=5.0, yaw=0.0)
    w = walls if walls is not None else _walls()
    o = O2.Option2(clk, lambda: O2.classifier(w, view, here, (0.0, 0.0, 0.0)), unknown=unknown)
    o.on_map(_map(tmp_path))
    o.on_tick(1000, here, 7)
    return o, clk, here


def _ack(o, **kw):
    m = {"type": "exec_ack", "epoch": "e1", "map_digest": o.map_digest, "session": 7,
         "tf": [3.0, 5.0, 0.0], "tf_ms": 1000}
    m.update(kw)
    return m


# ---------------------------------------------------------------- 契约

def test_契约_exec_ack_和可选字段():
    NB.check({"type": "exec_ack", "epoch": "a", "map_digest": "d", "session": 3,
              "tf": [0.0, 0.0, 0.0], "tf_ms": 5})
    NB.check({"type": "exec_ack", "epoch": "a", "map_digest": "", "session": None, "tf": None,
              "tf_ms": 0})
    with pytest.raises(NB.ContractError):
        NB.check({"type": "exec_ack", "epoch": "a", "map_digest": "d", "session": 3,
                  "tf": [0.0, 0.0], "tf_ms": 5})
    NB.check({"type": "plan", "req_id": 1, "goal": [0.0, 0.0, 0.0], "candidate": True})
    with pytest.raises(NB.ContractError):
        NB.check({"type": "plan", "req_id": 1, "goal": [0.0, 0.0, 0.0], "candidate": 1})
    NB.check({"type": "tick", "t_ms": 1, "odom": [0, 0, 0], "vel": [0, 0, 0], "loc_session": 2})
    assert "exec_ack" in NB.FROM_BRIDGE and "exec_ack" not in NB.FROM_AGENT


# ---------------------------------------------------------------- 冻结地图

def test_转接节点冻结地图_摘要跟代理算的同一个算法_之后换文件不影响(tmp_path):
    from nexwar_localizer.nav2bridge import freeze_map
    d = _map(tmp_path)
    snap = tmp_path / "snap"
    dig = freeze_map(d, snap)
    assert dig == MA.map_identity(d).digest
    (d / "floor.pgm").write_bytes(b"P5 4 4 255\n" + bytes([255]) * 16)    # 算完以后被换
    assert MA.map_identity(snap).digest == dig                             # 用的还是算过的字节
    assert MA.map_identity(d).digest != dig


def test_转接节点冻结地图_空目录_链接出目录_拒(tmp_path):
    from nexwar_localizer.nav2bridge import freeze_map
    e = tmp_path / "e"
    e.mkdir()
    with pytest.raises(ValueError):
        freeze_map(e, tmp_path / "s1")
    d = _map(tmp_path)
    (tmp_path / "out.txt").write_text("x")
    (d / "link").symlink_to(tmp_path / "out.txt")
    with pytest.raises(ValueError):
        freeze_map(d, tmp_path / "s2")


# ---------------------------------------------------------------- 转接节点:候选 / 跟路目标的 /plan

def _bridge():
    from nexwar_localizer.nav2bridge import Nav2Bridge
    b = Nav2Bridge.__new__(Nav2Bridge)
    b._init_goal_book()
    b.sent = []
    b.send = b.sent.append
    b.send_threadsafe = b.sent.append
    return b


def test_转接节点_跟路目标在走时给候选_交规划的目标在走时不给():
    b = _bridge()
    b.goals = {5: object()}
    b.goal_kind[5] = "follow"
    assert b._candidate_ok()
    b.producing["compute_path_to_pose"] = True                    # 规划器在跑
    assert not b._candidate_ok()
    b.producing.clear()
    b.goal_kind[5] = "nav"
    assert not b._candidate_ok()
    b.goal_kind[5] = "follow"
    b.pending[6] = False                                          # 有等收下的
    assert not b._candidate_ok()


def test_转接节点_跟路目标时规划器的输出不当它在走的路():
    b = _bridge()
    b.active_gid = 5
    b.goal_kind[5] = "follow"
    b.opened.add("plan")
    pose = SimpleNamespace(pose=SimpleNamespace(position=SimpleNamespace(x=1.0, y=1.0)))
    b._on_plan(SimpleNamespace(header=None, poses=[pose, pose]))
    assert b.sent == []


# ---------------------------------------------------------------- 握手

def test_握手_都对才过(tmp_path):
    o, _, _ = _o2(tmp_path)
    assert o.on_ack(_ack(o), 1000) == ""
    assert o.auth.ack is not None


@pytest.mark.parametrize("kw,frag", [
    ({"session": 6}, "会话"),
    ({"session": None}, "会话"),
    ({"map_digest": "x" * 64}, "地图摘要"),
    ({"tf": None}, "TF"),
    ({"tf_ms": 999}, "没发过"),
    ({"tf": [3.2, 5.0, 0.0]}, "差"),                    # Nav2 用的位姿不是代理那一刻发的
    ({"tf": [3.0, 5.0, 0.1]}, "差"),
])
def test_握手_不对就不更新(tmp_path, kw, frag):
    o, _, _ = _o2(tmp_path)
    why = o.on_ack(_ack(o, **kw), 1000)
    assert frag in why
    assert o.auth.ack is None


def test_握手_TF_太旧不过(tmp_path):
    o, _, _ = _o2(tmp_path)
    assert "太旧" in o.on_ack(_ack(o), 1000 + int(O2.TF_MAX_AGE_S * 1000) + 50)


# ---------------------------------------------------------------- 授权 + 每拍

def _granted(tmp_path, **kw):
    o, clk, here = _o2(tmp_path, **kw)
    assert o.on_ack(_ack(o), 1000) == ""
    g = o.grant(11, "t", "R1")
    assert isinstance(g, MA.Grant)
    return o, clk, here


def test_没握手不签授权_没授权不放行(tmp_path):
    o, _, _ = _o2(tmp_path)
    assert isinstance(o.grant(11, "t", "R1"), MA.Verdict)
    assert "授权" in o.cmd_why(0.3, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11,
                               route_digest="R1")


def test_有授权_空地放行_别的目标的速度拒(tmp_path):
    o, _, _ = _granted(tmp_path)
    assert o.cmd_why(0.3, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11, route_digest="R1") == ""
    assert "代次" in o.cmd_why(0.3, 0.0, (3.0, 5.0, 0.0), cmd_goal=10, nav_goal=11,
                               route_digest="R1")


def test_路线身份不是授权那条_拒(tmp_path):
    o, _, _ = _granted(tmp_path)
    assert "授权的那条" in o.cmd_why(0.3, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11,
                                     route_digest="R2")


def test_会话变了_授权作废_要确认停下才签新的(tmp_path):
    o, clk, here = _granted(tmp_path)
    o.on_tick(1100, here, 8)
    assert o.auth.grant is None
    assert "代次" in o.cmd_why(0.3, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11,
                               route_digest="R1")
    o.on_ack(_ack(o, session=8, tf_ms=1100), 1100)
    assert isinstance(o.grant(12, "t", "R1"), MA.Verdict)          # 还没确认停下
    o.stopped()
    assert isinstance(o.grant(12, "t", "R1"), MA.Grant)


def test_握手不续_授权过期(tmp_path):
    o, clk, _ = _granted(tmp_path)
    clk.t += O2.TF_MAX_AGE_S + 0.1                     # 回执没再来:不续期
    assert o.cmd_why(0.3, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11, route_digest="R1")


def test_前面有墙_扫掠拒(tmp_path):
    o, _, _ = _granted(tmp_path, walls=_walls([(3.6, 4.0, 3.8, 6.0)]))
    why = o.cmd_why(0.6, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11, route_digest="R1")
    assert "扫到占用" in why
    # 授权的是跟路;倒车不是这一种
    assert "授权的是" in o.cmd_why(-0.2, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11,
                                   route_digest="R1")


def test_实时障碍_看见的挡拒_前方看不见的默认拒_对照开关不拒(tmp_path):
    class View:
        def lookup(self, pts, pose_now):
            unk = [i for i, (u, _v) in enumerate(pts) if u > 0.6]
            return [], unk
    o, _, _ = _granted(tmp_path, view=View())                     # 默认:前方未知算挡
    assert "未知" in o.cmd_why(0.6, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11,
                               route_digest="R1")
    (tmp_path / "g").mkdir()
    og, _, _ = _granted(tmp_path / "g", view=View(), unknown="guard")   # 台架对照开关
    assert og.cmd_why(0.6, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11, route_digest="R1") == ""

    class Seen:
        def lookup(self, pts, pose_now):
            return [i for i, (u, _v) in enumerate(pts) if 0.7 < u < 0.8], []
    (tmp_path / "b").mkdir()
    o2, _, _ = _granted(tmp_path / "b", view=Seen())
    why = o2.cmd_why(0.6, 0.0, (3.0, 5.0, 0.0), cmd_goal=11, nav_goal=11, route_digest="R1")
    assert "扫到占用" in why


def test_没有地图栅格_扫掠不放行(tmp_path):
    clk = Clock()
    o = O2.Option2(clk, lambda: None)
    assert "没有可用的栅格" in o.sweep_why((0.0, 0.0, 0.0), 0.3, 0.0, "agent")
