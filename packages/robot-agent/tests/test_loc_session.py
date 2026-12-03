"""定位会话(epoch)与候选隔离:nav-localization-impl Phase 2(详细设计 V0.2.1 §4.1–§4.5)。

契约:可信只属于已提交的会话;会话编号单调、记盘、永不重用,写不进 / 读不懂就不开新会话;代理起来、
定位器断开重连、定位器报初始化 / 丢了(引擎重启)、重新设位置(发没发出去都算)、换图、严重异常锁存
→ 当前会话作废,之后当候选从头核,核过才提交新会话,中间一律不可信;已作废的重定位请求迟到的帧丢掉。"""

from __future__ import annotations

import json

import pytest
from test_loc_fatal import M2, ODO, M, _现场发散, 台, 断桥, 现场_15_14_04

from nexwar_agent.bridge_localizer import SETTLE_FIXES
from nexwar_contract.locbridge import State


async def _可信(t, x=0.0, y=0.0, yaw=0.0):
    await t.起步(x, y, yaw)
    return t.loc.session


async def _重核(t, x=0.0, y=0.0, yaw=0.0):
    """会话作废之后重新核:有里程 = 接着已验证会话的锚(按里程推过来)自己核过;没里程推不过来,
    要人再给一次位置(Phase 2b)。"""
    if t.odometry:
        t.稳(x, y, yaw)
    else:
        t.稳(x, y, yaw)
        assert not t.ok() and "能核绝对位置的锚" in t.why(), t.why()
        req = await t.人给位置((x, y, yaw))
        t.帧(x, y, yaw, jump=True, reloc_id=req)
        t.稳(x, y, yaw)
    assert t.ok(), t.why()


# ---------------------------------------------------------------- 会话编号


@ODO
async def test_起来时没有会话_核过才提交_编号从1起(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.就绪()
    assert t.loc.session is None
    t.帧(0.0, 0.0)
    assert t.loc.session is None and not t.ok()
    t.稳(0.0, 0.0)
    assert t.loc.session is None and "能核绝对位置的锚" in t.why(), "没有锚:只稳住不算(T01/T04)"
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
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
    await _重核(t)
    assert t.loc.session == 2
    t.loc = t._new("b1")                                 # 代理重启
    await t.就绪()
    assert t.loc.session is None
    await _重核(t)
    assert t.loc.session == 3
    assert json.loads((tmp_path / "loc_anchor.json.session").read_text())["last"] == 3


@ODO
async def test_编号文件读不懂_不开新会话(tmp_path, odometry):
    (tmp_path / "loc_anchor.json.session").write_text("{坏的")
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.就绪()
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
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
    await _重核(t)
    assert t.loc.session > s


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
    await _重核(t)
    assert t.loc.session > s


@ODO
async def test_T04_现场_引擎重启后立刻发散_一帧都不信_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    x0, y0, yaw0 = 现场_15_14_04[0][1:]
    await t.起步(x0, y0, yaw0)
    t.loc.on_state(State(seq=50, state="lost", reason="定位程序卡住,在重启"))
    t.loc.on_state(State(seq=51, state="initializing", reason="等初值"))
    t.loc.on_state(State(seq=52, state="tracking"))
    t.c.t += 49.0
    seen_ok = False
    for _ in _现场发散(t):
        seen_ok |= t.ok()
    assert t.loc.latched and not t.ok()
    assert not seen_ok          # 有里程:交叉校验拦;没里程:推不过来,候选不提交(Phase 2b)


async def test_T04_现场_引擎重启后发散_没里程_锁存之前也一帧都不信(tmp_path):
    """2a 时登记为 xfail(strict);2b 关闭:没里程时可信过的位置推不过来,没有绝对位置证据。"""
    t = 台(tmp_path, odometry=False)
    x0, y0, yaw0 = 现场_15_14_04[0][1:]
    await t.起步(x0, y0, yaw0)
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
    assert t.ok(), t.why()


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
async def test_T03_提交之后_时间戳往回一点的帧当重发丢掉(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    req = await t.人给位置((1.0, 0.0, 0.0))
    t.帧(1.0, 0.0, jump=True, reloc_id=req)
    t.稳(1.0, 0.0)
    s = t.loc.session
    t.帧(0.0, 0.0, stamp=round(t.c.t * 1e9) - 500_000_000)   # 0.4 s 前的(重发、乱序)
    assert t.ok() and t.loc.session == s and not t.loc.latched


@ODO
async def test_T03_时间戳往回跳很多_当钟被拨过_位置跳了照样锁存_不悄悄收下(tmp_path, odometry):
    """往回超过 STAMP_STEP_S 分不清是迟到的旧帧还是钟被拨过:按钟拨过从头算,但跳变照判(收到时刻)。
    同一次连接里真正乱序的旧报文本机桥按序号就丢了(``test_locbridge_server``)。"""
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    req = await t.人给位置((1.0, 0.0, 0.0))
    old = round(t.c.t * 1e9) - 1
    t.帧(1.0, 0.0, jump=True, reloc_id=req)
    t.稳(1.0, 0.0)
    t.帧(-3.0, 0.0, stamp=old)
    assert not t.ok() and t.loc.latched


# ---------------------------------------------------------------- Phase 2b:候选提交


@ODO
async def test_T01_没有锚_机器人在走_定位与里程一致_也不提交(tmp_path, odometry):
    """相对运动一致(R 类)不证明在地图哪里:相似的两处走同样的路,里程都一致。"""
    t = 台(tmp_path, odometry=odometry, map_dir=False)    # 走 30 m:不拿小图的范围卡
    await t.就绪()
    for i in range(300):                                  # 30 s,1 m/s,一路一致
        if odometry:
            t.odom = (0.1 * i, 0.0, 0.0)
        t.帧(-4.0 + 0.1 * i, 0.0)
        assert not t.ok()
    assert t.loc.session is None and "能核绝对位置的锚" in t.why()


async def test_T01_人给A处_定位器锁在3点5米外很像的B处_里程一致_不提交(tmp_path, monkeypatch):
    """Phase 4:B 在人给的先验范围(5 m)之内 —— 原来靠「离给的位置 3 m」挡,现在人给的只是先验,
    靠独立核对:图上 A、B 一样像 → 说不准,不提交(继续消歧 / 请人)。"""
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY",
                        lambda pose: (False, "图上 (-2.0, 0.0) 也一样像:两处说不准,继续消歧"))
    t = 台(tmp_path, odometry=True)
    await t.就绪()
    req = await t.人给位置((-2.0, 0.0, 0.0))
    t.帧(1.5, 0.0, jump=True, reloc_id=req)              # 收敛到了 B
    for _ in range(300):
        t.帧(1.5, 0.0)
        assert not t.ok()
    assert t.loc.session is None and not t.loc.latched
    assert "等独立核对" in t.why() and "两处说不准" in t.why()


async def test_T01_人给A处_定位器锁在先验范围外的B处_里程一致_不提交_不锁存(tmp_path):
    """B 在人给的范围(5 m)之外:候选收敛到范围外 → 按锚核不过、拒候选(不是 FATAL),请重新设位置。"""
    t = 台(tmp_path, odometry=True)
    await t.就绪()
    req = await t.人给位置((-2.0, 0.0, 0.0))
    t.帧(4.0, 0.0, jump=True, reloc_id=req)
    for _ in range(300):
        t.帧(4.0, 0.0)
        assert not t.ok()
    assert t.loc.session is None and "人给的位置差 6.0 m" in t.why() and not t.loc.latched


@ODO
async def test_T05_候选要稳够时间才提交_提交那一刻才可信(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.就绪()
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
    t.稳(0.0, 0.0, n=SETTLE_FIXES + 10)                   # 帧数够了,时间只有 1.5 s
    assert not t.ok() and t.loc.session is None and "还要稳" in t.why() and "门槛暂定" in t.why()
    seen = []
    for _ in range(10):
        t.帧(0.0, 0.0)
        seen.append((t.ok(), t.loc.session))
    assert (False, None) in seen and seen[-1] == (True, 1)
    assert all((ok and s == 1) or (not ok and s is None) for ok, s in seen), "可信和提交同一刻"


@ODO
async def test_T05_候选核不过_一直不提交_一直停(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.就绪()
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
    t.稳(0.0, 0.0, n=4)
    for _ in range(600):                                  # 60 s σ 一直大
        t.帧(0.0, 0.0, sigma=2.0)
        assert not t.ok()
    assert t.loc.session is None


async def test_自动找位置找到的跟定位器一致_当证据_候选接着提交(tmp_path):
    t = 台(tmp_path, odometry=True)
    await t.就绪()
    t.稳(1.0, 2.0, 0.3)
    assert t.loc.session is None and "能核绝对位置的锚" in t.why()
    assert not t.loc.confirm_found((4.0, 2.0, 0.3)), "差 3 m:不算"
    assert t.loc.confirm_found((1.1, 2.0, 0.3))
    t.稳(1.0, 2.0, 0.3)
    assert t.ok() and t.loc.session == 1
    assert not t.loc.confirm_found((1.0, 2.0, 0.3)), "已有会话:不动锚"


async def test_自动找位置_没里程配不上_不当证据(tmp_path):
    t = 台(tmp_path, odometry=False)
    await t.就绪()
    t.稳(1.0, 2.0, 0.3)
    assert not t.loc.confirm_found((1.0, 2.0, 0.3))
    t.稳(1.0, 2.0, 0.3)
    assert not t.ok()


@ODO
async def test_代理重启前留下的锁存_自动重定位不算新一轮_人给位置才算(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await _可信(t)
    t.帧(5.0, 0.0)
    assert t.loc.latched
    t.loc = t._new("b1")                                  # 代理重启:锁存读回
    await t.就绪()
    assert await t.loc.relocalize(M, (0.0, 0.0, 0.0), human=False) == ""
    req = t.link.sent[-1].req
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
    t.稳(0.0, 0.0, n=50)
    assert not t.ok() and t.loc.latched
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
    t.稳(0.0, 0.0)
    assert t.ok() and not t.loc.latched


@ODO
async def test_运行中的锁存_丢定位后自动按最后可信位置重定位_核过可以取代(tmp_path, odometry):
    """不是重启前留下的:恢复可以开候选(§4.2),照样要核过。"""
    t = 台(tmp_path, odometry=odometry)
    await _可信(t)
    t.帧(5.0, 0.0)
    assert await t.loc.relocalize(M, (0.0, 0.0, 0.0), human=False) == ""
    req = t.link.sent[-1].req
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
    t.稳(0.0, 0.0)
    assert t.ok() and not t.loc.latched
