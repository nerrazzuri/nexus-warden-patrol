"""D77:有界历史自由空间证明 —— 接口契约 + 反例(合成;TTL 等数是测试里自己设的,**不是**提议值)。
任何未证自由的新扫掠放行 = FAIL。全部拒绝不证明方案可用。"""
from __future__ import annotations

from nexwar_agent.free_space import Break, Obs, Policy, Query, S, prove

POL = Policy(ttl_s=2.0, max_pose_sigma_m=0.05)       # 测试用,不是建议
A, B, C = (0, 1), (0, 2), (0, 3)


def obs(oid, t, free=(), occ=(), *, map_="m1", sess=1, sig=0.02, z=(0.0, 0.6), sensor="3d"):
    return Obs(oid, t, frozenset(free), frozenset(occ), map_, sess, sig, z, sensor)


def q(now=10.0, sweep=(A, B), brake=(C,), body=(), cur="o-now", z=(0.05, 0.5)):
    return Query(now, "m1", 1, frozenset(body), frozenset(sweep), frozenset(brake), z, cur)


def test_没有R76策略_一律BLOCKED():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B, C))], [], Policy())
    assert not p.ok and "BLOCKED" in p.why


def test_正例_静止前进_这一帧全看见空():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B, C))], [], POL)
    assert p.ok and set(p.states.values()) == {S.FREE_CURRENT} and p.sources[A] == "o-now"


def test_正例_转向_一部分靠有效历史_来源和到期时刻都说得出():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B)), obs("o-old", 9.0, free=(C,))], [], POL)
    assert p.ok and p.states[C] == S.FREE_HISTORY_VALID and p.sources[C] == "o-old"
    assert p.expires == 11.0


def test_反例_过期():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B)), obs("o-old", 7.0, free=(C,))], [], POL)
    assert not p.ok and p.states[C] == S.EXPIRED and p.reasons[C] == "过期"


def test_反例_没观测到_未知():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B))], [], POL)
    assert not p.ok and p.states[C] == S.UNKNOWN


def test_反例_动态物体进入_观测之后的事件让那几格失效():
    o = [obs("o-now", 10.0, free=(A, B)), obs("o-old", 9.0, free=(C,))]
    p = prove(q(), o, [Break(9.5, "dynamic", frozenset({C}))], POL)
    assert not p.ok and p.states[C] == S.EXPIRED and "dynamic" in p.reasons[C]


def test_反例_有效占用优先于更新的空():
    o = [obs("o-now", 10.0, free=(A, B, C)), obs("o-old", 9.5, occ=(C,))]
    p = prove(q(), o, [], POL)
    assert not p.ok and p.states[C] == S.OCCUPIED


def test_反例_钟回拨_观测时刻在此刻之后():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B)), obs("o-fut", 12.0, free=(C,))], [], POL)
    assert not p.ok and "回拨" in p.reasons[C]


def test_反例_定位跳变_断流_遮挡变化_换会话(tmp_path):
    for br in (Break(9.5, "loc_jump"), Break(9.5, "stream_gap"), Break(9.5, "occlusion_change")):
        p = prove(q(), [obs("o-now", 10.0, free=(A, B)), obs("o-old", 9.0, free=(C,))], [br], POL)
        assert not p.ok and p.states[C] == S.EXPIRED, br
    p = prove(q(), [obs("o-now", 10.0, free=(A, B)), obs("o-old", 9.0, free=(C,), sess=0)], [],
              POL)
    assert not p.ok and "会话" in p.reasons[C]


def test_反例_观测时位姿误差大():
    p = prove(q(), [obs("o-now", 10.0, free=(A, B)), obs("o-old", 9.0, free=(C,), sig=0.2)], [],
              POL)
    assert not p.ok and "位姿误差" in p.reasons[C]


def test_反例_2D扫描只证明那一个平面_不推全高度():
    o = [obs("o-now", 10.0, free=(A, B, C), z=(0.25, 0.25), sensor="2d")]
    p = prove(q(), o, [], POL)
    assert not p.ok and all(s == S.EXPIRED for s in p.states.values())
    assert "2d" in p.reasons[A]


def test_反例_3D视场装得低_上装高度没覆盖():
    o = [obs("o-now", 10.0, free=(A, B, C), z=(0.0, 0.3))]
    assert not prove(q(z=(0.05, 0.5)), o, [], POL).ok


def test_反例_车体此刻占着的地方不自动证明外伸腿的新扫掠():
    body = {(1, 1), (1, 2)}
    p = prove(q(body=body, sweep=(A,), brake=()), [obs("o-now", 10.0, free=body)], [], POL)
    assert not p.ok and p.states[A] == S.UNKNOWN


def test_重复引用同一份历史证据_不延长到期():
    o = [obs("o-now", 10.0, free=(A, B)), obs("o-old", 9.0, free=(C,))]
    p1 = prove(q(now=10.0), o, [], POL)
    o2 = [obs("o-now2", 10.8, free=(A, B)), obs("o-old", 9.0, free=(C,))]
    p2 = prove(q(now=10.8, cur="o-now2"), o2, [], POL)
    assert p1.expires == p2.expires == 11.0
    assert not prove(q(now=11.2, cur="o-now2"), o2, [], POL).ok
