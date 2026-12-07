"""D83:原生消费身份按关联键跟位姿配对、核验(只读 / 隔离)。

合成序列;真包数据见 tools/d83_ident_replay.py。"""
from __future__ import annotations

import pytest

from nexwar_agent.native_ident import IdentBinder, compare_d53
from nexwar_contract.errors import ContractError
from nexwar_contract.identbridge import Ident, parse_ident
from nexwar_contract.src_ident import InputRef, SrcIdent

P = 100_000_000          # 10 Hz,纳秒
T0 = 1_776_401_029_000_000_000


class 钟:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def idt(i: int, *, epoch="E1", out=None, seq=None, reuse=False, kind="native", ms="M1", ls="L1",
        stamp=None, t_first=None, recv_lag_ns=2_000_000) -> Ident:
    s = T0 + i * P if stamp is None else stamp
    tf = (T0 + (i - 1) * P) if t_first is None else t_first
    ins = (InputRef("lidar", seq or (i + 10), tf, tf + P, reuse),) if kind == "native" else ()
    proc = 5_000_000_000 + i * P
    return Ident(SrcIdent(epoch, out or i, kind, ins, proc, "engine_steady", s,
                          proc - recv_lag_ns), s, ms, ls)


def mk() -> tuple[IdentBinder, 钟]:
    c = 钟()
    b = IdentBinder(c)
    b.set_sessions("M1", "L1")
    return b, c


def feed(b, c, n, *, ident_first=False):
    out = []
    for i in range(1, n + 1):
        c.t += 0.1
        if ident_first:
            out += b.on_ident(idt(i))
            c.t += 0.004
            out += b.on_pose(T0 + i * P)
        else:
            out += b.on_pose(T0 + i * P)
            c.t += 0.004
            out += b.on_ident(idt(i))
    return out


# --------------------------------------------------------------------------- 正例


@pytest.mark.parametrize("ident_first", [False, True])
def test_正常原生_一对一_不管谁先到都配上(ident_first):
    b, c = mk()
    out = feed(b, c, 20, ident_first=ident_first)
    assert len(out) == 20 and all(x.proven and x.fresh for x in out)
    st = b.stats()
    assert st["coverage"] == 1.0 and st["codes"] == {"proven": 20}
    assert st["pair_ms_p50_p95_max"][2] == pytest.approx(4.0, abs=0.01)
    assert st["max_fresh_gap_s"] == pytest.approx(0.104, abs=0.01)
    assert b.freshness_why(c.t, 0.3) == ""


def test_合法复用_同一帧扫描出两条_都证明但第二条不刷新鲜度():
    b, c = mk()
    feed(b, c, 3)
    c.t += 0.1
    b.on_pose(T0 + 4 * P)
    r1 = b.on_ident(idt(4, seq=13 + 1))
    c.t += 0.05
    fresh_at = b.last_fresh_at
    b.on_pose(T0 + 4 * P + P // 2)
    r2 = b.on_ident(idt(5, seq=14, reuse=True, stamp=T0 + 4 * P + P // 2,
                        t_first=T0 + 3 * P))
    assert r1[-1].proven and r1[-1].fresh
    assert r2[-1].proven and not r2[-1].fresh                  # 复用:不当新观测
    assert b.last_fresh_at == fresh_at
    c.t += 0.4
    assert "没更新" in b.freshness_why(c.t, 0.3)


# --------------------------------------------------------------------------- 反例


def test_丢身份_丢位姿_等过窗口判缺():
    b, c = mk()
    feed(b, c, 2)
    c.t += 0.1
    b.on_pose(T0 + 3 * P)                                     # 身份丢了
    c.t += 0.1
    b.on_ident(idt(4))                                        # 位姿丢了
    c.t += 0.6
    out = b.expire()
    assert {x.code for x in out} == {"missing_ident", "missing_pose"}
    assert b.stats()["coverage"] == pytest.approx(2 / 3, abs=1e-3)


def test_缺了以后迟到的身份_判迟到不补证明():
    b, c = mk()
    c.t = 1.0
    b.on_pose(T0 + P)
    c.t = 2.0
    b.expire()
    out = b.on_ident(idt(1))
    assert out[-1].code == "late_ident" and not out[-1].proven


def test_重复位姿_重复身份_拒():
    b, c = mk()
    feed(b, c, 2)
    assert b.on_pose(T0 + 2 * P)[-1].code == "dup_pose"
    assert b.on_ident(idt(2))[-1].code == "dup_ident"


def test_乱序_out_seq倒退_拒():
    b, c = mk()
    feed(b, c, 3)
    c.t += 0.1
    b.on_pose(T0 + 9 * P)
    out = b.on_ident(idt(9, out=2, seq=30))
    assert out[-1].code == "out_seq"


def test_积压_输入在引擎里等太久_拒():
    b, c = mk()
    c.t += 0.1
    b.on_pose(T0 + P)
    out = b.on_ident(idt(1, recv_lag_ns=900_000_000))
    assert out[-1].code == "backlog"


def test_引擎重启_新epoch从1起照收_旧epoch迟到的拒():
    b, c = mk()
    feed(b, c, 3)
    c.t += 0.1
    b.on_pose(T0 + 10 * P)
    ok = b.on_ident(idt(10, epoch="E2", out=1, seq=1))
    assert ok[-1].proven
    c.t += 0.1
    b.on_pose(T0 + 11 * P)
    old = b.on_ident(idt(11, epoch="E1", out=4, seq=40))
    assert old[-1].code == "epoch_mid"


def test_旧会话_身份带旧定位会话_拒_换会话时等着的作废():
    b, c = mk()
    c.t += 0.1
    b.on_pose(T0 + P)
    out = b.on_ident(idt(1, ls="L0"))
    assert out[-1].code == "old_session"
    c.t += 0.1
    b.on_pose(T0 + 2 * P)
    b.set_sessions("M2", "L1")                                # 换图
    assert b.results[-1].code == "old_session"
    c.t += 0.1
    b.on_pose(T0 + 3 * P)
    assert b.on_ident(idt(3))[-1].code == "old_session"       # 身份还是旧地图的


def test_伪造新戳_位姿时间戳新_消费的还是旧那一帧_拒():
    b, c = mk()
    feed(b, c, 3)
    c.t += 0.1
    b.on_pose(T0 + 4 * P)
    out = b.on_ident(idt(4, seq=13))                          # 输入序号没前进、没声明复用
    assert out[-1].code == "frozen"


def test_时钟回拨_序号前进时间倒退_拒():
    b, c = mk()
    feed(b, c, 3)
    c.t += 0.1
    b.on_pose(T0 + 4 * P)
    out = b.on_ident(idt(4, t_first=T0 - 50 * P))
    assert out[-1].code == "clock_back"


def test_推导身份_不当原生证明():
    b, c = mk()
    c.t += 0.1
    b.on_pose(T0 + P)
    out = b.on_ident(idt(1, kind="derived"))
    assert out[-1].code == "not_native" and not out[-1].proven
    assert "还没有" in b.freshness_why(c.t, 0.3)


def test_最近一条凑配对_不允许_键差一纳秒也不配():
    b, c = mk()
    c.t += 0.1
    b.on_pose(T0 + P + 1)
    b.on_ident(idt(1))
    c.t += 1.0
    assert {x.code for x in b.expire()} == {"missing_ident", "missing_pose"}


def test_跟D53推导规则并排比():
    b, c = mk()
    out = feed(b, c, 4)
    r = compare_d53(out, {T0 + P: True, T0 + 2 * P: False, T0 + 3 * P: True})
    assert r == {"both": 2, "native_only": 1, "derived_only": 0, "neither": 0,
                 "derived_missing": 1}


# --------------------------------------------------------------------------- 报文


def test_身份报文_往返_未知字段_未知时钟_格式错_都拒():
    m = idt(1)
    assert parse_ident(m.to_wire()) == m
    for mut in (lambda d: d.update(extra=1), lambda d: d.update(clock="wall"),
                lambda d: d.update(inputs=[["lidar", 1, 0, 1]]), lambda d: d.update(kind="x"),
                lambda d: d.update(out_seq=0), lambda d: d.update(t="pose")):
        d = m.to_wire()
        mut(d)
        with pytest.raises(ContractError):
            parse_ident(d)


def test_生产定位桥仍是协议2_带身份侧路的协议3握手会被拒():
    from nexwar_contract import locbridge
    from nexwar_contract.identbridge import PROTO_IDENT

    assert locbridge.PROTO == 2 and PROTO_IDENT == 3
