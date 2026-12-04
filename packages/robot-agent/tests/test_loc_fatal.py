"""定位严重异常(FATAL)的隔离与锁存:nav-localization-impl Phase 1(详细设计 V0.2.1 §3、§4.2、§4.4)。

契约:越出地图范围、同一次连接里不可解释的物理跳变、非有限数 → 这一帧不采用、当前这一轮锁存;之后
连续的帧、小 σ、断开重连、代理重启(同一次开机同一张图)都不解;只有新的一轮重定位核过、稳下来才取代。
合法的重定位(人给的位置在几米外)不算跳变。有里程、没里程(离线回放 S02)都一样。

门槛用的是暂定能力档案 :data:`PROVISIONAL`(未标定);这里的跳变大小是合成的,不是生产门槛。"""

from __future__ import annotations

import asyncio
import math

import pytest

from nexwar_agent.bridge_localizer import (
    PROVISIONAL,
    PROVISIONAL_CANDIDATE,
    SETTLE_FIXES,
    BridgeLocalizer,
    LocalizerUnavailable,
    map_bounds,
)
from nexwar_agent.locbridge import _nonfinite_pose
from nexwar_contract.errors import ContractError
from nexwar_contract.locbridge import Pose, Relocalize, Reply, State, encode, parse

M = ("estate-1", "7")
M2 = ("estate-1", "8")
#: 候选从头稳到能提交要的帧数(0.1 s 一帧):SETTLE_FIXES 帧 + 暂定的 confirm_s(Phase 2b)
N稳 = SETTLE_FIXES + 2 + round(PROVISIONAL_CANDIDATE.confirm_s / 0.1)


class 钟:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class 假桥:
    def __init__(self):
        self.sent = []

    async def request(self, make, timeout_s):
        req = len(self.sent) + 1
        msg = make(req)
        self.sent.append(msg)
        return Reply(req=req, ok=True, reason="")


class 断桥:
    async def request(self, make, timeout_s):
        raise LocalizerUnavailable("定位器未连接")


_seq = [0]


def _图(d, *, w=100, h=80, res=0.1, origin=(-5.0, -4.0)):
    """一张 w×h、res 米一格的空图:范围 x∈[-5, 5],y∈[-4, 4]。"""
    d.mkdir(parents=True, exist_ok=True)
    (d / "floor.yaml").write_text(
        f"image: floor.pgm\nresolution: {res}\norigin: [{origin[0]}, {origin[1]}, 0.0]\n"
        "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n", encoding="utf-8")
    (d / "floor.pgm").write_bytes(f"P5\n{w} {h}\n255\n".encode() + bytes([254]) * (w * h))
    return str(d)


class 台:
    def __init__(self, tmp_path, *, odometry=True, keep=False, boot="b1", map_dir=True):
        self.c = 钟()
        self.link = 假桥()
        self.dir = _图(tmp_path / "map") if map_dir else ""
        self.keep = tmp_path / "loc_anchor.json" if keep else None
        self.odometry = odometry
        self.loc = self._new(boot)
        self.odom = (0.0, 0.0, 0.0)

    def _new(self, boot):
        # 没里程那一份:分层测锁存 / 会话,预算(没里程一律不信)另测(test_bridge_localizer)
        loc = BridgeLocalizer(monotonic=self.c, keep=self.keep, boot_id=boot,
                              odometry=self.odometry, budget=self.odometry)
        loc.link = self.link
        return loc

    async def 就绪(self):
        self.loc.on_map(M, self.dir)
        if self.odometry:
            self.loc.update(self.odom, True)
        self.loc.on_connect()
        await self.loc.prior_task

    def 帧(self, x, y, yaw=0.0, *, dt=0.1, jump=False, reloc_id=None, sigma=0.1, stamp=None):
        """时间往前走 dt,里程原地(机器人没动),来一帧位姿。"""
        self.c.t += dt
        if self.odometry:
            self.loc.update(self.odom, True)
        _seq[0] += 1
        if stamp is None:
            stamp = round(self.c.t * 1e9)
        self.loc.on_pose(Pose(seq=_seq[0], stamp_ns=stamp, map_id=M[0], map_version=M[1],
                              x=x, y=y, yaw=yaw, sigma_xy=sigma, sigma_yaw=0.02,
                              source="scan_match", jump=jump, reloc_id=reloc_id))

    def 稳(self, x, y, yaw=0.0, n=N稳, **kw):
        for _ in range(n):
            self.帧(x, y, yaw, **kw)

    async def 起步(self, x=0.0, y=0.0, yaw=0.0):
        """连上、人在 (x, y, yaw) 设一次位置、稳够、提交会话(Phase 2b:没有锚不提交)。"""
        await self.就绪()
        req = await self.人给位置((x, y, yaw))
        self.帧(x, y, yaw, jump=True, reloc_id=req)
        self.稳(x, y, yaw)
        assert self.ok(), self.why()

    def ok(self):
        return self.loc.ok(self.odometry)

    def why(self):
        return self.loc.why_not(self.odometry)

    async def 人给位置(self, pose):
        assert await self.loc.relocalize(M, pose) == ""
        return [m for m in self.link.sent if isinstance(m, Relocalize)][-1].req


ODO = pytest.mark.parametrize("odometry", [True, False], ids=["有里程", "没里程"])


# ---------------------------------------------------------------- 能力档案是暂定的


def test_暂定能力档案_标明未标定():
    assert PROVISIONAL.calibrated is False


def test_图的范围_从floor_yaml和pgm读(tmp_path):
    assert map_bounds(_图(tmp_path / "m")) == pytest.approx((-5.0, -4.0, 5.0, 4.0))
    assert map_bounds(str(tmp_path / "没有")) is None
    assert map_bounds("") is None


# ---------------------------------------------------------------- T02:单次巨大跳变之后连续输出


@ODO
async def test_T02_同一连接里瞬间跳了_锁存_之后连续小σ的帧也不解(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    assert t.ok(), t.why()
    t.帧(3.0, 0.0)                                      # 0.1 s 跳 3 m
    assert not t.ok() and "已锁存" in t.why() and "门槛暂定" in t.why()
    for _ in range(200):                                # 20 s 连续、σ 很小、一动不动
        t.帧(3.0, 0.0, sigma=0.01)
        assert not t.ok()
    assert "已锁存" in t.why()


@ODO
async def test_T02_跳变那一帧自己标了jump_也锁存(tmp_path, odometry):
    """定位器自己说「跳了」不等于合法:不是重定位提交的那一帧,就按物理跳变算。"""
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(5.0, 0.0, jump=True)
    t.稳(5.0, 0.0, n=50)
    assert not t.ok() and "已锁存" in t.why()


@ODO
async def test_只转了朝向_瞬间转了大半圈_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(0.0, 0.0, 2.5)
    t.稳(0.0, 0.0, 2.5, n=50)
    assert not t.ok() and "朝向" in t.why()


@ODO
async def test_越出地图范围_锁存_回到图里也不解(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(4.0, 0.0)
    for x in (4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 9.5, 10.0, 10.5):
        t.帧(x, 0.0, dt=1.0)                            # 慢慢走(不算跳),走出图外 5 m
    assert not t.ok() and "越出地图范围" in t.why()
    t.稳(4.0, 0.0, n=50, dt=1.0)
    assert not t.ok() and "已锁存" in t.why()


@ODO
async def test_没有图的范围_越界不判_跳变照判(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, map_dir=False)
    await t.起步(400.0, 0.0)
    assert t.ok(), t.why()
    t.帧(450.0, 0.0)
    assert not t.ok()


@ODO
async def test_正常的重新匹配修正_定位器标了jump_0点66米_不算FATAL(tmp_path, odometry):
    """实测正常的修正 0.5–0.67 m(定位器自己报 jump):走原来的稳定期,不锁存。"""
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(0.66, 0.0, jump=True)
    assert "已锁存" not in t.why()


@ODO
async def test_正常走路_1米每秒_不锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(-4.0, 0.0)
    for i in range(1, 60):
        if odometry:
            t.odom = (0.1 * i, 0.0, 0.0)
        t.帧(-4.0 + 0.1 * i, 0.0)
    assert t.ok(), t.why()


@ODO
async def test_时间戳往回拨_不因此放过跳变(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(4.0, 0.0, stamp=1)                            # 钟拨回去了,同一时刻跳 4 m
    assert not t.ok() and "已锁存" in t.why()


# ---------------------------------------------------------------- 锁存不因重连 / 代理重启解开


@ODO
async def test_锁存_断开重连不解(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    t.loc.on_disconnect()
    t.loc.on_connect()
    await t.loc.prior_task
    t.稳(3.0, 0.0, n=50)
    assert not t.ok() and "已锁存" in t.why()


@ODO
async def test_锁存_代理重启_同一次开机同一张图_读回来照样锁(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    assert "已锁存" in t.why()
    t.loc = t._new("b1")                                # 代理重启
    await t.就绪()
    t.稳(3.0, 0.0, n=50)
    assert not t.ok() and "代理重启前" in t.why() and "已锁存" in t.why()


@ODO
async def test_锁存_换了一次开机_不读回(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    t.loc = t._new("b2")
    await t.就绪()
    assert "已锁存" not in t.why()


@ODO
async def test_锁存_换图作废旧的那一轮(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    t.loc.on_map(M2, t.dir)
    assert "已锁存" not in t.why()
    assert not (tmp_path / "loc_anchor.json.fatal").exists()


# ---------------------------------------------------------------- 合法重定位不误判;新一轮取代


@ODO
async def test_人给的位置在8米外_重定位提交那一帧不算跳变_收敛后可信(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(-4.0, 0.0)
    req = await t.人给位置((4.0, 0.0, 0.0))
    t.帧(4.0, 0.0, jump=True, reloc_id=req)
    t.帧(4.3, 0.1)                                      # 收敛期里挪一点
    t.稳(4.3, 0.1)
    assert t.ok(), t.why()


@ODO
async def test_锁存之后_人给位置_新一轮核过稳下来_取代锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry, keep=True)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    assert "已锁存" in t.why()
    req = await t.人给位置((0.0, 0.0, 0.0))
    assert not t.ok()
    t.帧(0.1, 0.0, jump=True, reloc_id=req)
    t.稳(0.1, 0.0)
    assert t.ok(), t.why()
    assert not (tmp_path / "loc_anchor.json.fatal").exists()


@ODO
async def test_锁存之后_人给位置_收敛期跑到给的地方很远_再锁(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req)
    for i in range(1, 40):                              # 原地却越跑越远
        t.帧(0.3 * i * i / 10, 0.0)
    t.稳(4.5, 0.0, n=50)
    assert not t.ok() and "已锁存" in t.why()


@ODO
async def test_锁存时_普通帧不算新一轮_重定位没回帧之前一直锁(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.帧(3.0, 0.0)
    await t.人给位置((0.0, 0.0, 0.0))
    t.稳(0.0, 0.0, n=50)                                # 没带这次重定位的请求号
    assert not t.ok() and "已锁存" in t.why()


# -------------------------------------------- 现场 12-03:重启之后立刻发散,机器人静止


#: 12-03 现场 15:14:04 起 Super-LIO 的输出(瘦身包 ``/nexwar_loc/lio_odom`` 前 60 帧,a26cf729…23d1e):
#: (消息头时间戳 − 第一帧, x, y, yaw),原样;机器人这段一动不动(腿式里程 0.00 m)。只取平面,
#: 坐标系是 Super-LIO 的 world 系 —— 判跳变只看相对位移,跟地图系差一个刚体变换不影响。
现场_15_14_04 = [
    (0.000, -0.567, 0.116, -2.236),
    (0.100, -0.509, 0.116, -2.239),
    (0.200, -0.402, 0.131, -2.247),
    (0.300, -0.286, 0.132, -2.246),
    (0.400, -0.147, 0.128, -2.239),
    (0.500, 0.038, 0.138, -2.231),
    (0.600, 0.241, 0.129, -2.228),
    (0.700, 0.494, 0.120, -2.235),
    (0.800, 0.793, 0.122, -2.240),
    (0.900, 1.127, 0.141, -2.259),
    (1.000, 1.512, 0.140, -2.276),
    (1.100, 1.962, 0.185, -2.286),
    (1.200, 2.459, 0.328, -2.302),
    (1.300, 3.003, 0.469, -2.310),
    (1.400, 3.568, 0.597, -2.320),
    (1.500, 4.192, 0.727, -2.331),
    (1.600, 4.868, 0.888, -2.335),
    (1.700, 5.578, 1.049, -2.345),
    (1.800, 6.320, 1.208, -2.356),
    (1.900, 7.103, 1.376, -2.365),
    (2.000, 7.938, 1.552, -2.383),
    (2.100, 8.831, 1.735, -2.387),
    (2.200, 9.741, 1.944, -2.384),
    (2.300, 10.721, 2.106, -2.380),
    (2.400, 11.720, 2.258, -2.413),
    (2.500, 12.738, 2.484, -2.418),
    (2.600, 13.781, 2.733, -2.414),
    (2.700, 14.880, 3.021, -2.407),
    (2.800, 16.031, 3.311, -2.390),
    (2.900, 17.199, 3.618, -2.410),
    (3.000, 18.429, 3.920, -2.392),
    (3.100, 19.724, 4.238, -2.405),
    (3.200, 21.066, 4.645, -2.412),
    (3.300, 22.455, 5.061, -2.434),
    (3.400, 23.832, 5.463, -2.434),
    (3.500, 25.264, 5.846, -2.438),
    (3.600, 26.726, 6.256, -2.439),
    (3.700, 28.237, 6.665, -2.434),
    (3.800, 29.778, 7.086, -2.437),
    (3.900, 31.346, 7.563, -2.438),
    (4.000, 32.964, 8.105, -2.492),
    (4.100, 34.556, 8.606, -2.503),
    (4.200, 36.188, 9.160, -2.508),
    (4.300, 37.859, 9.756, -2.521),
    (4.400, 39.539, 10.359, -2.537),
    (4.500, 41.230, 10.986, -2.542),
    (4.600, 42.946, 11.595, -2.564),
    (4.700, 44.698, 12.310, -2.574),
    (4.800, 46.509, 12.906, -2.590),
    (4.900, 48.296, 13.654, -2.593),
    (5.000, 50.086, 14.488, -2.576),
    (5.100, 51.927, 15.314, -2.567),
    (5.200, 53.773, 16.180, -2.615),
    (5.300, 55.636, 17.095, -2.603),
    (5.400, 57.531, 18.044, -2.604),
    (5.500, 59.378, 18.979, -2.537),
    (5.600, 61.290, 19.999, -2.541),
    (5.700, 63.218, 21.060, -2.544),
    (5.800, 65.163, 22.163, -2.538),
    (5.900, 67.121, 23.306, -2.541),
]


def _现场发散(t, frames=现场_15_14_04):
    """按现场的时间戳间隔回放,一帧一帧来(机器人静止,里程原地)。"""
    t0 = 0.0
    for i, (ts, x, y, yaw) in enumerate(frames):
        t.帧(x, y, yaw, dt=0.0 if i == 0 else ts - t0)
        t0 = ts
        yield ts


@ODO
async def test_现场_没有已提交的一轮_连上就发散_不认_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.就绪()
    seen_ok = False
    latched_at = None
    for ts in _现场发散(t):
        seen_ok |= t.ok()
        if latched_at is None and t.loc.latched:
            latched_at = ts
        if latched_at is not None:
            assert not t.ok(), f"{ts:.1f} s:锁存之后又可信了"
    assert latched_at is not None and latched_at <= 1.5, latched_at
    t.稳(31.0, 7.5, n=50)                               # 之后连续稳在哪儿都不解
    assert not t.ok() and "已锁存" in t.why()
    # 有里程:交叉校验拦;没里程:没有能核绝对位置的锚,候选不提交(Phase 2b)
    assert not seen_ok


@ODO
async def test_现场_原来可信_定位器重启_重连后发散_不认_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(-0.5, 0.1)
    assert t.ok()
    t.loc.on_disconnect()                               # 定位器重启
    t.c.t += 19.0
    t.loc.on_connect()
    await t.loc.prior_task
    seen_ok, latched_at = False, None
    for ts in _现场发散(t):
        seen_ok |= t.ok()
        if latched_at is None and t.loc.latched:
            latched_at = ts
        if latched_at is not None:
            assert not t.ok()
    assert latched_at is not None and latched_at <= 1.5 and "已锁存" in t.why()
    # 有里程:交叉校验拦;没里程:锁存(≤1.5 s)早于候选能提交(暂定 2 s,Phase 2b)
    assert not seen_ok


@ODO
async def test_现场_人给位置之后_新一轮还没核过就发散_不认_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.就绪()
    req = await t.人给位置((-0.997, -0.919, 0.1408))
    # 现场序列平移到人给的位置上:提交那一帧就是第一帧
    x0, y0 = 现场_15_14_04[0][1:3]
    frames = [(ts, x - x0 - 0.997, y - y0 - 0.919, yaw) for ts, x, y, yaw in 现场_15_14_04]
    t.帧(*frames[0][1:], jump=True, reloc_id=req)
    seen_ok, latched_at = False, None
    for ts in _现场发散(t, frames[1:]):
        seen_ok |= t.ok()
        if latched_at is None and t.loc.latched:
            latched_at = ts
        if latched_at is not None:
            assert not t.ok()
    assert latched_at is not None and "已锁存" in t.why()
    # 有里程:交叉校验拦;没里程:锁存(≤1.5 s)早于候选能提交(暂定 2 s,Phase 2b)
    assert not seen_ok


# ---------------------------------------------------------------- 非有限数


@ODO
async def test_定位器报严重异常_锁存(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    await t.起步(0.0, 0.0)
    t.loc.on_state(State(seq=99, state="lost", reason="x", fatal="定位引擎输出非有限数"))
    t.loc.on_state(State(seq=100, state="tracking"))
    t.稳(0.0, 0.0, n=50)
    assert not t.ok() and "非有限数" in t.why()


def test_契约_报严重异常就不能是tracking_空的不上线():
    with pytest.raises(ContractError):
        State(seq=1, state="tracking", fatal="x")
    assert b"fatal" not in encode(State(seq=1, state="lost", reason="r"))
    s = parse(encode(State(seq=1, state="lost", reason="r", fatal="f")))
    assert isinstance(s, State) and s.fatal == "f"


def test_契约_位姿非有限数_拒收():
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ContractError):
            Pose(seq=1, stamp_ns=1, map_id=M[0], map_version=M[1], x=bad, y=0.0, yaw=0.0,
                 sigma_xy=0.1, sigma_yaw=0.1, source="scan_match")


def test_本机桥_认得出数值坏了的位姿行():
    good = encode(Pose(seq=1, stamp_ns=1, map_id=M[0], map_version=M[1], x=0.0, y=0.0,
                       yaw=0.0, sigma_xy=0.1, sigma_yaw=0.1, source="scan_match"))
    assert not _nonfinite_pose(good)
    assert _nonfinite_pose(good.replace(b'"x":0.0', b'"x":NaN'))
    assert _nonfinite_pose(good.replace(b'"y":0.0', b'"y":-Infinity'))
    assert not _nonfinite_pose(b'{"t":"status","seq":1,"state":"lost","x":NaN}')
    assert not _nonfinite_pose(b"not json")


async def test_本机桥_数值坏了的位姿_交给on_fatal_好的照常(tmp_path):
    from nexwar_agent.locbridge import LocBridgeServer, _Conn

    got = []

    class 收:
        def on_fatal(self, why):
            got.append(("fatal", why))

        def on_pose(self, p):
            got.append(("pose", p.x))

    srv = LocBridgeServer(tmp_path / "s.sock", 收(), monotonic=lambda: 1.0)
    good = encode(Pose(seq=1, stamp_ns=1, map_id=M[0], map_version=M[1], x=1.0, y=0.0,
                       yaw=0.0, sigma_xy=0.1, sigma_yaw=0.1, source="scan_match"))
    bad = encode(Pose(seq=2, stamp_ns=2, map_id=M[0], map_version=M[1], x=2.0, y=0.0,
                      yaw=0.0, sigma_xy=0.1, sigma_yaw=0.1, source="scan_match"))
    r = asyncio.StreamReader()
    r.feed_data(good + bad.replace(b'"x":2.0', b'"x":NaN') + b'{"t":"pose","x":1}\n')
    r.feed_eof()
    await srv._read(_Conn(reader=r, writer=None, heard=0.0))     # type: ignore[arg-type]
    assert got == [("pose", 1.0), ("fatal", "定位器发来的位姿不是有限数")]


@ODO
async def test_没载图时报严重异常_不管(tmp_path, odometry):
    t = 台(tmp_path, odometry=odometry)
    t.loc.on_fatal("x")
    assert "已锁存" not in t.loc.why_not(odometry)


async def test_桥断着也能锁(tmp_path):
    t = 台(tmp_path)
    t.loc.link = 断桥()
    t.loc.on_map(M, t.dir)
    t.loc.on_fatal("定位器报:x")
    assert t.loc.latched == "定位器报:x"
    await asyncio.sleep(0)


async def test_现场_没里程_锁存之前也一帧都不认(tmp_path):
    """Phase 1 时登记为 xfail(strict);Phase 2b 关闭:没有能核绝对位置的锚,候选不提交。"""
    t = 台(tmp_path, odometry=False)
    await t.就绪()
    seen_ok = False
    for _ in _现场发散(t):
        seen_ok |= t.ok()
    assert not seen_ok
