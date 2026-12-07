"""D75:执行端重启 / 失联 / 换图 / 会话故障后的任务重新授权(隔离实现;生产不批准自动恢复)。
没有独立新授权时,所有来源的非零命令 = 0。"""
from __future__ import annotations

import pytest
from test_d74_motion_gate import CTX, LIM, Clock, claim

from nexwar_agent import motion_gate as G


def ctx(epoch="e1", **kw):
    base = dict(map_digest="sha256:m1", loc_session=3, exec_epoch=epoch, loc_valid=True,
                tf_age_s=0.05)
    base.update(kw)
    return G.Context(**base)


def running():
    c = Clock()
    g = G.MotionGate(clock=c)
    g.set_context(CTX)
    assert g.issue_task(task_id="T1", route_digest="r1", actions=LIM, ttl_s=2.0, evidence="p1")
    return g, c


def tok(c, *, epoch="e2", nonce="n1", issuer="task_layer", task="T1", route="r1", ttl=5.0,
        **kw):
    base = dict(issuer=issuer, task_id=task, route_digest=route, exec_epoch=epoch,
                map_digest="sha256:m1", loc_session=3, nonce=nonce, expires=c() + ttl,
                reason="exec_restart 可恢复")
    base.update(kw)
    return G.ReauthToken(**base)


def still(g, c, secs=0.6):
    t_end = c.t + secs
    while c.t < t_end:
        g.observe_motion(0.0, 0.0, 0.05)
        c.t += 0.1
    g.observe_motion(0.0, 0.0, 0.05)


def restart(g, c):
    g.set_fault("exec_restart")
    g.set_context(ctx("e2"))


def issue(g, ev="p2", **kw):
    return g.issue_task(task_id=kw.pop("task", "T1"), route_digest=kw.pop("route", "r1"),
                        actions=LIM, ttl_s=2.0, evidence=ev, **kw)


def nonzero_ok(g, c, **kw):
    srcs = [claim(c, s, **kw) for s in ("ctl", "beh")]
    a = g.request_action("retreat", (0, 0, 0))
    if a is not None:
        srcs.append(claim(c, "retreat", action_gen=a.gen, sweep=("rec_safe", True), **kw))
    return sum(g.check(0.2, 0.0, 0.1, cl, (0, 0, 0)).ok for cl in srcs)


def test_重启后_不能自己给自己再签旧任务_所有来源非零为0():
    g, c = running()
    restart(g, c)
    still(g, c)
    assert issue(g) is None
    assert nonzero_ok(g, c) == 0
    assert "T1" in g.needs_reauth


def test_正例_停稳加任务层独立重授权_新代次恢复_有审计():
    g, c = running()
    restart(g, c)
    still(g, c)
    t = issue(g, reauth=tok(c))
    assert t is not None and t.exec_epoch == "e2" and t.gen > 1
    assert nonzero_ok(g, c) == 3
    assert any(e["kind"] == "reauth_accepted" and e["nonce"] == "n1" for e in g.events)


def test_停稳不可信_取消回执或反馈过期都不算():
    g, c = running()
    restart(g, c)
    assert issue(g, reauth=tok(c)) is None                       # 根本没反馈
    for _ in range(8):
        g.observe_motion(0.0, 0.0, 0.9)                           # 反馈太旧
        c.t += 0.1
    assert issue(g, ev="p3", reauth=tok(c, nonce="n2")) is None
    g.observe_motion(0.0, 0.0, 0.05)
    c.t += 0.2
    g.observe_motion(0.3, 0.0, 0.05)                             # 还在动
    c.t += 0.5
    assert issue(g, ev="p4", reauth=tok(c, nonce="n3")) is None


@pytest.mark.parametrize("bad", [
    dict(issuer="executor"), dict(epoch="e1"), dict(route="r-old"), dict(task="T9"),
    dict(ttl=-1.0), dict(map_digest="sha256:m2"), dict(loc_session=2)],
    ids=["签发方不是任务层", "旧代次", "旧路线", "别的任务", "过期", "别的图", "别的会话"])
def test_重授权不对_拒(bad):
    g, c = running()
    restart(g, c)
    still(g, c)
    assert issue(g, reauth=tok(c, **bad)) is None
    assert nonzero_ok(g, c) == 0


def test_重授权不能重放():
    g, c = running()
    restart(g, c)
    still(g, c)
    k = tok(c)
    assert issue(g, reauth=k)
    g.set_fault("exec_restart")
    g.set_context(ctx("e3"))
    still(g, c)
    assert issue(g, ev="p9", reauth=k) is None


def test_旧新代次交错_迟到的旧代次命令丢():
    g, c = running()
    restart(g, c)
    still(g, c)
    assert issue(g, reauth=tok(c))
    v = g.check(0.2, 0.0, 0.0, claim(c, exec_epoch="e1"), (0, 0, 0))
    assert not v.ok and v.code == "stale_epoch"
    assert g.check(0.2, 0.0, 0.0, claim(c, exec_epoch="e2"), (0, 0, 0)).ok


def test_重复重启_每次都要重新停稳加新重授权():
    g, c = running()
    for i, ep in enumerate(("e2", "e3", "e4")):
        g.set_fault("exec_restart")
        g.set_context(ctx(ep))
        assert nonzero_ok(g, c) == 0
        still(g, c)
        assert issue(g, ev=f"q{i}", reauth=tok(c, epoch=ep, nonce=f"n{i}"))


def test_任务已撤_重授权也不签():
    g, c = running()
    restart(g, c)
    g.cancel_task("T1")
    still(g, c)
    assert issue(g, reauth=tok(c)) is None


@pytest.mark.parametrize("cls", ["fatal", "unknown", "runaway"])
def test_致命未知失控_锁存_任务层也绕不过_清锁存也不续旧任务(cls):
    g, c = running()
    g.set_fault(cls)
    still(g, c)
    assert issue(g, reauth=tok(c, epoch="e1")) is None
    g.clear_latch(by_operator="op-1")
    g.set_fault("none")
    assert issue(g, ev="p8", reauth=tok(c, epoch="e1", nonce="n8")) is None   # 旧任务已关
    assert any(e["kind"] == "latch_cleared" for e in g.events)


def test_通信中断不隐式许可():
    g, c = running()
    g.set_fault("comm_loss")
    assert nonzero_ok(g, c) == 0
    still(g, c)
    assert issue(g) is None                                       # 恢复通信也不自动续


def test_缺授权或授权过期时非零都拒():
    g, c = running()
    c.t += 3.0
    assert nonzero_ok(g, c) == 0
