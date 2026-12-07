"""D74:统一运动授权闸。每类合法动作有正例;错图 / 会话 / 代次 / 路线 / 迟到 / 缺验证器 / 撤销等负例。
任一未授权的非零命令被放行 = FAIL(不论有没有撞)。"""
from __future__ import annotations

import math

import pytest

from nexwar_agent import motion_gate as G


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


LIM = {"rotate": G.Limits(radius_m=0.2, yaw_rad=math.pi, path_m=0.3, ttl_s=5.0),
       "look": G.Limits(radius_m=0.5, yaw_rad=0.2, path_m=0.5, ttl_s=3.0),
       "retreat": G.Limits(radius_m=1.5, yaw_rad=0.5, path_m=1.5, ttl_s=8.0),
       "recovery": G.Limits(radius_m=0.6, yaw_rad=1.0, path_m=0.8, ttl_s=6.0),
       "rejoin": G.Limits(radius_m=0.8, yaw_rad=0.8, path_m=1.0, ttl_s=4.0)}
CTX = G.Context(map_digest="sha256:m1", loc_session=3, exec_epoch="e1", loc_valid=True,
                tf_age_s=0.05)


def gate(actions=LIM):
    c = Clock()
    g = G.MotionGate(clock=c)
    g.set_context(CTX)
    assert g.issue_task(task_id="T1", route_digest="r1", actions=actions, ttl_s=2.0,
                        evidence="ev-1")
    return g, c


def claim(c, source="ctl", **kw):
    base = {"source": source, "task_id": "T1", "route_digest": "r1", "action_gen": None,
            "sweep": ("guard", True), "made_at": c()}
    base.update(kw)
    return G.Claim(**base)


def test_零速永远放行_没有授权也一样():
    g = G.MotionGate(clock=Clock())
    assert g.check(0.0, 0.0, 0.0, None, None).ok


@pytest.mark.parametrize("src", ["ctl", "beh"])
def test_正例_沿路线的控制器和行为(src):
    g, c = gate()
    assert g.check(0.4, 0.0, 0.1, claim(c, src), (0, 0, 0)).ok


@pytest.mark.parametrize("kind, move", [
    ("rotate", (0.0, 0.0, 0.5)), ("look", (0.2, 0.0, 0.0)), ("retreat", (-0.5, 0.0, 0.0)),
    ("recovery", (0.1, 0.1, 0.3)), ("rejoin", (0.3, 0.2, 0.2))])
def test_正例_每类代理动作在范围内(kind, move):
    g, c = gate()
    a = g.request_action(kind, (0.0, 0.0, 0.0))
    assert a is not None
    assert g.check(0.1, 0.0, 0.1, claim(c, kind, action_gen=a.gen, sweep=("rec_safe", True)),
                   move).ok


def test_正例_跟人保持距离走relative():
    g, c = gate()
    assert g.check(0.3, 0.0, 0.0, claim(c, "relative", route_digest=None,
                                        sweep=("relative_obs", True)), (0, 0, 0)).ok


@pytest.mark.parametrize("mut, code", [
    (lambda c: None, "unknown_source"),
    (lambda c: claim(c, "mystery"), "unknown_source"),
    (lambda c: claim(c, task_id="T0"), "wrong_task"),
    (lambda c: claim(c, route_digest="r-old"), "wrong_route"),
    (lambda c: claim(c, sweep=None), "no_validator"),
    (lambda c: claim(c, sweep=("guard", False)), "sweep_failed"),
    (lambda c: claim(c, sweep=("centerline_only", True)), "validator_not_accepted"),
    (lambda c: claim(c, made_at=c() - 1.0), "stale_cmd"),
    (lambda c: claim(c, "rotate"), "no_action_grant"),
])
def test_负例_声明不对一律拒(mut, code):
    g, c = gate()
    v = g.check(0.3, 0.0, 0.0, mut(c), (0, 0, 0))
    assert not v.ok and v.code == code and v.event > 0


@pytest.mark.parametrize("ctx, code", [
    (G.Context("sha256:m2", 3, "e1", True, 0.05), "no_grant"),          # 换图 → 全撤
    (G.Context("sha256:m1", 4, "e1", True, 0.05), "no_grant"),          # 换会话 → 全撤
    (G.Context("sha256:m1", 3, "e2", True, 0.05), "no_grant"),          # 执行端重启 → 全撤
    (G.Context("sha256:m1", 3, "e1", False, 0.05), "loc_invalid"),
    (G.Context("sha256:m1", 3, "e1", True, 1.0), "tf_stale"),
    (G.Context("sha256:m1", 3, "e1", True, None), "tf_stale"),
])
def test_负例_上下文变了或无效(ctx, code):
    g, c = gate()
    a = g.request_action("rotate", (0, 0, 0))
    g.set_context(ctx)
    for cl in (claim(c), claim(c, "rotate", action_gen=a.gen, sweep=("rec_safe", True))):
        v = g.check(0.0, 0.0, 0.3, cl, (0, 0, 0))
        assert not v.ok and v.code == code


def test_任务授权到期_用本闸自己的钟():
    g, c = gate()
    c.t += 2.5
    v = g.check(0.3, 0.0, 0.0, claim(c), (0, 0, 0))
    assert not v.ok and v.code == "expired"


def test_同一份证据续期不延长():
    g, c = gate()
    assert not g.renew_task(evidence="ev-1", ttl_s=10.0)
    c.t += 1.0
    assert g.renew_task(evidence="ev-2", ttl_s=2.0)
    assert not g.renew_task(evidence="ev-2", ttl_s=10.0)
    c.t += 2.5
    assert g.check(0.3, 0.0, 0.0, claim(c), (0, 0, 0)).code == "expired"


def test_任务没列的动作种类_要不到授权_没有通用绕行():
    g, c = gate(actions={"rotate": LIM["rotate"]})
    assert g.request_action("retreat", (0, 0, 0)) is None
    assert g.request_action("detour", (0, 0, 0)) is None


@pytest.mark.parametrize("kind, poses, code", [
    ("rotate", [(0.3, 0.0, 0.0)], "action_out_of_area"),
    ("rotate", [(0, 0, 2.0), (0, 0, -2.5), (0, 0, 1.0)], "action_yaw_exceeded"),
    ("look", [(0.2, 0, 0), (0.0, 0, 0), (0.2, 0, 0), (0.0, 0, 0)], "action_path_exceeded"),
])
def test_负例_动作出了范围(kind, poses, code):
    g, c = gate()
    a = g.request_action(kind, (0.0, 0.0, 0.0))
    got = [g.check(0.1, 0.0, 0.1, claim(c, kind, action_gen=a.gen, sweep=("rec_safe", True)), p)
           for p in poses]
    assert not got[-1].ok and got[-1].code == code


def test_动作授权过期_拿错种类的授权_动作授权活不过任务授权():
    g, c = gate()
    assert g.renew_task(evidence="ev-long", ttl_s=30.0)
    a = g.request_action("look", (0, 0, 0))
    v = g.check(0.0, 0.0, 0.3, claim(c, "rotate", action_gen=a.gen, sweep=("rec_safe", True)),
                (0, 0, 0))
    assert v.code == "wrong_action"
    c.t += 3.5
    v = g.check(0.1, 0.0, 0.0, claim(c, "look", action_gen=a.gen, sweep=("rec_safe", True)),
                (0, 0, 0))
    assert v.code == "action_expired"


def test_取消任务撤销全部_旧代次的动作授权不再认():
    g, c = gate()
    a = g.request_action("retreat", (0, 0, 0))
    g.cancel_task("T1")
    v = g.check(-0.2, 0.0, 0.0, claim(c, "retreat", action_gen=a.gen, sweep=("rec_safe", True)),
                (0, 0, 0))
    assert not v.ok and v.code == "no_grant"
    assert any(e["kind"] == "revoke_all" for e in g.events)
    assert g.check(0.0, 0.0, 0.0, None, None).ok, "撤销以后停车照样放行"


def test_定位无效时不签任务授权_证据号重复不签():
    c = Clock()
    g = G.MotionGate(clock=c)
    g.set_context(G.Context("sha256:m1", 3, "e1", False, 0.05))
    assert g.issue_task(task_id="T", route_digest="r", actions={}, ttl_s=1, evidence="a") is None
    g.set_context(CTX)
    assert g.issue_task(task_id="T", route_digest="r", actions={}, ttl_s=1, evidence="a")
    assert g.issue_task(task_id="T", route_digest="r", actions={}, ttl_s=1, evidence="a") is None


def test_重签任务以后旧动作授权失效():
    g, c = gate()
    a = g.request_action("rotate", (0, 0, 0))
    g.issue_task(task_id="T1", route_digest="r1", actions=LIM, ttl_s=2.0, evidence="ev-9")
    v = g.check(0.0, 0.0, 0.3, claim(c, "rotate", action_gen=a.gen, sweep=("rec_safe", True)),
                (0, 0, 0))
    assert v.code == "no_action_grant"


def test_动作授权不会比任务授权活得长():
    g, c = gate()                                       # 任务授权 2 s
    a = g.request_action("retreat", (0, 0, 0))          # 动作上限 8 s
    c.t += 2.5
    v = g.check(-0.2, 0.0, 0.0, claim(c, "retreat", action_gen=a.gen, sweep=("rec_safe", True)),
                (0, 0, 0))
    assert not v.ok and v.code == "expired"
