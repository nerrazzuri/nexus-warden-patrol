"""上装命令(W21,``deter``):真代理 + 装了上装的仿真狗。不占任务槽(巡检路上照样能开)、到点关、
喇叭优先级仲裁(低的回 busy、一样高或更高的打断、关不看优先级)、每次开关记一条事件、
没装就不报能力。"""

from __future__ import annotations

import asyncio

import pytest
from test_runtime_maps import REG, T, _cmd, _跑, 耳朵, 钟

from nexwar_adapter_sim.robot import SimRobot
from nexwar_agent.runtime import AgentRuntime
from nexwar_contract.memory_broker import MemoryBroker, MemoryTransport
from nexwar_contract.messages import MapPose
from nexwar_patrol.protocol.nav_types import Pose


async def _台(tmp_path, *, payload=True):
    broker, c = MemoryBroker(), 钟()
    ears = 耳朵()
    st = MemoryTransport(broker, "site")
    await st.connect()
    await st.subscribe(f"{T.prefix}/#", ears)
    dog = SimRobot(now_ms=c, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2, payload=payload)
    rt = AgentRuntime(transport=MemoryTransport(broker, "dog"), registration=REG, hal=dog,
                      store_dir=tmp_path, now_ms=c, loaded_map=("m", "1"), boot_id="b",
                      home=Pose.from_xy_yaw(0.0, 0.0), monotonic=lambda: c.mono,
                      odom_identity=True, telemetry_period_ms=100)
    await rt.start()
    await broker.drain()
    return broker, c, ears, dog, rt


async def _发(rt, broker, ears, payload, cid, c):
    await rt._on_cmd(_cmd("deter", payload, cid, c))
    await broker.drain()
    return ears.by["cmd/ack"][-1]


def _事件(ears, kind="deter"):
    return [e["data"] for e in ears.by.get("event", []) if e["kind"] == kind]


async def test_能力里报接了哪几路_能放哪些话术(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    d = ears.by["capabilities"][-1]["tasks"]["deter"]
    assert d == {"outputs": ["strobe", "siren", "spotlight", "speaker"], "max_s": 600.0,
                 "clips": ["warn-zh", "warn-en"], "tts": True, "tts_langs": ["zh", "en"],
                 # W40:仿真上装是 V1.2 那套
                 "spotlight_sides": ["left", "right"],
                 "strobe_colors": ["red", "yellow", "green", "blue", "white"],
                 "strobe_default": "red", "siren_via": "speaker", "talk": False}
    await rt.close()


async def test_没装上装_不报能力_来了回unsupported(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path, payload=False)
    assert "deter" not in ears.by["capabilities"][-1]["tasks"]
    ack = await _发(rt, broker, ears, {"output": "siren", "on": True, "max_s": 5}, "d1", c)
    assert ack["result"] == "rejected" and ack["reason"] == "unsupported"
    await rt.close()


async def test_开警笛_到点仿真狗自己算关_开关都记事件(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    ack = await _发(rt, broker, ears, {"output": "siren", "on": True, "max_s": 5}, "d1", c)
    assert ack["result"] == "accepted", ack
    assert dog.deter_on("siren")
    c.ms += 6000
    assert not dog.deter_on("siren")
    ack = await _发(rt, broker, ears, {"output": "strobe", "on": True, "max_s": 30}, "d2", c)
    assert ack["result"] == "accepted" and dog.deter_on("strobe")
    ack = await _发(rt, broker, ears, {"output": "strobe", "on": False}, "d3", c)
    assert ack["result"] == "accepted" and not dog.deter_on("strobe")
    await _跑(rt, broker, n=2, r=dog, c=c)          # 事件下一拍发出去
    assert _事件(ears) == [
        {"task_id": "deter-d1", "output": "siren", "on": True, "max_s": 5.0},
        {"task_id": "deter-d2", "output": "strobe", "on": True, "max_s": 30.0},
        {"task_id": "deter-d3", "output": "strobe", "on": False}]
    await rt.close()


async def test_载荷不对回payload_不动设备(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    for bad in ({"output": "siren", "on": True}, {"output": "siren", "on": True, "max_s": 601},
                {"output": "horn", "on": True, "max_s": 5},
                {"output": "speaker", "on": True, "max_s": 5, "clip": "../x"}):
        ack = await _发(rt, broker, ears, bad, f"b{len(str(bad))}", c)
        assert ack["result"] == "rejected" and ack["reason"].startswith("payload"), ack
    await _跑(rt, broker, n=2, r=dog, c=c)
    assert not any(dog.deter_on(o) for o in ("siren", "speaker")) and _事件(ears) == []
    await rt.close()


async def test_喇叭优先级_低的busy_一样高打断_关不看优先级_放完了谁都能放(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)

    def sp(clip, prio, max_s=20):
        return {"output": "speaker", "on": True, "max_s": max_s, "clip": clip, "priority": prio}
    assert (await _发(rt, broker, ears, sp("warn-zh", 80), "s1", c))["result"] == "accepted"
    ack = await _发(rt, broker, ears, sp("warn-en", 50), "s2", c)
    assert ack["result"] == "rejected" and ack["reason"] == "busy"
    assert dog.deter_clip == "warn-zh"
    assert (await _发(rt, broker, ears, sp("warn-en", 80), "s3", c))["result"] == "accepted"
    assert dog.deter_clip == "warn-en"
    ack = await _发(rt, broker, ears, {"output": "speaker", "on": False}, "s4", c)
    assert ack["result"] == "accepted" and not dog.deter_on("speaker")
    assert (await _发(rt, broker, ears, sp("warn-zh", 10), "s5", c))["result"] == "accepted"
    c.mono += 21                                     # 放完了(按单调钟)
    assert (await _发(rt, broker, ears, sp("warn-en", 0), "s6", c))["result"] == "accepted"
    await rt.close()


async def test_没有这段话术_回设备的错(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    ack = await _发(rt, broker, ears, {"output": "speaker", "on": True, "max_s": 5,
                                       "clip": "nope", "priority": 50}, "n1", c)
    assert ack["result"] == "rejected" and ack["reason"].startswith("device:")
    assert ack["reason"].find("没有这段话术") > 0
    await rt.close()


async def test_不占任务槽_去一个点的路上照样能开警灯(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    goto = _cmd("goto", {"target": MapPose(map_id="m", map_version="1", frame_id="map", x=3.0,
                                           y=0.0, yaw=0.0).to_wire()}, "g1", c)
    await rt._on_cmd(goto)
    await _跑(rt, broker, n=5, r=dog, c=c)
    assert rt.processor.current is not None
    ack = await _发(rt, broker, ears, {"output": "strobe", "on": True, "max_s": 60}, "d1", c)
    assert ack["result"] == "accepted" and dog.deter_on("strobe")
    assert rt.processor.current is not None and rt.processor.current.task_id == "goto-g1"
    await rt.close()


async def test_代理只派接上的那几路_没接的不碰设备():
    from types import SimpleNamespace

    from nexwar_agent.deter import DeterDesk
    from nexwar_contract.messages import Command

    class 只有警笛:
        calls: list = []

        def hal_capabilities(self):
            return SimpleNamespace(actuators={"siren": True, "spotlight": False})

        async def siren(self, on, max_s):
            self.calls.append(("siren", on))

        async def spotlight(self, on, max_s):            # 没报能力,但调了也不抛:代理自己要挡
            self.calls.append(("spotlight", on))
    hal = 只有警笛()
    desk = DeterDesk(hal, emit=lambda k, d: None)

    def cmd(p):
        return Command(command_id="c", task_id="t", kind="deter", issued_at=1, expires_at=2,
                       control_epoch=1, payload=p)
    assert await desk.handle(cmd({"output": "spotlight", "on": True, "max_s": 5})) == "unsupported"
    assert await desk.handle(cmd({"output": "siren", "on": True, "max_s": 5})) == ""
    assert hal.calls == [("siren", True)]
    assert desk.caps() == {"outputs": ["siren"], "max_s": 600.0}


class _有回调的喇叭:
    """像真狗 HAL:放完、放坏了经 ``set_sound_listener`` 回调;``fail`` 时当场起不来。"""

    def __init__(self):
        self.listener = None
        self.fail = ""
        self.clips = []

    def hal_capabilities(self):
        from types import SimpleNamespace
        return SimpleNamespace(actuators={"speaker": True})

    def set_sound_listener(self, fn):
        self.listener = fn

    async def sound(self, clip, max_s):
        if self.fail:
            raise RuntimeError(self.fail)
        self.clips.append(clip)


def _喇叭命令(clip, prio, cid="c"):
    from nexwar_contract.messages import Command
    p = {"output": "speaker", "on": True, "max_s": 60, "clip": clip, "priority": prio}
    return Command(command_id=cid, task_id=f"deter-{cid}", kind="deter", issued_at=1,
                   expires_at=2, control_epoch=1, payload=p)


async def test_外审3_喇叭起不来_回拒绝_不记开_不占优先级():
    from nexwar_agent.deter import DeterDesk
    hal, ev = _有回调的喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    hal.fail = "喇叭放不出来: aplay 不在"
    why = await desk.handle(_喇叭命令("warn-zh", 90))
    assert why.startswith("device:") and "aplay" in why
    assert ev == [] and desk.playing() is None
    hal.fail = ""
    assert await desk.handle(_喇叭命令("warn-en", 10, "c2")) == "", "没占着:低的照样能放"


async def test_外审3_短话术放完了_当场放开优先级_记一条结束事件():
    from nexwar_agent.deter import DeterDesk
    hal, ev = _有回调的喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    assert await desk.handle(_喇叭命令("warn-zh", 90)) == ""
    assert await desk.handle(_喇叭命令("warn-en", 10, "c2")) == "busy"
    hal.listener(True, "放完了")                          # 3 秒的话术放完了,远没到 max_s
    assert desk.playing() is None
    assert ev[-1] == ("deter", {"output": "speaker", "on": False, "ended": "done",
                                "reason": "放完了"})
    assert await desk.handle(_喇叭命令("warn-en", 10, "c3")) == ""
    hal.listener(False, "播放器退出码 1")
    assert ev[-1][1]["ended"] == "failed" and desk.playing() is None


async def test_复查2_TTS合成中_关喇叭不排队_合成当场掐掉(tmp_path):
    """真代理(命令锁)+ 仿真狗,喇叭换成真的上装驱动、TTS 合成要 30 秒:开那一条当场回,
    关那一条也当场做,合成进程掐掉、不再起播放器。"""
    import asyncio

    from nexwar_adapter_d1max.payload import Payload, PayloadConfig

    procs: list = []

    class 慢进程:
        def __init__(self, args):
            self.args, self.returncode = args, None
            self._done = asyncio.Event()
            procs.append(self)

        async def wait(self):
            await self._done.wait()
            return self.returncode

        def kill(self):
            self.returncode = -9
            self._done.set()

    async def run(*args, **kw):
        return 慢进程(args)                                # 合成、播放都一直不完
    pay = Payload(PayloadConfig(audio_device="hw:1", tts_command="espeak-ng -w {wav} {text}"),
                  run=run)

    class 带喇叭的狗(SimRobot):
        async def sound(self, clip_or_tts, max_s):
            if not clip_or_tts or max_s <= 0:
                await pay.stop_sound()
            else:
                await pay.sound(clip_or_tts, max_s)

        def set_sound_listener(self, fn):
            pay.on_sound_end = fn

    broker, c = MemoryBroker(), 钟()
    ears = 耳朵()
    st = MemoryTransport(broker, "site")
    await st.connect()
    await st.subscribe(f"{T.prefix}/#", ears)
    dog = 带喇叭的狗(now_ms=c, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2, payload=True)
    rt = AgentRuntime(transport=MemoryTransport(broker, "dog"), registration=REG, hal=dog,
                      store_dir=tmp_path, now_ms=c, loaded_map=("m", "1"), boot_id="b",
                      home=Pose.from_xy_yaw(0.0, 0.0), monotonic=lambda: c.mono,
                      odom_identity=True, telemetry_period_ms=100)
    await rt.start()
    await broker.drain()
    on = {"output": "speaker", "on": True, "max_s": 60, "clip": "tts:zh:请离开", "priority": 80}
    ack = await asyncio.wait_for(_发(rt, broker, ears, on, "t1", c), 2)
    assert ack["result"] == "accepted"
    assert procs and procs[0].args[0] == "espeak-ng" and procs[0].returncode is None
    ack = await asyncio.wait_for(_发(rt, broker, ears, {"output": "speaker", "on": False},
                                     "t2", c), 2)
    assert ack["result"] == "accepted", "关不排在合成后面"
    assert procs[0].returncode == -9
    await asyncio.sleep(0.1)
    assert [p.args[0] for p in procs] == ["espeak-ng"], "关掉之后不再起播放器"
    await rt.close()


# -------------------------------------------- W40:上装 V1.2


async def test_W40_只开一边聚光灯_挑颜色_事件里记着(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    ack = await _发(rt, broker, ears,
                   {"output": "spotlight", "on": True, "max_s": 30, "side": "right"}, "d1", c)
    assert ack["result"] == "accepted", ack
    assert dog.deter_on("spotlight_right") and not dog.deter_on("spotlight_left")
    ack = await _发(rt, broker, ears,
                   {"output": "strobe", "on": True, "max_s": 30, "color": "green"}, "d2", c)
    assert ack["result"] == "accepted" and dog.deter_color == "green"
    await _跑(rt, broker, n=2, r=dog, c=c)          # 事件下一拍发出去
    ev = _事件(ears)
    assert ev[-2]["side"] == "right" and ev[-1]["color"] == "green"
    ack = await _发(rt, broker, ears, {"output": "strobe", "on": True, "max_s": 30,
                                       "color": "pink"}, "d3", c)
    assert ack["result"] == "rejected" and "pink" in ack["reason"]
    await rt.close()


async def test_W40_HAL不报左右_颜色_代理回unsupported_不碰设备():
    from types import SimpleNamespace

    from nexwar_agent.deter import DeterDesk
    from nexwar_contract.messages import Command
    calls: list = []

    class 老上装:
        def hal_capabilities(self):
            return SimpleNamespace(actuators={"strobe": True, "spotlight": True})

        async def spotlight(self, on, max_s):
            calls.append(("spot", on))

        async def strobe(self, ch, pattern, max_s):
            calls.append(("strobe", ch))
    desk = DeterDesk(老上装(), emit=lambda k, d: None)

    def cmd(p):
        return Command(command_id="c", task_id="t", kind="deter", issued_at=1, expires_at=2,
                       control_epoch=1, payload=p)
    assert "spotlight_sides" not in desk.caps()
    r = await desk.handle(cmd({"output": "spotlight", "on": True, "max_s": 5, "side": "left"}))
    assert r.startswith("unsupported") and "不分左右" in r
    r = await desk.handle(cmd({"output": "strobe", "on": True, "max_s": 5, "color": "red"}))
    assert r.startswith("unsupported")
    assert calls == []
    assert await desk.handle(cmd({"output": "strobe", "on": True, "max_s": 5})) == ""
    assert calls == [("strobe", "warn")]


async def test_POC1105_接上了_导航报被挡_有任务在跑_每拍里自己放blocked(tmp_path, monkeypatch):
    broker, c, ears, dog, rt = await _台(tmp_path)
    monkeypatch.setattr(dog, "clips", ("warn-zh", "warn-en", "blocked"))
    monkeypatch.setattr(rt, "_tasks_idle", lambda: False)
    rt._nav_event("nav_blocked", {"reason": "x"})
    await rt.step(0.1)
    await broker.drain()
    auto = [d for d in _事件(ears) if d.get("auto")]
    assert auto and auto[0]["clip"] == "blocked" and auto[0]["auto"] == "nav_blocked"
    await rt.close()


# ---------------------------------------------------------------- POC 11-06:竞品云台、雨刷、按钮


class _竞品云台:
    def __init__(self):
        self.calls: list = []
        self.button = None

    def hal_capabilities(self):
        from types import SimpleNamespace
        return SimpleNamespace(actuators={"strobe": True, "wiper": True, "ptz": True})

    async def ptz(self, pan, tilt):
        self.calls.append(("ptz", pan, tilt))

    async def wiper(self, on, max_s):
        self.calls.append(("wiper", on, max_s))

    def set_button_listener(self, fn):
        self.button = fn


def _命令(p):
    from nexwar_contract.messages import Command
    return Command(command_id="c", task_id="deter-c", kind="deter", issued_at=1, expires_at=2,
                   control_epoch=1, payload=p)


async def test_POC1106_云台雨刷_派到HAL_记事件_能力里有():
    from nexwar_agent.deter import DeterDesk
    hal, ev = _竞品云台(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    assert desk.caps()["outputs"] == ["strobe", "wiper", "ptz"]
    assert await desk.handle(_命令({"output": "ptz", "on": True, "pan": 30, "tilt": -5})) == ""
    assert await desk.handle(_命令({"output": "wiper", "on": True, "max_s": 10})) == ""
    assert hal.calls == [("ptz", 30.0, -5.0), ("wiper", True, 10.0)]
    assert ev[0] == ("deter", {"task_id": "deter-c", "output": "ptz", "on": True,
                               "pan": 30.0, "tilt": -5.0})


async def test_POC1106_按钮按下_记payload_button事件():
    from nexwar_agent.deter import DeterDesk
    hal, ev = _竞品云台(), []
    DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    hal.button("sos")
    hal.button("estop")
    assert ev == [("payload_button", {"button": "sos"}), ("payload_button", {"button": "estop"})]


async def test_POC1106_看见人_云台转过去_朝左的人是负的水平角_没云台不动():
    from nexwar_agent.deter import DeterDesk
    hal, ev = _竞品云台(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    await desk.aim_at(40.0)
    await desk.aim_at(-200.0)
    assert hal.calls == [("ptz", -40.0, 0.0), ("ptz", -160.0, 0.0)], \
        "左 40° → 云台 -40;右 200° = 左 160°"
    assert ev[0] == ("deter", {"output": "ptz", "on": True, "pan": -40.0, "tilt": 0.0,
                               "auto": "person_seen"})
    hal2, ev2 = _有回调的喇叭(), []
    await DeterDesk(hal2, emit=lambda k, d: ev2.append((k, d))).aim_at(10.0)
    assert ev2 == []


# ---------------------------------------- 外审 POC r1 C1:上装急停在机器人本地锁住


class _带急停按钮的狗(SimRobot):
    """竞品上装那种:有急停按钮,HAL 本地锁(这里只记着),站点恢复时解。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.button = None
        self.latched, self.gen = False, 0

    def set_button_listener(self, fn):
        def on(name):
            if name == "estop":
                self.latched, self.gen = True, self.gen + 1
            fn(name)
        self.button = on

    def payload_estop_supported(self):
        return True

    def payload_estop_state(self):
        return self.latched, self.gen

    async def payload_estop_release(self, gen):
        if gen != self.gen:
            return False
        self.latched = False
        return True


async def _急停台(tmp_path):
    broker, c = MemoryBroker(), 钟()
    ears = 耳朵()
    st = MemoryTransport(broker, "site")
    await st.connect()
    await st.subscribe(f"{T.prefix}/#", ears)
    dog = _带急停按钮的狗(now_ms=c, max_vx=1.0, max_wz=1.5, stop_latency_s=0.2, payload=True)
    rt = AgentRuntime(transport=MemoryTransport(broker, "dog"), registration=REG, hal=dog,
                      store_dir=tmp_path, now_ms=c, loaded_map=("m", "1"), boot_id="b",
                      home=Pose.from_xy_yaw(0.0, 0.0), monotonic=lambda: c.mono,
                      odom_identity=True, telemetry_period_ms=100)
    await rt.start()
    await broker.drain()
    return broker, c, ears, dog, rt


async def test_外审POC_C1_上装急停_代理当场中止任务_不等站点叫停(tmp_path):
    broker, c, ears, dog, rt = await _急停台(tmp_path)
    assert ears.by["capabilities"][-1]["tasks"]["estop_release"] == {"latched": False, "gen": 0}
    await rt._on_cmd(_cmd("goto", {"target": MapPose(map_id="m", map_version="1", frame_id="map",
                                                     x=3.0, y=0.0, yaw=0.0).to_wire()}, "g1", c))
    await _跑(rt, broker, n=5, r=dog, c=c)
    assert rt.processor.current is not None and not rt.processor.current.done
    dog.button("estop")
    await _跑(rt, broker, n=20, r=dog, c=c)
    aborted = [e["data"] for e in ears.by.get("event", []) if e["kind"] == "task_aborted"]
    assert aborted and aborted[-1]["task_id"] == "goto-g1", aborted
    assert rt.processor.current is None or rt.processor.current.done
    assert _事件(ears, "payload_button") == [{"button": "estop"}]
    await rt.close()


async def test_外审POC_C1_站点恢复发解锁命令_代理解开上装急停的锁(tmp_path):
    broker, c, ears, dog, rt = await _急停台(tmp_path)
    dog.button("estop")
    await _跑(rt, broker, n=5, r=dog, c=c)
    assert ears.by["capabilities"][-1]["tasks"]["estop_release"] == {"latched": True, "gen": 1}, \
        "锁上了要马上告诉站点(站点恢复时带上这一次的代次)"
    await rt._on_cmd(_cmd("estop_release", {"gen": 1}, "r1", c))
    await broker.drain()
    ack = ears.by["cmd/ack"][-1]
    assert ack["result"] == "accepted", ack
    assert not dog.latched
    # 外审 POC r2 #1:又按了一次;上一条解锁命令重投(同一个号)、或者带旧代次的,都解不开
    dog.button("estop")
    await _跑(rt, broker, n=5, r=dog, c=c)
    await rt._on_cmd(_cmd("estop_release", {"gen": 1}, "r1", c))
    await broker.drain()
    assert ears.by["cmd/ack"][-1]["result"] == "duplicate" and dog.latched
    await rt._on_cmd(_cmd("estop_release", {"gen": 1}, "r2", c))
    await broker.drain()
    ack = ears.by["cmd/ack"][-1]
    assert ack["result"] == "rejected" and dog.latched, ack
    await rt._on_cmd(_cmd("estop_release", {}, "r3", c))
    await broker.drain()
    assert ears.by["cmd/ack"][-1]["result"] == "rejected" and dog.latched, "不带代次的不认"
    await rt.close()


async def test_外审POC_C1_没有上装急停的狗_不报能力_解锁命令回unsupported(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    assert "estop_release" not in ears.by["capabilities"][-1]["tasks"]
    await rt._on_cmd(_cmd("estop_release", {}, "r1", c))
    await broker.drain()
    ack = ears.by["cmd/ack"][-1]
    assert ack["result"] == "rejected" and ack["reason"] == "unsupported", ack
    await rt.close()


async def test_外审POC_r3_断网时按的急停_重连以后马上补报锁住了(tmp_path):
    """codex POC r3 #4:断网期间能力变了,代理把「报过了」先记上,重连时没变化就不再发,
    站点一直以为没锁。"""
    broker, c, ears, dog, rt = await _急停台(tmp_path)
    assert ears.by["capabilities"][-1]["tasks"]["estop_release"] == {"latched": False, "gen": 0}
    broker.disconnect("dog")
    await broker.drain()
    dog.button("estop")
    await _跑(rt, broker, n=5, r=dog, c=c)
    await rt.transport.connect()
    await _跑(rt, broker, n=5, r=dog, c=c)
    assert ears.by["capabilities"][-1]["tasks"]["estop_release"] == {"latched": True, "gen": 1}
    await rt.close()


@pytest.mark.parametrize("path", ["重连", "每拍"])
async def test_外审POC_r4_发能力的时候又按了急停_下一拍照样补报新的代次(tmp_path, path):
    """codex POC r4 #2:重连补报能力那一下又按了急停,发完把新代次记成「报过了」,
    实际发出去的是旧的。"""
    broker, c, ears, dog, rt = await _急停台(tmp_path)
    if path == "重连":
        broker.disconnect("dog")
        await broker.drain()
        dog.button("estop")                                # 断网时按的:第 1 次
        await _跑(rt, broker, n=3, r=dog, c=c)
    real = rt.transport.publish
    armed = [True]

    async def 发(topic, payload, **kw):
        if armed[0] and topic == rt.topics.capabilities:
            armed[0] = False
            dog.button("estop")                            # 这一包已经按代次 1 装好了
            rt._extra_tasks()                              # r5:同时在处理别的命令(对时查询等)
        return await real(topic, payload, **kw)
    rt.transport.publish = 发
    if path == "重连":
        await rt.transport.connect()
    else:
        dog.button("estop")
    await _跑(rt, broker, n=10, r=dog, c=c)
    assert dog.gen == 2
    assert ears.by["capabilities"][-1]["tasks"]["estop_release"] == {"latched": True, "gen": 2}
    await rt.close()


def test_第三档41_HAL说了能念哪几种语言就报tts_langs_不说就不报():
    from types import SimpleNamespace

    from nexwar_agent.deter import DeterDesk

    def hal(langs):
        caps = SimpleNamespace(actuators={"speaker": True})
        h = SimpleNamespace(hal_capabilities=lambda: caps, sound_clips=lambda: (),
                            sound_tts=lambda: True)
        if langs is not None:
            h.sound_tts_langs = lambda: langs
        return h

    assert DeterDesk(hal(["zh", "en"]), emit=lambda *a: None).caps()["tts_langs"] == ["zh", "en"]
    assert "tts_langs" not in DeterDesk(hal(None), emit=lambda *a: None).caps()


class _慢喇叭(_有回调的喇叭):
    """起播要等一下(拉起播放器、等功放):放行前 ``sound`` 卡着。"""

    def __init__(self):
        super().__init__()
        self.go = asyncio.Event()

    def sound_clips(self):
        return ["auto-warn"]

    async def sound(self, clip, max_s):
        if clip == "auto-warn":
            await self.go.wait()
        self.clips.append(clip)


async def test_外审_自动播报起播时来了手动喊话_手动排在后面_优先级不被盖():
    from nexwar_agent.deter import DeterDesk
    hal = _慢喇叭()
    desk = DeterDesk(hal, emit=lambda k, d: None)
    auto = asyncio.ensure_future(desk.auto_sound("auto-warn", priority=40, max_s=30, why="t"))
    await asyncio.sleep(0.05)
    manual = asyncio.ensure_future(desk.handle(_喇叭命令("warn-zh", 60)))
    await asyncio.sleep(0.05)
    hal.go.set()
    assert await auto is True
    assert await manual == ""
    assert hal.clips == ["auto-warn", "warn-zh"], "手动的等自动的起完再放,不同时放两段"
    assert desk.playing()[0] == 60


async def test_外审_自动播报起播时来了停止_停得掉():
    from nexwar_agent.deter import DeterDesk
    from nexwar_contract.messages import Command
    hal = _慢喇叭()
    desk = DeterDesk(hal, emit=lambda k, d: None)
    auto = asyncio.ensure_future(desk.auto_sound("auto-warn", priority=40, max_s=30, why="t"))
    await asyncio.sleep(0.05)
    stop = Command(command_id="s", task_id="deter-s", kind="deter", issued_at=1, expires_at=2,
                   control_epoch=1, payload={"output": "speaker", "on": False, "max_s": 1})
    stopping = asyncio.ensure_future(desk.handle(stop))
    await asyncio.sleep(0.05)
    hal.go.set()
    await auto
    assert await stopping == ""
    assert hal.clips[-1] == "", "停止排在自动起播之后,最后一下是关"
    assert desk.playing() is None


async def test_真机1120_本体前后灯_网页App能直接开关_分前后_开了到点关():
    """11-20:前灯一直亮着、后灯关不了,网页、App 没入口。``light`` 走 HAL 的 front/back/both。"""
    from types import SimpleNamespace

    from nexwar_agent.deter import DeterDesk
    from nexwar_contract.messages import Command

    class 有本体灯:
        def __init__(self):
            self.calls = []

        def hal_capabilities(self):
            return SimpleNamespace(actuators={"light": True})

        async def light(self, channel, on):
            self.calls.append((channel, on))
    hal, ev = 有本体灯(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append(d))

    def cmd(p):
        return Command(command_id="c", task_id="t", kind="deter", issued_at=1, expires_at=2,
                       control_epoch=1, payload=p)
    assert desk.caps() == {"outputs": ["light"], "max_s": 600.0,
                           "light_sides": ["front", "back"]}
    assert await desk.handle(cmd({"output": "light", "on": False, "side": "back"})) == ""
    assert await desk.handle(cmd({"output": "light", "on": False})) == ""
    assert hal.calls == [("back", False), ("both", False)]
    assert await desk.handle(cmd({"output": "light", "on": True, "max_s": 0.05,
                                  "side": "front"})) == ""
    await asyncio.sleep(0.15)
    assert hal.calls[-2:] == [("front", True), ("front", False)], "到点自己关"
    assert ev[-1] == {"output": "light", "on": False, "side": "front", "ended": "timeout"}
    assert await desk.handle(cmd({"output": "light", "on": True, "max_s": 0.05})) == ""
    assert await desk.handle(cmd({"output": "light", "on": False})) == ""
    await asyncio.sleep(0.15)
    assert hal.calls[-2:] == [("both", True), ("both", False)], "关了就撤掉到点关,不再多关一次"
    assert (await desk.handle(cmd({"output": "light", "on": False, "side": "left"}))) \
        .startswith("payload")


async def test_真机1120_喊话慢_3秒内先回执_后台做完照常_做不成报ended_failed(monkeypatch):
    """11-20:喊话回执超过 10 s,站点回 504。慢的先收下,后台失败走「喊话没放出来」。"""
    from nexwar_agent import deter as dm
    from nexwar_agent.deter import DeterDesk
    monkeypatch.setattr(dm, "SPEAK_ACK_S", 0.05)
    gate = asyncio.Event()

    class 慢喇叭(_有回调的喇叭):
        async def sound(self, clip, max_s):
            await gate.wait()
            if self.fail:
                raise RuntimeError(self.fail)
            self.clips.append(clip)
    hal, ev = 慢喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    t0 = asyncio.get_running_loop().time()
    assert await desk.handle(_喇叭命令("tts:zh:请离开", 90)) == ""
    assert asyncio.get_running_loop().time() - t0 < 1.0, "不等合成"
    assert ev[-1][1]["on"] is True and desk.playing() is not None
    hal.fail = "竞品主控的播音程序没连上"
    gate.set()
    for _ in range(50):                                   # 后台起播的结果传回来要几轮事件循环
        await asyncio.sleep(0.01)
        if ev[-1][1].get("ended"):
            break
    assert ev[-1][1] == {"task_id": "deter-c", "output": "speaker", "on": False,
                         "ended": "failed", "reason": "竞品主控的播音程序没连上"}
    assert desk.playing() is None
    gate.clear()
    hal.fail = "aplay 不在"

    async def 快坏(clip, max_s):
        raise RuntimeError("aplay 不在")
    hal.sound = 快坏
    why = await desk.handle(_喇叭命令("warn-zh", 90, "c2"))
    assert why.startswith("device:"), "快的错照旧拒收"


async def test_真机1125_站点说放不放跟人有关的自动话术_能力里报_起来时不放(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    assert ears.by["capabilities"][-1]["tasks"]["auto_voice"] == {"person": False}, "起来时不喊"
    await rt._on_cmd(_cmd("auto_voice", {"person": True}, "v1", c))
    await broker.drain()
    assert ears.by["cmd/ack"][-1]["result"] == "accepted"
    assert rt.autovoice.person is True
    assert ears.by["capabilities"][-1]["tasks"]["auto_voice"] == {"person": True}, "变了马上报"
    await rt._on_cmd(_cmd("auto_voice", {"person": "yes"}, "v2", c))
    await broker.drain()
    assert ears.by["cmd/ack"][-1]["result"] == "rejected"
    await rt.close()


class _假链路:
    def __init__(self, tmp_path, *, fail=""):
        self.tmp, self.fail, self.up = tmp_path, fail, []

    async def fetch(self, clip):
        if self.fail:
            raise RuntimeError(self.fail)
        p = self.tmp / f"talk-{clip[5:]}.wav"
        p.write_bytes(b"RIFF")
        return p

    async def upload(self, clip, data):
        if self.fail:
            raise RuntimeError(self.fail)
        self.up.append((clip, data[:4]))


async def test_1_1_4_接了站点的录音才报talk和mic_放录音先拉再放_听回话录了传回去(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    tid = "0123456789abcdef"
    sp = {"output": "speaker", "on": True, "max_s": 35, "clip": f"talk:{tid}", "priority": 60}
    ack = await _发(rt, broker, ears, sp, "t0", c)
    assert ack["result"] == "rejected" and ack["reason"] == "unsupported", "没接站点不认 talk:"
    mic = {"output": "mic", "on": True, "max_s": 5, "clip": f"talk:{tid}"}
    assert (await _发(rt, broker, ears, mic, "t1", c))["reason"] == "unsupported"
    rt.deter.talk = link = _假链路(tmp_path)
    caps = rt.deter.caps()
    assert caps["talk"] is True and "mic" in caps["outputs"]
    ack = await _发(rt, broker, ears, sp, "t2", c)
    assert ack["result"] == "accepted", ack
    assert dog.deter_clip == f"talk:{tmp_path}/talk-{tid}.wav"
    ack = await _发(rt, broker, ears, mic, "t3", c)
    assert ack["result"] == "accepted", ack
    for _ in range(5):
        await asyncio.sleep(0)
    assert link.up == [(f"talk:{tid}", b"RIFF")] and dog.recorded_s == 5.0
    await _跑(rt, broker, n=2, r=dog, c=c)
    ev = _事件(ears)
    assert {"task_id": "deter-t3", "output": "mic", "on": False, "ended": "done",
            "clip": f"talk:{tid}"} in ev
    await rt.close()


async def test_1_1_4_拉不下来回设备的错_传不上记一条失败(tmp_path):
    broker, c, ears, dog, rt = await _台(tmp_path)
    rt.deter.talk = _假链路(tmp_path, fail="站点不给这段录音(HTTP 404)")
    ack = await _发(rt, broker, ears, {"output": "speaker", "on": True, "max_s": 35,
                                       "clip": "talk:0123456789abcdef", "priority": 60}, "f1", c)
    assert ack["result"] == "rejected" and "HTTP 404" in ack["reason"], ack
    ack = await _发(rt, broker, ears, {"output": "mic", "on": True, "max_s": 5,
                                       "clip": "talk:0123456789abcdef"}, "f2", c)
    assert ack["result"] == "accepted"
    for _ in range(5):
        await asyncio.sleep(0)
    await _跑(rt, broker, n=2, r=dog, c=c)
    [e] = [e for e in _事件(ears) if e.get("ended") == "failed" and e["output"] == "mic"]
    assert "HTTP 404" in e["reason"]
    await rt.close()


async def test_外审1_1_第10条_录音下得慢_期间放了别的_下完不再放(monkeypatch, tmp_path):
    from nexwar_agent import deter as dm
    from nexwar_agent.deter import DeterDesk
    monkeypatch.setattr(dm, "SPEAK_ACK_S", 0.05)
    gate = asyncio.Event()

    class 慢链路(_假链路):
        async def fetch(self, clip):
            await gate.wait()
            return await super().fetch(clip)

    class 喇叭(_有回调的喇叭):
        async def sound(self, clip, max_s):
            self.clips.append(clip)
    hal, ev = 喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    desk.talk = 慢链路(tmp_path)
    assert await desk.handle(_喇叭命令("talk:0123456789abcdef", 60, "t1")) == ""
    assert hal.clips == [], "还在下"
    assert await desk.handle(_喇叭命令("warn-zh", 90, "t2")) == ""
    assert hal.clips == ["warn-zh"]
    gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert hal.clips == ["warn-zh"], "下完了也不放:已经被后来的喇叭指令取代"


async def test_外审1_1_第2轮_10_旧录音下载失败_不清掉后来在放的高优先级(monkeypatch, tmp_path):
    from nexwar_agent import deter as dm
    from nexwar_agent.deter import DeterDesk
    monkeypatch.setattr(dm, "SPEAK_ACK_S", 0.05)
    gate = asyncio.Event()

    class 坏链路(_假链路):
        async def fetch(self, clip):
            await gate.wait()
            raise OSError("下载超时")

    class 喇叭(_有回调的喇叭):
        async def sound(self, clip, max_s):
            self.clips.append(clip)
    hal, ev = 喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    desk.talk = 坏链路(tmp_path)
    assert await desk.handle(_喇叭命令("talk:0123456789abcdef", 60, "t1")) == ""
    assert await desk.handle(_喇叭命令("warn-zh", 90, "t2")) == ""
    gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert desk.playing() is not None and desk.playing()[0] == 90, "90 那段还在放"
    assert await desk.handle(_喇叭命令("hello-zh", 50, "t3")) == "busy"
    assert not [d for k, d in ev if d.get("task_id") == "t1" and d.get("ended") == "failed"]


async def test_外审1_1_第4轮_4_起播慢_期间关了喇叭_最后是关的(monkeypatch, tmp_path):
    from nexwar_agent import deter as dm
    from nexwar_agent.deter import DeterDesk
    monkeypatch.setattr(dm, "SPEAK_ACK_S", 0.05)
    gate = asyncio.Event()

    class 慢喇叭(_有回调的喇叭):
        async def sound(self, clip, max_s):
            if clip.startswith("talk:"):
                await gate.wait()                     # 等功放、起播放器
            self.clips.append(clip)
    hal, ev = 慢喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    desk.talk = _假链路(tmp_path)
    assert await desk.handle(_喇叭命令("talk:0123456789abcdef", 60, "t1")) == ""
    for _ in range(5):
        await asyncio.sleep(0)
    from nexwar_contract.messages import Command
    off = asyncio.ensure_future(desk.handle(Command(
        command_id="t2", task_id="deter-t2", kind="deter", issued_at=1, expires_at=2,
        control_epoch=1, payload={"output": "speaker", "on": False, "priority": 60})))
    await asyncio.sleep(0.1)
    gate.set()
    await off
    for _ in range(5):
        await asyncio.sleep(0)
    assert hal.clips[-1] == "", f"最后生效的是关:{hal.clips}"
    # 还没起播就被取代的:排到时不做
    gate.clear()
    assert await desk.handle(_喇叭命令("talk:fedcba9876543210", 60, "t3")) == ""
    assert await desk.handle(_喇叭命令("warn-zh", 90, "t4")) == ""
    gate.set()
    for _ in range(10):
        await asyncio.sleep(0)
    assert hal.clips[-1] == "warn-zh", hal.clips


async def test_外审1_1_第5轮_3_旧的一段放完_不清掉已接受还在下载的手动喊话(monkeypatch, tmp_path):
    from nexwar_agent import deter as dm
    from nexwar_agent.deter import DeterDesk
    monkeypatch.setattr(dm, "SPEAK_ACK_S", 0.05)
    gate = asyncio.Event()

    class 慢链路(_假链路):
        async def fetch(self, clip):
            await gate.wait()
            return await super().fetch(clip)

    class 喇叭(_有回调的喇叭):
        def sound_clips(self):
            return ("hello-zh", "warn-zh")
    hal, ev = 喇叭(), []
    desk = DeterDesk(hal, emit=lambda k, d: ev.append((k, d)))
    desk.talk = 慢链路(tmp_path)
    assert await desk.handle(_喇叭命令("warn-zh", 30, "t0")) == ""
    assert hal.clips == ["warn-zh"]
    assert await desk.handle(_喇叭命令("talk:0123456789abcdef", 60, "t1")) == ""
    hal.listener(True, "放完了")                    # 旧的 warn-zh 自然放完
    assert desk.playing() is not None and desk.playing()[0] == 60, "手动那条的占用还在"
    assert await desk.auto_sound("hello-zh", priority=40, max_s=10, why="person") is False
    gate.set()
    for _ in range(10):
        await asyncio.sleep(0)
    assert hal.clips[-1].startswith("talk:"), f"手动录音照样放出来:{hal.clips}"
    hal.listener(True, "放完了")                    # 这回是它自己放完
    assert desk.playing() is None
    assert ev[-1][1].get("ended") == "done"


async def test_外审1_1_第12轮_1_下载慢_优先级从起播时刻算_准备超时不放(monkeypatch, tmp_path):
    """收下第 3 秒、第 20 秒才起播的 35 秒喊话:第 39 秒的低优先级自动话术不能截它;
    第 55 秒(起播 + 35)以后才放开。准备超过 PREP_S 还没起播的:不放、报 failed、放开优先级。"""
    from nexwar_agent import deter
    monkeypatch.setattr(deter, "SPEAK_ACK_S", 0.001)
    clock = [0.0]
    gate = asyncio.Event()

    class 喇叭(_有回调的喇叭):
        def sound_clips(self):
            return ["distance"]

    class 慢链路(_假链路):
        async def fetch(self, clip):
            await gate.wait()
            return await super().fetch(clip)
    hal, ev = 喇叭(), []
    desk = deter.DeterDesk(hal, emit=lambda k, d: ev.append((k, d)), monotonic=lambda: clock[0])
    desk.talk = 慢链路(tmp_path)

    def 命令(cid):
        c = _喇叭命令("talk:0123456789abcdef", 60, cid)
        c.payload["max_s"] = 35
        return c

    job = asyncio.ensure_future(desk.handle(命令("a")))
    await asyncio.sleep(0)
    clock[0] = 3.0
    assert await job == ""
    clock[0] = 20.0
    gate.set()
    for _ in range(50):                                   # 起播完成、优先级按起播时刻重算
        await asyncio.sleep(0.01)
        if desk._started_gen == desk._speak_gen:
            break
    assert hal.clips and hal.clips[-1].startswith("talk:")
    assert desk.playing() == (60, 55.0)
    clock[0] = 39.0
    assert await desk.auto_sound("distance", priority=40, max_s=15, why="t") is False, \
        "起播才 19 秒:低优先级的自动话术不能截"
    clock[0] = 54.0
    assert await desk.auto_sound("distance", priority=40, max_s=15, why="t") is False
    clock[0] = 55.5
    assert await desk.auto_sound("distance", priority=40, max_s=15, why="t") is True, \
        "起播 + 35 秒以后放开"
    # 准备超时
    gate.clear()
    n = len(hal.clips)
    clock[0] = 100.0
    job = asyncio.ensure_future(desk.handle(命令("b")))
    await asyncio.sleep(0)
    assert await job == ""
    clock[0] = 100.0 + deter.PREP_S + 1
    gate.set()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if any(d.get("ended") == "failed" for _, d in ev):
            break
    assert len(hal.clips) == n, "准备超时:不放"
    assert any(d.get("ended") == "failed" and "准备" in d.get("reason", "") for _, d in ev)
    assert desk.playing() is None, "放开优先级"


async def test_外审1_1_第13轮_1_HAL起播卡着_也算准备截止(monkeypatch, tmp_path):
    """到点取消起播、关一次喇叭、报 failed、放开优先级;取消掉的不会晚起播。"""
    from nexwar_agent import deter
    monkeypatch.setattr(deter, "SPEAK_ACK_S", 0.001)
    clock = [0.0]
    stuck = asyncio.Event()

    class 慢起播(_有回调的喇叭):
        async def sound(self, clip, max_s):
            if clip:
                await stuck.wait()                         # 等功放、连主控……一直起不来
            self.clips.append(clip)
    hal, ev = 慢起播(), []
    desk = deter.DeterDesk(hal, emit=lambda k, d: ev.append((k, d)), monotonic=lambda: clock[0])
    desk.talk = _假链路(tmp_path)
    c = _喇叭命令("talk:0123456789abcdef", 60, "a")
    c.payload["max_s"] = 35
    assert await desk.handle(c) == ""
    await asyncio.sleep(0.05)
    assert desk.playing() is not None, "准备期间占着"
    clock[0] = deter.PREP_S + 1
    for _ in range(30):
        await asyncio.sleep(0.05)
        if any(d.get("ended") == "failed" for _, d in ev):
            break
    assert any(d.get("ended") == "failed" and "准备" in d.get("reason", "") for _, d in ev)
    assert hal.clips == [""], "到点取消起播、再关一次喇叭"
    assert desk.playing() is None, "放开优先级"
    stuck.set()
    await asyncio.sleep(0.05)
    assert hal.clips == [""], "取消掉的那次不会晚起播"


async def test_外审1_1_第18轮_1_录音下载卡着_也算准备截止_到点放开优先级(monkeypatch, tmp_path):
    """下载、转码也在准备截止里:到点取消下载、报 failed、放开优先级。"""
    from nexwar_agent import deter
    monkeypatch.setattr(deter, "SPEAK_ACK_S", 0.001)
    clock = [0.0]
    stuck = asyncio.Event()
    cancelled = []

    class 慢链路(_假链路):
        async def fetch(self, clip):
            try:
                await stuck.wait()                         # 查域名卡着、站点一点一点慢慢给
            except asyncio.CancelledError:
                cancelled.append(clip)
                raise
            return await super().fetch(clip)
    hal, ev = _有回调的喇叭(), []
    desk = deter.DeterDesk(hal, emit=lambda k, d: ev.append((k, d)), monotonic=lambda: clock[0])
    desk.talk = 慢链路(tmp_path)
    assert await desk.handle(_喇叭命令("talk:0123456789abcdef", 60, "a")) == ""
    await asyncio.sleep(0.05)
    assert desk.playing() is not None, "下载期间占着"
    clock[0] = deter.PREP_S + 1
    for _ in range(30):
        await asyncio.sleep(0.05)
        if any(d.get("ended") == "failed" for _, d in ev):
            break
    assert any(d.get("ended") == "failed" and "没下完" in d.get("reason", "") for _, d in ev), ev
    assert cancelled == ["talk:0123456789abcdef"], "到点取消下载"
    assert desk.playing() is None, "放开优先级"
    stuck.set()
    await asyncio.sleep(0.05)
    assert hal.clips == [], "取消掉的那段不会晚放"


async def test_外审1_1_第18轮_1_站点一点一点慢慢给录音_整次有截止_卡着的线程有上限(
        monkeypatch, tmp_path):
    import threading
    import time as _t
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from nexwar_agent import talk
    from nexwar_agent.talk import TalkError, TalkLink

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            try:
                for _ in range(40):                       # 每次读都有字节到:套接字超时拦不住
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    _t.sleep(0.05)
            except OSError:
                pass

        def log_message(self, *a):
            pass
    monkeypatch.setattr(talk, "FETCH_S", 0.3)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    link = TalkLink(f"http://127.0.0.1:{srv.server_port}", None, tmp_path / "w")
    t0 = _t.monotonic()
    with pytest.raises(TalkError, match="没拉完"):
        await link.fetch("talk:0123456789abcdef")
    assert _t.monotonic() - t0 < 0.9, "整次拉一段也有截止"
    for _ in range(talk.MAX_FETCH_HUNG):                  # 线程掐不断:占满名额
        assert link._slots.acquire(blocking=False)
    with pytest.raises(TalkError, match="卡着"):
        await link.fetch("talk:fedcba9876543210")
    for _ in range(talk.MAX_FETCH_HUNG):
        link._slots.release()
    srv.shutdown()
    srv.server_close()


async def test_外审1_1_第19轮_2_站点给的录音半截就断了_不转不放(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from nexwar_agent.talk import TalkError, TalkLink

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            self.send_response(200)
            if "fedcba" not in self.path:
                self.send_header("Content-Length", "1000")     # 说 1000,只给 500 就断
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"\0" * 500)
            self.wfile.flush()
            self.close_connection = True

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    link = TalkLink(f"http://127.0.0.1:{srv.server_port}", None, tmp_path / "w")
    try:
        with pytest.raises(TalkError, match="没拉完"):
            await link.fetch("talk:0123456789abcdef")
        with pytest.raises(TalkError, match="多长"):
            await link.fetch("talk:fedcba9876543210")       # 不说多长:没法知道拉没拉全
        assert list((tmp_path / "w").iterdir()) == [], "半截的不落盘、不转码"
    finally:
        srv.shutdown()
        srv.server_close()


async def test_外审1_1_第19轮_1_排队的下载被取消_名额照样还回来(monkeypatch, tmp_path):
    """线程池忙、下载还在排队时到点取消:那次的名额不能丢,线程空了以后照样能拉。"""
    import concurrent.futures
    import contextlib
    import threading

    from nexwar_agent import talk
    from nexwar_agent.talk import TalkError, TalkLink

    loop = asyncio.get_running_loop()
    busy = threading.Event()
    gate = threading.Event()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    pool.submit(busy.wait, 5)                           # 公用线程池被别的活占满
    link = TalkLink("http://127.0.0.1:9", None, tmp_path / "w")

    def 卡着拉(tid):
        gate.wait(5)
        raise TalkError("站点不给")
    monkeypatch.setattr(link, "_get", 卡着拉)
    try:
        for clip in ("talk:0123456789abcdef", "talk:0123456789abcde0"):
            t = asyncio.ensure_future(link.fetch(clip))
            await asyncio.sleep(0.05)
            t.cancel()                                  # 喇叭准备到点
            with contextlib.suppress(asyncio.CancelledError):
                await t
        with pytest.raises(TalkError, match="卡着"):
            await link.fetch("talk:0123456789abcde2")   # 还卡着的时候:卡着的线程仍有上限
        gate.set()
        busy.set()
        for _ in range(40):
            await asyncio.sleep(0.05)
            if link._slots._value == talk.MAX_FETCH_HUNG:
                break
        with pytest.raises(TalkError, match="站点不给"):
            await link.fetch("talk:0123456789abcde1")    # 不是「前面拉的录音还卡着」
    finally:
        gate.set()
        busy.set()


async def test_扫一遍1_1_机器人写录音写到一半盘满_不留src文件(monkeypatch, tmp_path):
    from pathlib import Path

    from nexwar_agent.talk import TalkLink
    link = TalkLink("http://127.0.0.1:9", None, tmp_path / "w")
    monkeypatch.setattr(link, "_get", lambda tid: b"x" * 1000)
    real = Path.write_bytes

    def 半截(self, data):
        if self.suffix == ".src":
            real(self, data[:100])
            raise OSError(28, "No space left on device")
        return real(self, data)
    monkeypatch.setattr(Path, "write_bytes", 半截)
    with pytest.raises(OSError):
        await link.fetch("talk:0123456789abcdef")
    assert list((tmp_path / "w").iterdir()) == []
