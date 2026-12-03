"""定位会话(epoch)与候选隔离:nav-localization-impl Phase 2(详细设计 V0.2.1 §4.1–§4.5)。

契约:可信只属于已提交的会话;会话编号单调、记盘、永不重用,写不进 / 读不懂就不开新会话;代理起来、
定位器断开重连、定位器报初始化 / 丢了(引擎重启)、重新设位置(发没发出去都算)、换图、严重异常锁存
→ 当前会话作废,之后当候选从头核,核过才提交新会话,中间一律不可信;已作废的重定位请求迟到的帧丢掉。"""

from __future__ import annotations

import json

import pytest
from test_loc_fatal import M2, ODO, M, _现场发散, 台, 断桥, 现场_15_14_04

from nexwar_contract.locbridge import State


async def _可信(t):
    await t.就绪()
    t.稳(0.0, 0.0)
    assert t.ok(), t.why()
    return t.loc.session


# ---------------------------------------------------------------- 会话编号


@ODO
async def test_起来时没有会话_核过才提交_编号从1起(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.就绪()
    assert t.loc.session is None
    t.帧(0.0, 0.0)
    assert t.loc.session is None and not t.ok()
    t.稳(0.0, 0.0)
    assert t.loc.session == 1 and t.ok()
    assert t.loc.to_wire(odometry)["session"] == 1


@ODO
async def test_编号记盘_代理重启后接着往上_不重用(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    assert await _可信(t) == 1
    t.loc.on_disconnect()
    t.loc.on_connect()
    await t.loc.prior_task
    t.稳(0.0, 0.0)
    assert t.loc.session == 2
    t.loc = t._new("b1")                                 # 代理重启
    await t.就绪()
    assert t.loc.session is None
    t.稳(0.0, 0.0)
    assert t.loc.session == 3
    assert json.loads((tmp_path / "loc_anchor.json.session").read_text())["last"] == 3


@ODO
async def test_编号文件读不懂_不开新会话(tmp_path, odometry):
    (tmp_path / "loc_anchor.json.session").write_text("{坏的")
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.就绪()
    t.稳(0.0, 0.0, n=50)
    assert t.loc.session is None and not t.ok() and "会话编号" in t.why()


# ---------------------------------------------------------------- T04:重启不默认可信


@ODO
async def test_T04_定位器断开重连_会话作废_重新核过才信_新编号(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    s = await _可信(t)
    t.loc.on_disconnect()
    t.loc.on_connect()
    await t.loc.prior_task
    t.帧(0.0, 0.0)
    assert t.loc.session is None and not t.ok()
    t.稳(0.0, 0.0)
    assert t.ok() and t.loc.session > s


@ODO
@pytest.mark.parametrize("state", ["lost", "initializing"])
async def test_T04_定位器引擎重启_连接没断_会话作废_重新核过才信(tmp_path, odometry, state):
    """现场 12-03 那种:定位器进程还连着,里面的 Super-LIO 重启了(断档 49 s)。"""
    t = 台(tmp_path, odometry=odometry)
    s = await _可信(t)
    t.loc.on_state(State(seq=50, state=state, reason="定位程序卡住,在重启"))
    t.loc.on_state(State(seq=51, state="tracking"))
    assert not t.ok() and t.loc.session is None
    t.帧(0.0, 0.0, dt=49.0, jump=True)
    assert not t.ok()
    t.稳(0.0, 0.0)
    assert t.ok() and t.loc.session > s


@ODO
async def test_T04_现场_引擎重启后立刻发散_一帧都不信_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    t.odom = (0.0, 0.0, 0.0)
    await t.就绪()
    x0, y0, yaw0 = 现场_15_14_04[0][1:]
    t.稳(x0, y0, yaw0)
    assert t.ok()
    t.loc.on_state(State(seq=50, state="lost", reason="定位程序卡住,在重启"))
    t.loc.on_state(State(seq=51, state="initializing", reason="等初值"))
    t.loc.on_state(State(seq=52, state="tracking"))
    t.c.t += 49.0
    seen_ok = False
    for _ in _现场发散(t):
        seen_ok |= t.ok()
    assert t.loc.latched and not t.ok()
    if odometry:
        assert not seen_ok


@pytest.mark.xfail(strict=True, reason="Phase 2b:候选提交要「帧数 + 时间」一起卡、"
                   "要绝对位置证据 —— 没里程时,引擎重启后头 0.5 s 稳住就提交了")
async def test_T04_现场_引擎重启后发散_没里程_锁存之前也一帧都不信(tmp_path):
    t = 台(tmp_path, odometry=False)
    await t.就绪()
    x0, y0, yaw0 = 现场_15_14_04[0][1:]
    t.稳(x0, y0, yaw0)
    t.loc.on_state(State(seq=50, state="lost", reason="定位程序卡住,在重启"))
    t.loc.on_state(State(seq=52, state="tracking"))
    t.c.t += 49.0
    seen_ok = False
    for _ in _现场发散(t):
        seen_ok |= t.ok()
    assert not seen_ok


# ---------------------------------------------------------------- T16:重新初始化先撤销


@ODO
async def test_T16_跟踪中人给位置_发出去之前就不可信(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    seen = []

    class 记桥:
        async def request(self, make, timeout_s):
            seen.append(t.ok())                          # 请求发出那一刻
            return await t.link.request(make, timeout_s)

    t.loc.link = 记桥()
    assert await t.loc.relocalize(M, (1.0, 0.0, 0.0)) == ""
    assert seen == [False] and not t.ok() and t.loc.session is None
    req = t.link.sent[-1].req
    t.帧(1.0, 0.0, jump=True, reloc_id=req)
    t.稳(1.0, 0.0)
    assert t.ok()


@ODO
async def test_T16_定位器没连上_重新设位置没发出去_也作废(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    t.loc.link = 断桥()
    assert (await t.loc.relocalize(M, (1.0, 0.0, 0.0))).startswith("localizer_unavailable")
    assert not t.ok() and t.loc.session is None


@ODO
async def test_T16_换图_会话作废(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    t.loc.on_map(M2, t.dir)
    assert t.loc.session is None


@ODO
async def test_严重异常锁存_会话作废(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    t.帧(5.0, 0.0)
    assert t.loc.session is None and t.loc.latched


# ---------------------------------------------------------------- T03:迟到的旧报文


@ODO
async def test_T03_没成的那次重定位_迟到的帧丢掉_不进状态(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    s = await _可信(t)
    t.loc.link = 断桥()                                   # 这次没成(请求号没发出去)
    await t.loc.relocalize(M, (3.0, 0.0, 0.0))
    t.loc.link = t.link
    req = await t.人给位置((3.0, 0.0, 0.0))              # 这次成了
    req2 = await t.人给位置((0.0, 0.0, 0.0))             # 又换了一次:3 m 那次作废
    assert req2 > req
    t.帧(3.0, 0.0, jump=True, reloc_id=req)              # 旧的那次迟到的帧
    assert t.loc.stale_dropped == 1 and not t.loc.latched
    t.帧(0.0, 0.0, jump=True, reloc_id=req2)
    t.稳(0.0, 0.0)
    assert t.ok() and t.loc.session > s
    t.帧(3.0, 0.0, jump=True, reloc_id=req)              # 提交之后又来一帧旧的
    assert t.loc.stale_dropped == 2 and t.ok()


@ODO
async def test_T03_提交之后_时间戳比提交那一帧还早的帧丢掉(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    req = await t.人给位置((1.0, 0.0, 0.0))
    old = round(t.c.t * 1e9) - 1                          # 请求之前那一刻的(旧会话的)
    t.帧(1.0, 0.0, jump=True, reloc_id=req)
    t.稳(1.0, 0.0)
    s = t.loc.session
    t.帧(0.0, 0.0, stamp=old)                             # 旧会话迟到的一帧
    assert t.ok() and t.loc.session == s and not t.loc.latched
