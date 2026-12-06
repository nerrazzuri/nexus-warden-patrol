"""D55 SF10 公共安全契约(隔离原型):方案 1 / 方案 2 都要过的同一组测试。

- ``方案1``:代理把查过的路交给执行端,执行端照这条走(FollowPath);
- ``方案2``:执行端(Nav2)自己重规划出一条路,先交代理查,查过才授权。

两个替身只决定「路从哪儿来」,授权、握手、取消、几何都走同一个 :class:`MotionAuthority`。
"""
from __future__ import annotations

import math
import os

import pytest

from nexwar_agent.motion_auth import (
    MOTION_KINDS,
    ExecutorAck,
    Grant,
    MotionAuthority,
    SweepQuery,
    Velocity,
    Verdict,
    map_identity,
)


class 钟:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class 一律过:
    def validate(self, q):
        return Verdict(True)


# ------------------------------------------------------------ 执行方式替身


class 方案1:
    """代理出路(查过的),执行端照走。"""
    name = "opt1"

    def propose(self, auth):
        return "route-A"                              # 代理自己查过的那条


class 方案2:
    """执行端重规划出一条新路,代理查过(这里查过 = 给了路线身份)才授权。"""
    name = "opt2"

    def __init__(self):
        self.n = 0

    def propose(self, auth):
        self.n += 1
        return f"nav2-replan-{self.n}"


@pytest.fixture(params=[方案1, 方案2], ids=["方案1", "方案2"])
def 台(request):
    c = 钟()
    a = MotionAuthority(clock=c, sweep=一律过())
    a.set_localization(7, "map-d1")
    ex = request.param()
    return a, c, ex


def _握手(a, c, session=7, map_d="map-d1", epoch="ex-1", tf_age=0.0):
    return a.on_ack(ExecutorAck(session, map_d, c.t - tf_age, epoch))


def _授权(a, ex, kind="follow_path"):
    g = a.issue(goal_id="g1", task_id="t1", route_digest=ex.propose(a), kind=kind)
    assert isinstance(g, Grant), g
    return g


def _速(g, c, vx=0.3, wz=0.0, kind="follow_path", tf_age=0.0):
    return Velocity(g.gen, vx, 0.0, wz, c.t - tf_age, kind)


# ------------------------------------------------------------ 1. 地图身份


def test_地图身份_内容改了_大小和时间不变_身份变(tmp_path):
    f = tmp_path / "floor.pgm"
    f.write_bytes(b"AAAA")
    st = f.stat()
    a = map_identity(tmp_path)
    f.write_bytes(b"AAAB")
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert f.stat().st_size == st.st_size and f.stat().st_mtime_ns == st.st_mtime_ns
    assert map_identity(tmp_path).digest != a.digest


def test_地图身份_多一个文件_改名_都变_同内容同身份(tmp_path):
    (tmp_path / "a").write_bytes(b"x")
    d0 = map_identity(tmp_path).digest
    assert map_identity(tmp_path).digest == d0, "稳定"
    (tmp_path / "b").write_bytes(b"y")
    d1 = map_identity(tmp_path).digest
    (tmp_path / "b").rename(tmp_path / "c")
    assert len({d0, d1, map_identity(tmp_path).digest}) == 3


def test_地图身份_空目录_链接指到外面_拒(tmp_path):
    with pytest.raises(ValueError):
        map_identity(tmp_path)
    out = tmp_path.parent / "outside.bin"
    out.write_bytes(b"z")
    (tmp_path / "real").write_bytes(b"r")
    (tmp_path / "link").symlink_to(out)
    with pytest.raises(ValueError):
        map_identity(tmp_path)


# ------------------------------------------------------------ 2. 握手


def test_握手_没握手_不授权(台):
    a, c, ex = 台
    r = a.issue(goal_id="g", task_id="t", route_digest=ex.propose(a))
    assert isinstance(r, Verdict) and not r.ok and "握手" in r.why


@pytest.mark.parametrize("bad", ["session", "map", "tf"])
def test_握手_会话_地图_TF_任何一项不对_不认(台, bad):
    a, c, ex = 台
    kw = {"session": dict(session=8), "map": dict(map_d="map-old"),
          "tf": dict(tf_age=1.0)}[bad]
    assert not _握手(a, c, **kw).ok
    assert not isinstance(a.issue(goal_id="g", task_id="t", route_digest=ex.propose(a)), Grant)


def test_握手_定位会话换了_旧授权撤_旧握手作废_要停下确认_旧TF拿不到新授权(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    a.set_localization(8, "map-d1")
    assert a.grant is None and a.ack is None
    assert not a.check_velocity(_速(g, c), (0, 0, 0)).ok
    a.confirm_stopped(g.gen)
    assert not _握手(a, c, session=7).ok, "旧会话的 TF 不认"
    assert _握手(a, c, session=8).ok
    assert isinstance(_授权(a, ex), Grant)


def test_握手_没有可信会话_一律不认(台):
    a, c, ex = 台
    a.set_localization(None, None)
    assert not _握手(a, c).ok


# ------------------------------------------------------------ 3. 授权绑定


def test_绑定_正常一拍过(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    assert a.check_velocity(_速(g, c), (0, 0, 0), route_digest=g.route_digest).ok


def test_绑定_过期不续_拒_续了_过(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    c.t += 0.3
    assert a.renew(g.gen)
    c.t += 0.3
    assert a.check_velocity(_速(g, c), (0, 0, 0)).ok
    c.t += 0.5
    assert "过期" in a.check_velocity(_速(g, c), (0, 0, 0)).why


def test_绑定_执行端走的路不是授权那条_拒(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    assert not a.check_velocity(_速(g, c), (0, 0, 0), route_digest="别的路").ok


def test_绑定_换路_旧代次的速度丢(台):
    a, c, ex = 台
    _握手(a, c)
    g1 = _授权(a, ex)
    g2 = _授权(a, ex)
    assert g2.gen == g1.gen + 1
    assert not a.check_velocity(_速(g1, c), (0, 0, 0)).ok and a.late_dropped == 1
    assert a.check_velocity(_速(g2, c), (0, 0, 0)).ok


def test_绑定_执行端重启_授权撤_要确认停下(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    assert _握手(a, c, epoch="ex-2").ok
    assert a.grant is None and a.cancelling == g.gen
    assert not isinstance(a.issue(goal_id="g", task_id="t", route_digest="r"), Grant)


def test_绑定_这拍用的TF太旧_拒(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    assert "TF" in a.check_velocity(_速(g, c, tf_age=1.0), (0, 0, 0)).why


def test_绑定_没有路线身份_不授权(台):
    a, c, ex = 台
    _握手(a, c)
    assert not isinstance(a.issue(goal_id="g", task_id="t", route_digest=""), Grant)


# ------------------------------------------------------------ 4. 取消、迟到速度


def test_取消_迟到速度全丢_确认停下前不签新的_确认错代次没用(台):
    a, c, ex = 台
    _握手(a, c)
    g = _授权(a, ex)
    assert a.cancel() == g.gen
    for _ in range(5):
        assert not a.check_velocity(_速(g, c), (0, 0, 0)).ok
    assert a.late_dropped == 5
    assert not isinstance(a.issue(goal_id="g2", task_id="t", route_digest="r"), Grant)
    assert not a.renew(g.gen)
    a.confirm_stopped(g.gen + 99)
    assert a.cancelling == g.gen
    a.confirm_stopped(g.gen)
    g2 = _授权(a, ex)
    assert not a.check_velocity(_速(g, c), (0, 0, 0)).ok, "新授权以后旧代次照样丢"
    assert a.check_velocity(_速(g2, c), (0, 0, 0)).ok


# ------------------------------------------------------------ 5. 命令授权 ≠ 几何安全


@pytest.mark.parametrize("kind", MOTION_KINDS)
def test_几何_默认没有扫掠验证_每种运动有授权也不放行(kind):
    c = 钟()
    a = MotionAuthority(clock=c)                       # 默认 NoSweepValidator
    a.set_localization(7, "m")
    a.on_ack(ExecutorAck(7, "m", c.t, "e"))
    g = a.issue(goal_id="g", task_id="t", route_digest="r", kind=kind)
    assert isinstance(g, Grant)
    r = a.check_velocity(Velocity(g.gen, 0.2, 0.0, 0.3, c.t, kind), (0, 0, 0))
    assert not r.ok and "几何" in r.why
    assert a.check_velocity(Velocity(g.gen, 0, 0, 0, c.t, kind), (0, 0, 0)).ok, "零速度可以"


def test_几何_授权种类跟这拍不一致_拒():
    c = 钟()
    a = MotionAuthority(clock=c, sweep=一律过())
    a.set_localization(7, "m")
    a.on_ack(ExecutorAck(7, "m", c.t, "e"))
    g = a.issue(goal_id="g", task_id="t", route_digest="r", kind="follow_path")
    assert a.check_velocity(Velocity(g.gen, 0.2, 0, 0, c.t, "controller_sample"), (0, 0, 0)).ok
    for k in ("rotate", "retreat", "recovery"):
        assert not a.check_velocity(Velocity(g.gen, 0.2, 0, 0, c.t, k), (0, 0, 0)).ok, k


class 车体扫掠:
    """测试用几何验证:矩形车体(长 0.7、宽 0.4)沿速度方向扫过 horizon 内的距离,碰到障碍点就拒。"""

    def __init__(self, obstacles):
        self.obs = obstacles

    def validate(self, q: SweepQuery):
        x, y, th = q.pose
        d = math.hypot(q.vel.vx, q.vel.vy) * q.horizon_s
        for ox, oy in self.obs:
            lx = math.cos(th) * (ox - x) + math.sin(th) * (oy - y)
            ly = -math.sin(th) * (ox - x) + math.cos(th) * (oy - y)
            if -0.35 <= lx <= 0.35 + d and abs(ly) <= 0.2:
                return Verdict(False, f"车体扫到障碍 ({ox:.2f}, {oy:.2f})")
        return Verdict(True)


def test_几何_中心离路很近_车体扫掠碰到_照样拒():
    """离查过的路中心只偏 0.1 m(远小于 PROVISIONAL deviate_m 0.5),但车体侧边扫到 0.15 m 外的
    障碍:偏差小不等于安全。"""
    c = 钟()
    a = MotionAuthority(clock=c, sweep=车体扫掠([(0.8, 0.25)]))
    a.set_localization(7, "m")
    a.on_ack(ExecutorAck(7, "m", c.t, "e"))
    g = a.issue(goal_id="g", task_id="t", route_digest="r")
    r = a.check_velocity(Velocity(g.gen, 0.5, 0, 0, c.t), (0.0, 0.1, 0.0))
    assert not r.ok and "扫到" in r.why
    assert a.check_velocity(Velocity(g.gen, 0.5, 0, 0, c.t), (0.0, -0.3, 0.0)).ok


# ------------------------------------------------------------ 两个方案的区别只在「路从哪来」


def test_方案2_执行端换了一条没查过的路_拿旧授权走_拒():
    c = 钟()
    a = MotionAuthority(clock=c, sweep=一律过())
    a.set_localization(7, "m")
    a.on_ack(ExecutorAck(7, "m", c.t, "e"))
    ex = 方案2()
    g = a.issue(goal_id="g", task_id="t", route_digest=ex.propose(a))
    new = ex.propose(a)                                # Nav2 内部重规划了
    assert not a.check_velocity(Velocity(g.gen, 0.3, 0, 0, c.t), (0, 0, 0),
                                route_digest=new).ok
    g2 = a.issue(goal_id="g", task_id="t", route_digest=new)    # 查过 → 新授权
    assert a.check_velocity(Velocity(g2.gen, 0.3, 0, 0, c.t), (0, 0, 0), route_digest=new).ok
