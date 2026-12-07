"""D72:原生消费身份协议 + 接收端核验。合成样例;真包回放见 ``tools/d72_native_check.py``。"""
from __future__ import annotations

import pytest

from nexwar_contract.errors import ContractError
from nexwar_contract.src_ident import (
    InputRef,
    SrcIdent,
    SrcIdentTracker,
    from_superlio,
    parse_superlio,
)


def sl(out_seq, in_seq, *, epoch="E1", hdr=None, start=None, end=None, recv=0, consume=1000,
       consumed=True):
    hdr = hdr if hdr is not None else in_seq * 100_000_000
    start = start if start is not None else hdr
    end = end if end is not None else start + 99_000_000
    c = {"in_seq": in_seq, "hdr_ns": hdr, "recv_mono_ns": recv, "start_ns": start,
         "end_ns": end, "imu_n": 20, "imu_first_ns": start, "imu_last_ns": end, "backlog": 0,
         "consume_mono_ns": consume}
    return {"epoch": epoch, "out_seq": out_seq, "odom_stamp_ns": end, "dropped_old": 0,
            "pub_mono_ns": consume + 10, "consumed": c if consumed else None}


def tr():
    return SrcIdentTracker(mono_ns=lambda: 0)


def test_正常_逐条原生证明_丢帧记缺口不拒():
    t = tr()
    for o, i in ((1, 1), (2, 2), (3, 5)):
        c = t.feed(from_superlio(sl(o, i)))
        assert c.ok and c.proven
    assert t.gaps == 2


def test_这一拍没有新消费_是unknown_不拿最近一帧顶上():
    s = from_superlio(sl(1, 1, consumed=False))
    assert s.kind == "unknown" and s.inputs == ()
    c = tr().feed(s)
    assert c.ok and not c.proven


@pytest.mark.parametrize("seq", [[(1, 1), (1, 2)], [(1, 1), (3, 3), (2, 2)]],
                         ids=["重复", "乱序迟到"])
def test_out_seq_重复乱序迟到_拒(seq):
    t = tr()
    got = [t.feed(from_superlio(sl(o, i))) for o, i in seq]
    assert not got[-1].ok and "不前进" in got[-1].why


def test_冻结_同一输入反复交_没声明复用_拒():
    t = tr()
    t.feed(from_superlio(sl(1, 4)))
    c = t.feed(from_superlio(sl(2, 4)))
    assert not c.ok and "冻结" in c.why


def test_2D_AMCL式_同一帧扫描出两条输出_显式声明复用_放行():
    t = tr()
    a = SrcIdent("A", 1, "native", (InputRef("scan", 7, 10, 20),), 5, "engine_steady", 20)
    b = SrcIdent("A", 2, "native", (InputRef("scan", 7, 10, 20, reuse=True),), 6,
                 "engine_steady", 25)
    assert t.feed(a).proven and t.feed(b).proven


def test_时钟回拨_序号前进时间倒退_拒():
    t = tr()
    t.feed(from_superlio(sl(1, 1, hdr=50_000_000_000)))
    c = t.feed(from_superlio(sl(2, 2, hdr=20_000_000_000)))
    assert not c.ok and "回拨" in c.why


def test_积压_引擎里等太久才处理_拒():
    c = tr().feed(from_superlio(sl(1, 1, recv=0, consume=900_000_000)))
    assert not c.ok and "积压" in c.why


def test_引擎重启_新epoch从1起_旧会话迟到的拒():
    t = tr()
    t.feed(from_superlio(sl(1, 1)))
    t.feed(from_superlio(sl(2, 2)))
    assert t.feed(from_superlio(sl(1, 1, epoch="E2"))).proven
    c = t.feed(from_superlio(sl(3, 3, epoch="E1")))
    assert not c.ok and "epoch" in c.why


def test_推导身份_不当原生证明():
    s = SrcIdent("D", 1, "derived", (InputRef("lidar", 1, 0, 1),), 0, "agent_mono", 1)
    c = tr().feed(s)
    assert c.ok and not c.proven


def test_旧内容换新时间戳_本协议识别不了_要独立证据():
    """序号、时间都是新的 → 协议层面看不出(已知限制,写成测试钉住)。"""
    t = tr()
    t.feed(from_superlio(sl(1, 1)))
    c = t.feed(from_superlio(sl(2, 2)))          # 引擎若把第 1 帧内容盖上第 2 帧的时间,长这样
    assert c.ok and c.proven


@pytest.mark.parametrize("bad", ["{", '{"epoch": "E"}', '{"epoch": "", "out_seq": 1, '
                                 '"odom_stamp_ns": 1, "pub_mono_ns": 1, "consumed": null}'])
def test_格式不对_明确拒(bad):
    with pytest.raises(ContractError):
        parse_superlio(bad)


def test_native_必须写输入():
    with pytest.raises(ContractError):
        SrcIdent("E", 1, "native", (), 0, "engine_steady", 0)
