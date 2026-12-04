"""配了定位器的代理(W09a):真代理 + 仿真狗 + 仿真定位器,走真的本机定位桥(Unix 套接字)。

没配定位器的狗照旧用里程锚定(W00c6e),行为不变。"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path

import pytest
from test_relocalize import _ack, _事件, _遥测
from test_runtime_maps import REG, T, _cmd, 耳朵, 钟

from nexwar_adapter_sim.localizer import SimLocalizer
from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent.bridge_localizer import SETTLE_FIXES, BridgeLocalizer
from nexwar_agent.engine.machine import RunState
from nexwar_agent.runtime import AgentRuntime
from nexwar_contract.memory_broker import MemoryBroker, MemoryTransport
from nexwar_contract.messages import MapPose
from nexwar_patrol.protocol.nav_types import Pose


class 台子:
    async def 起(self, tmp_path, *, localizer="bridge", frame=(0.0, 0.0, 0.0), dog=None,
                maps=None):
        self.d = Path(tempfile.mkdtemp(prefix="lr", dir="/tmp"))
        self.broker, self.c = MemoryBroker(), 钟()
        self.ears = 耳朵()
        st = MemoryTransport(self.broker, "site")
        await st.connect()
        await st.subscribe(f"{T.prefix}/#", self.ears)
        self.dog = (dog or SimRobot)(now_ms=self.c, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2)
        self.tmp, self.localizer, self.maps = tmp_path, localizer, maps
        self.rt = self.新代理()
        await self.rt.start()
        self.loc = SimLocalizer(self.dog, self.d / "loc.sock", frame=frame)
        return self

    def 新代理(self):
        return AgentRuntime(
            transport=MemoryTransport(self.broker, "dog"), registration=REG, hal=self.dog,
            store_dir=self.tmp, now_ms=self.c, loaded_map=("m", "1"), boot_id="b",
            home=Pose.from_xy_yaw(0.0, 0.0), monotonic=lambda: self.c.mono,
            telemetry_period_ms=100, localizer=self.localizer, loc_socket=self.d / "loc.sock",
            maps=self.maps)

    async def 拍(self, n=1):
        for _ in range(n):
            await self.loc.step()
            await asyncio.sleep(0.005)                 # 让本机桥把这一帧读进去
            await self.rt.step(0.1)
            self.dog.tick(0.1)
            self.c.ms += 100
            self.c.mono += 0.1
            await asyncio.sleep(0.005)
        await self.broker.drain()

    async def 连(self):
        """连上、换好先验、第一帧稳下来(内审应修 6:连上之后的第一帧也要稳)。

        Phase 2b:代理手里没有能核绝对位置的锚(头一回起来)就不提交会话 —— 跟真机一样,这时人在
        机器人此刻的位置设一次位置(真机上也可能是开机自动找位置找到的)。代理重启、读回了锚的不用。"""
        assert await self.loc.connect(), self.loc.error
        await self.拍(SETTLE_FIXES + 3)
        from test_relocalize import _遥测
        if "能核绝对位置的锚" in _遥测(self.ears).loc["reason"]:
            x, y, yaw = self.loc.truth()
            self.n_set = getattr(self, "n_set", 0) + 1
            await self.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw},
                                       f"setup-{self.n_set}", self.c))
            await self.拍(SETTLE_FIXES + 3)
        #: 起步时(包括上面这次)请过的重定位:用例看的是这之后的
        self.relocs0 = len(self.loc.relocs)

    async def 收(self):
        await self.loc.close()
        await self.rt.close()
        shutil.rmtree(self.d, ignore_errors=True)


@pytest.fixture
async def 台(tmp_path):
    t = await 台子().起(tmp_path)
    yield t
    await t.收()


@pytest.fixture(autouse=True)
def _候选不等时间(monkeypatch):
    """这个文件的拍子数按原来的写(稳下来就走);候选要稳够时间(Phase 2b)在 test_loc_session.py 测。
    绝对位置证据照样要(见 :meth:`台子.连`)。"""
    import nexwar_agent.bridge_localizer as BL
    monkeypatch.setattr(BL, "PROVISIONAL_CANDIDATE", BL.CandidateRules(confirm_s=0.0))


def _goto(x, y, cid, c):
    return _cmd("goto", {"target": MapPose(map_id="m", map_version="1", frame_id="map", x=x,
                                           y=y, yaw=0.0).to_wire()}, cid, c)


async def test_配了定位器_没连上不可信_连上换好先验_按它的位置走到点(台):
    t = 台
    assert isinstance(t.rt.parts.nav.anchor, BridgeLocalizer)
    assert t.ears.by["capabilities"][-1]["tasks"]["relocalize"] == {"needs_pose": True}
    await t.拍(2)
    loc = _遥测(t.ears).loc
    assert loc["localizer"] == "bridge" and "未连接" in loc["reason"]
    await t.连()
    assert [(p.map_id, p.map_version, p.dir) for p in t.loc.priors] == [("m", "1", "")]
    loc = _遥测(t.ears).loc
    assert loc["reason"] == "" and loc["anchored"] and loc["source"] == "scan_match", loc
    await t.rt._on_cmd(_goto(2.0, 0.0, "g1", t.c))
    await t.拍(80)
    assert _事件(t.ears, "task_done"), t.ears.by.get("event")
    assert abs(t.dog.x - 2.0) < 0.3


async def test_定位器断了_停车暂停_连回来接着走(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(4.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog.x > 0.3, "走起来了"
    await t.loc.close()
    await t.拍(25)                                      # 过 2 s:桥当它断了
    assert _遥测(t.ears).pose is None, "定位不可信:遥测不带地图位姿(W08 决定 3)"
    assert await t.dog.stopped()
    assert t.rt.parts.engine.state is RunState.PAUSED
    x = t.dog.x
    await t.拍(10)
    assert t.dog.x == x, "丢着定位不走"
    await t.连()
    await t.拍(120)
    assert _事件(t.ears, "task_done"), t.ears.by.get("event")


def _记修正量(t, monkeypatch):
    got = []
    real = t.rt.parts.engine.relocalized

    def 记(delta, **kw):
        got.append((delta, kw))
        real(delta, **kw)
    monkeypatch.setattr(t.rt.parts.engine, "relocalized", 记)
    return got


async def test_定位器自信地跳错_抓住停下_请它在推算的位置附近重定位_对回来接着走(台, monkeypatch):
    """跳错被交叉校验抓住 → 导航桥停车、引擎按丢定位暂停并重置 → 重置 = 请定位器在最后可信的位置
    (按里程推到此刻)附近重定位(W08 决定 4)→ 对回来,修正量约为零 → 接着走完。丢定位的次数不从头算
    (不是人给的,内审应修 4)。"""
    t = 台
    await t.连()
    got = _记修正量(t, monkeypatch)
    await t.rt._on_cmd(_goto(4.0, 0.0, "g1", t.c))
    await t.拍(10)
    t.loc.jump(0.8, 0.0, flag=False)                     # 不报 jump:自信地跳错
    await t.拍(1)
    assert not t.rt.parts.nav.anchor.ok(True)            # 对不上;引擎同一拍就请它重定位了
    assert t.rt.parts.engine.state is RunState.PAUSED or await t.dog.stopped()
    await t.拍(SETTLE_FIXES + 5)
    [r] = t.loc.relocs[t.relocs0:]
    assert r.sigma_xy == 1.0 and abs(r.x - t.dog.x) < 0.2, (r, t.dog.x)
    [(d, kw)] = got
    assert kw == {"reset_attempts": True} and d is not None and abs(d[0]) < 0.15, got
    assert t.rt.parts.engine._live.loc_reset_attempts == 0, "修正量很小:定位器本来是对的,不计数"
    await t.拍(80)
    assert _事件(t.ears, "task_done"), t.ears.by.get("event")
    assert abs(t.dog.x - 4.0) < 0.3


async def test_定位器冻住了_狗在走_抓住停下_重置之后接着走(台):
    """内审阻断 1:匹配线程死了、定时器还在重发最后那个位置。以前相邻两帧只差 0.1 m、在线内,狗拿着
    停住的位置一直往前走。"""
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(4.0, 0.0, "g1", t.c))
    await t.拍(10)
    x0 = t.dog.x
    t.loc.freeze()
    for _ in range(10):
        await t.拍(1)
        if not t.rt.parts.nav.anchor.ok(True):
            break
    assert not t.rt.parts.nav.anchor.ok(True)
    assert t.dog.x - x0 < 0.8, "冻住之后未走出多远就停"
    await t.拍(SETTLE_FIXES + 5)
    assert t.loc.relocs and t.loc.frozen is None, "重置请它重定位,机器人对回来了"
    await t.拍(80)
    assert _事件(t.ears, "task_done"), t.ears.by.get("event")
    assert abs(t.dog.x - 4.0) < 0.3


async def test_定位器卡了一下一批一起到_不当跳_接着走(台, monkeypatch):
    """内审应修 5:以前一批一起到的全配此刻的里程,第一帧当跳、修正量算错、来路被挪错。"""
    t = 台
    await t.连()
    got = _记修正量(t, monkeypatch)
    await t.rt._on_cmd(_goto(4.0, 0.0, "g1", t.c))
    await t.拍(10)
    t.loc.stall(6)
    sources = []
    for _ in range(12):
        await t.拍(1)
        assert t.rt.parts.nav.anchor.ok(True), t.rt.parts.nav.anchor.why_not(True)
        sources.append(t.rt.parts.nav.anchor.source)
    assert "dead_reckoning" in sources and sources[-1] == "scan_match", "卡着的时候在推算"
    assert got == [] and not t.loc.relocs[t.relocs0:]
    # 对账 S6:推算的那一阵(加 3 s)按「定位变差」限速 0.3 m/s,走完要多几秒(原来 60 拍)
    await t.拍(100)
    assert _事件(t.ears, "task_done"), t.ears.by.get("event")


async def test_地图系跟里程系不重合_走到点_人给位置的修正量方向对(tmp_path, monkeypatch):
    """内审应修 8:仿真里地图系就是里程系,修正量 compose 的先后反了也看不出。这里地图系 ← 里程系
    转了 0.8 rad、平移 (3, -2)。"""
    from nexwar_agent.localization import compose
    frame = (3.0, -2.0, 0.8)
    t = await 台子().起(tmp_path, frame=frame)
    try:
        await t.连()
        t.loc.offset = [0.25, 0.0, 0.0]                  # 定位器一直偏 0.25 m(地图系里)
        # 起步设位置之后再偏(设位置会把它清掉);站着等交叉校验的窗口(5 s)过去,偏之前的帧不再比
        await t.拍(60)
        got = _记修正量(t, monkeypatch)
        tx, ty, _ = compose(frame, (1.5, 0.0, 0.0))
        await t.rt._on_cmd(_goto(tx, ty, "g1", t.c))
        await t.拍(80)
        assert _事件(t.ears, "task_done"), t.ears.by.get("event")
        assert abs(t.dog.x - 1.25) < 0.3 and abs(t.dog.y) < 0.3, (t.dog.x, t.dog.y)
        truth = t.loc.truth()
        await t.rt._on_cmd(_cmd("relocalize", {"x": truth[0], "y": truth[1], "yaw": truth[2]},
                                "r1", t.c))
        await t.拍(SETTLE_FIXES + 3)
        [(d, kw)] = got
        assert kw == {"reset_attempts": True}
        assert abs(d[0] + 0.25) < 0.02 and abs(d[1]) < 0.02 and abs(d[2]) < 0.01, d
    finally:
        await t.收()


async def test_设位置经定位器_不在线拒_拒了说原因_收下之后稳下来(台):
    t = 台
    await t.rt._on_cmd(_cmd("relocalize", {"x": 1.0, "y": 0.0, "yaw": 0.0}, "r0", t.c))
    await t.broker.drain()
    assert _ack(t.ears)["reason"].startswith("localizer_unavailable"), _ack(t.ears)
    await t.连()
    t.loc.refuse_reloc = "初值离地图太远"
    await t.rt._on_cmd(_cmd("relocalize", {"x": 1.0, "y": 0.0, "yaw": 0.0}, "r1", t.c))
    await t.broker.drain()
    assert _ack(t.ears)["reason"] == "localizer_refused: 初值离地图太远"
    t.loc.refuse_reloc = ""
    await t.rt._on_cmd(_cmd("relocalize", {"x": 0.0, "y": 0.0, "yaw": 0.0}, "r2", t.c))
    await t.broker.drain()
    assert _ack(t.ears)["result"] == "accepted", _ack(t.ears)
    r = t.loc.relocs[-1]
    assert (r.x, r.y, r.yaw, r.sigma_xy) == (0.0, 0.0, 0.0, 0.5)
    await t.拍(1)
    assert not t.rt.parts.nav.anchor.ok(True), "定位器刚重定位:等它稳下来"
    await t.拍(SETTLE_FIXES + 2)
    assert t.rt.parts.nav.anchor.ok(True)
    assert _事件(t.ears, "relocalized")[-1]["source"] == "manual"
    await t.rt._on_cmd(_cmd("relocalize", {"x": 3.0, "y": 0.0, "yaw": 0.0}, "r3", t.c))
    await t.broker.drain()
    assert _ack(t.ears)["result"] == "accepted", "收下了;是否正确得上看之后"
    await t.拍(2)
    assert "初值附近不匹配" in t.rt.parts.nav.anchor.why_not(True)


async def test_换图的时候不收设位置(台):
    """内审应修 2:给的是这张图上的位置,换完图就作废;等定位器回复的时候换了图,以前还会卡住。"""
    t = 台
    await t.连()
    t.rt._switching = True
    await t.rt._on_cmd(_cmd("relocalize", {"x": 0.0, "y": 0.0, "yaw": 0.0}, "r1", t.c))
    await t.broker.drain()
    t.rt._switching = False
    assert _ack(t.ears)["reason"] == "busy: 在换图"
    assert not t.loc.relocs[t.relocs0:]


async def test_标原点用定位器的位置(台):
    t = 台
    await t.连()
    for i in range(1, 16):                               # 按走路的速度挪过去(一拍 0.1 m 上下):
        t.dog.teleport(0.1 * i, -0.04 * i, 0.02 * i)      # 定位器那一帧比里程早到一拍,差得不多
        await t.拍(1)
    await t.拍(2)
    await t.rt._on_cmd(_cmd("mark_home", {}, "h1", t.c))
    await t.broker.drain()
    a = _ack(t.ears)
    assert a["result"] == "accepted", a["reason"]
    assert (round(a["data"]["x"], 2), round(a["data"]["y"], 2)) == (1.5, -0.6)


async def test_换图请定位器换先验_升级前检查有定位器这一项(台):
    from nexwar_contract.maps import MapRef
    t = 台
    await t.连()
    [(name, src)] = [(n, s) for n, s in t.rt.precheck_sources if n == "localizer"]
    assert (await src()).ok
    ref = MapRef.from_wire({"map_id": "m", "version": "2", "files": [
        {"name": "m.pgm", "size": 1, "sha256": "0" * 64}]})
    t.rt._switch_map(ref)
    await t.拍(SETTLE_FIXES + 3)
    assert (t.loc.priors[-1].map_id, t.loc.priors[-1].map_version) == ("m", "2")
    # Phase 2b:新图上代理手里没有锚 —— 出位姿、稳下来也不提交,要在新图上给一次位置(或自动找到)
    assert "能核绝对位置的锚" in t.rt.parts.nav.anchor.why_not(True)
    x, y, yaw = t.loc.truth()
    await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r-new-map", t.c))
    await t.拍(SETTLE_FIXES + 3)
    assert t.rt.parts.nav.anchor.ok(True), "新图上给了位置、稳下来了"
    await t.loc.close()
    await t.拍(25)
    got = await src()
    assert not got.ok and "未连接" in got.detail


async def test_没配定位器的狗_照旧里程锚定_不开套接字(tmp_path):
    from nexwar_agent.localization import OdomAnchor
    t = await 台子().起(tmp_path, localizer="anchor")
    try:
        assert isinstance(t.rt.parts.nav.anchor, OdomAnchor)
        assert not (t.d / "loc.sock").exists()
        assert not [n for n, _ in t.rt.precheck_sources if n == "localizer"]
    finally:
        await t.rt.close()
        shutil.rmtree(t.d, ignore_errors=True)


async def test_定位器连着却一声不吭_两秒后当它断了(台):
    """本机桥的心跳看门(每拍 tick):连接没断、定位器卡死不发 —— 不能一直当它连着、只报
    「没来位姿」。"""
    t = 台
    await t.连()
    for _ in range(25):                                  # 只走代理,定位器什么都不发
        await t.rt.step(0.1)
        t.c.mono += 0.1
        await asyncio.sleep(0.005)
    assert "未连接" in t.rt.parts.nav.anchor.why_not(True)


async def test_换图时告诉定位器这张图在狗上的目录(tmp_path):
    from test_runtime_maps import 站点

    from nexwar_agent.maps import MapKeeper
    from nexwar_contract.maps import MapRef
    t = 台子()
    site = 站点()
    t.keeper = MapKeeper(tmp_path / "keep", fetch=site.fetch)
    await t.起(tmp_path / "agent")
    try:
        t.rt.maps = t.keeper
        await t.连()
        ref = MapRef.from_wire(site.add("m", "3", {"m.pgm": b"3"}))
        t.rt._switch_map(ref)
        await t.拍(3)
        assert t.loc.priors[-1].dir == str(t.keeper.dir_of(ref))
    finally:
        await t.收()


async def test_定位不可信时遥测不带地图位姿(台):
    """W08 决定 3:定位不好的时候,遥测不带 ``frame_id "map"`` 的位姿(站点按位姿选狗、手机画位置都不该
    拿一个不可信的位置)。定位器连着、σ 过线:照样有估计,但不发。"""
    t = 台
    await t.连()
    assert _遥测(t.ears).pose is not None
    t.loc.sigma_xy = 1.5
    await t.拍(3)
    assert "偏差" in _遥测(t.ears).loc["reason"]
    assert _遥测(t.ears).pose is None



class 真狗样(SimRobot):
    """真狗(``adapter-d1max``)没有 ``load_map``(W00c5d 真机项 3c.22)。"""
    load_map = None


async def test_配了定位器的真狗_换图不经HAL_定位器换先验_重启接着用(tmp_path):
    """W09c 决定 6(W08 决定 5):换图归代理的导航后端 —— 下载、等空闲、换地图号与原点、经桥请定位器
    换先验;适配器没有载入这一步也照样宣告 ``map_activate``。"""
    from test_runtime_maps import _跑, 站点

    from nexwar_agent.maps import MapKeeper
    from nexwar_contract.maps import MapRef
    from nexwar_contract.messages import Capabilities
    site = 站点()
    t = 台子()
    keeper = MapKeeper(tmp_path / "keep", fetch=site.fetch)
    await t.起(tmp_path / "agent", dog=真狗样, maps=keeper)
    try:
        await t.连()
        caps = Capabilities.from_wire(t.ears.by["capabilities"][-1])
        assert "map_activate" in caps.tasks
        wire = site.add("m", "2", {"prior.mm": b"p", "frames.json": b"{}",
                                 "superlio_map.pcd": b"c"})
        await t.rt._on_cmd(_cmd("map_activate", wire, "a1", t.c))
        await _跑(t.rt, t.broker)
        await t.拍(3)
        assert [e["kind"] for e in t.ears.by["event"]][-1] == "map_activated"
        ref = MapRef.from_wire(wire)
        assert t.rt.loaded_map == ("m", "2")
        assert t.loc.priors[-1].dir == str(keeper.dir_of(ref))
        await t.rt.close()
        t.rt = t.新代理()                                 # 重启:按站点下发的那张接着用
        await t.rt.start()
        assert t.rt.loaded_map == ("m", "2")
    finally:
        await t.收()


async def test_对账S1_代理重启_定位器一直在跟不用人_这期间它跳到远处就不认(tmp_path):
    """代理把锚记在自己的存储目录里(``loc_anchor.json``),重启读回、只拿来核:定位器一直连续在跟的
    不用人重给位置(W34 现场验过的);代理不在的时候它跳到了 8 m 外、连上时报得「连续」的,不认。"""
    t = await 台子().起(tmp_path)
    try:
        await t.连()
        await t.rt._on_cmd(_goto(2.0, 0.0, "g1", t.c))
        await t.拍(80)
        assert _事件(t.ears, "task_done")
        assert (tmp_path / "loc_anchor.json").is_file()

        async def 重启(offset=(0.0, 0.0, 0.0)):
            await t.loc.close()
            await t.rt.close()
            t.rt = t.新代理()
            await t.rt.start()
            t.loc = SimLocalizer(t.dog, t.d / "loc.sock")
            t.loc.offset = list(offset)
            await t.连()
            return _遥测(t.ears).loc

        loc = await 重启()
        assert loc["reason"] == "" and loc["anchored"], loc
        loc = await 重启((8.0, 0.0, 0.0))
        assert "代理重启前最后可信的位置差 8.0 m" in loc["reason"], loc
        assert "请重新设位置" in loc["reason"]
    finally:
        await t.收()


async def test_对账S6_定位可信但变差了_自动走的慢下来_好了再快回去(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(30.0, 0.0, "g1", t.c))

    async def 速度():
        x0 = t.dog.x
        await t.拍(10)
        return t.dog.x - x0                               # 10 拍 = 1 s

    await t.拍(20)
    assert await 速度() > 0.5                             # 普通任务最快 0.6(两种走法,11-10)
    t.loc.sigma_xy = 0.3                                  # 匹配变差:σ 0.3(可信线 0.5 以内)
    await t.拍(10)
    assert await 速度() <= 0.33
    loc = _遥测(t.ears).loc
    assert loc["reason"] == "" and "偏差" in loc["degraded"], loc
    t.loc.sigma_xy = 0.05
    await t.拍(40)                                        # 刚变差过的那 3 s 过去
    assert await 速度() > 0.5
    assert "degraded" not in _遥测(t.ears).loc


async def test_配了定位器_仿真狗有载入这一步也不调(tmp_path):
    from test_runtime_maps import _跑, 站点

    from nexwar_agent.maps import MapKeeper
    site = 站点()
    t = 台子()
    keeper = MapKeeper(tmp_path / "keep", fetch=site.fetch)
    await t.起(tmp_path / "agent", maps=keeper)
    called = []

    async def 载入(*a):
        called.append(a)
    t.dog.load_map = 载入
    try:
        await t.连()
        await t.rt._on_cmd(_cmd("map_activate", site.add(
            "m", "2", {"prior.mm": b"p", "frames.json": b"{}",
                                 "superlio_map.pcd": b"c"}), "a1", t.c))
        await _跑(t.rt, t.broker)
        assert t.rt.loaded_map == ("m", "2") and called == []
    finally:
        await t.收()


async def test_配了定位器_不收没有先验的版本(tmp_path):
    """内审应修 3:站点上 slam_toolbox 时期的老版本还在;激活它照样发 map_activated,定位器拒先验,
    狗之后一直定不了位。"""
    from test_runtime_maps import _跑, 站点

    from nexwar_agent.maps import MapKeeper
    site = 站点()
    t = 台子()
    keeper = MapKeeper(tmp_path / "keep", fetch=site.fetch)
    await t.起(tmp_path / "agent", maps=keeper)
    try:
        await t.连()
        old = site.add("m", "0", {"m.pgm": b"P5", "m.yaml": b"y", "m.posegraph": b"g"})
        await t.rt._on_cmd(_cmd("map_activate", old, "a1", t.c))
        await _跑(t.rt, t.broker)
        failed = [e for e in t.ears.by["event"] if e["kind"] == "map_activate_failed"]
        assert failed and "prior.mm" in failed[-1]["data"]["reason"]
        assert t.rt.loaded_map == ("m", "1")
        assert not (tmp_path / "keep" / "m" / "0").exists(), "下载之前就拒"
    finally:
        await t.收()


async def test_配了定位器_旧版没有Super_LIO点云的图_说要重建(tmp_path):
    """W68 用户定:定位换 Super-LIO,之前建的图要重建。"""
    from test_runtime_maps import _跑, 站点

    from nexwar_agent.maps import MapKeeper
    site = 站点()
    t = 台子()
    keeper = MapKeeper(tmp_path / "keep", fetch=site.fetch)
    await t.起(tmp_path / "agent", maps=keeper)
    try:
        await t.连()
        old = site.add("m", "0", {"prior.mm": b"p", "frames.json": b"{}"})
        await t.rt._on_cmd(_cmd("map_activate", old, "a1", t.c))
        await _跑(t.rt, t.broker)
        failed = [e for e in t.ears.by["event"] if e["kind"] == "map_activate_failed"]
        assert failed and "需要重建" in failed[-1]["data"]["reason"]
        assert "地图" in failed[-1]["data"]["reason"]
    finally:
        await t.收()


def test_自动重定位修正量小的不计数_大的照算_工单11_02_18():
    """11-02 复测:转弯自动重定位约 20 s 一次、修正 1–16 cm(定位器是对的,只是晚),2 分钟窗里照样凑满
    3 次中止。修正量在 0.3 m、0.15 rad 以内的不算丢定位重置;大的(来回跳、锁错)照算。"""
    from nexwar_agent.runtime import small_correction
    assert small_correction((0.16, -0.05, 0.05))
    assert not small_correction((0.5, 0.0, 0.0))
    assert not small_correction((0.0, 0.0, 0.3))
    assert not small_correction(None)


# ------------------------------------------------------------ Phase 5:绝对锚预算(运行时停下来核)


async def test_绝对锚预算_走远了停下点云核过接着走_核不过就停着不走(运行时核对, 台):
    """走 15 m:预算(暂定:差 + 3%·路程 ≤ 0.3 m)约 10 m 用完 → 不信 → 引擎停车等 → 停稳后运行时拿
    点云核当前位置(这里是测试替身)→ 核过重算预算 → 接着走完。核不过就一直停着。"""
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(15.0, 0.0, "g1", t.c))
    seen_budget, done = False, False
    for _ in range(800):
        await t.拍(1)
        seen_budget |= bool(t.rt.parts.nav.anchor.budget_why())
        if _事件(t.ears, "task_done") or _事件(t.ears, "task_failed"):
            done = True
            break
    assert seen_budget, "走了 15 m:预算用完过"
    assert t.rt.verifier.asked, "停下来请运行时核过"
    assert done and _事件(t.ears, "task_done"), t.ears.by.get("event")
    assert abs(t.dog.x - 15.0) < 0.3


async def test_绝对锚预算_核不过就停着(运行时核对, 台):
    from nexwar_agent.prior_verify import Verification
    t = 台
    await t.连()

    async def 不过(pose):
        return Verification(False, "测试:图上两处一样像")
    t.rt.verifier.verify = 不过
    await t.rt._on_cmd(_goto(15.0, 0.0, "g1", t.c))
    a = t.rt.parts.nav.anchor
    for _ in range(400):
        await t.拍(1)
    assert "绝对锚预算用完" in a.why_not(True)
    assert t.dog.x < 11.0 and await t.dog.stopped(), "预算用完、核不过:停着,不接着走"
    assert not _事件(t.ears, "task_done")


# ------------------------------------------------------------ Phase 6(评审 P5-I2):核对结论的绑定


async def test_P5_I2_核对结论套的不是这张图_不算_照旧停着(运行时核对, 台):
    from nexwar_agent.prior_verify import Verification
    t = 台
    await t.连()
    asked = []

    async def 别的图(pose):
        asked.append(pose)
        return Verification(True, "测试:套的是别的图", detail={"map": ["别的图", "1"]})
    t.rt.verifier.verify = 别的图
    await t.rt._on_cmd(_goto(15.0, 0.0, "g1", t.c))
    a = t.rt.parts.nav.anchor
    for _ in range(400):
        await t.拍(1)
    assert asked, "停下来核过"
    assert "预算用完" in a.why_not(True)
    assert t.dog.x < 11.0 and not _事件(t.ears, "task_done")


async def test_P5_I2_核的时候定位会话作废了_结论不拿来刷新新锚(运行时核对, 台):
    from nexwar_agent.prior_verify import Verification
    t = 台
    await t.连()
    a = t.rt.parts.nav.anchor
    asked = []

    async def 核的时候作废(pose):
        asked.append(pose)
        a._void("测试:核的时候定位器重定位了")            # 后台核对还在算,会话已经换了
        return Verification(True, "测试:核过(核的是旧会话那一帧)")
    t.rt.verifier.verify = 核的时候作废
    await t.rt._on_cmd(_goto(15.0, 0.0, "g1", t.c))
    for _ in range(300):
        await t.拍(1)
        if asked:
            break
    assert asked
    assert a.session is None and not a.ok(True), "旧结论不刷新"
    from nexwar_agent.bridge_localizer import ABS_BUDGET_M
    assert a.budget_state()["pos"] > ABS_BUDGET_M, "预算没被重算(旧结论没用上)"
