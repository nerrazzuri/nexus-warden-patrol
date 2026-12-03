"""W41 全局重定位接进代理:能力里报 ``relocalize.global``;``relocalize {global: true}`` 自动找
位置、请定位器按它重定位;定位器自信地锁错了(仿真定位器加偏移)→ 点云套图核出来、按对的那处
重定位;认不出就标不可信、等人。真代理 + 仿真狗 + 仿真定位器(真本机桥);墙那一层用射线仿真。"""

from __future__ import annotations

import asyncio
import math

import numpy as np
import pytest
from test_globalloc import RES, _房间, _扫, 不对称
from test_relocalize import _ack, _goto, _事件, _遥测
from test_runtime_localizer import _候选不等时间, 台子  # noqa: F401 - 夹具(autouse)跟着用
from test_runtime_maps import _cmd

from nexwar_agent.globalloc import GlobalLoc

TRUE = (3.0, 3.0, 0.4)


class 假视图:
    """只给墙那一层;外审 R3 / 复查 N1、N5 要的「攒点云时狗在哪」「最新里程」跟着仿真狗走
    (= 攒完没动)。"""

    def __init__(self, pts, dog=None):
        self.pts = pts
        self.dog = dog

    def wall_scan(self, *, since=-math.inf):
        return None if self.pts is None else list(self.pts)

    def _here(self):
        d = self.dog
        return (d.x, d.y, d.yaw) if d is not None else None

    @property
    def wall_pose(self):
        return self._here()

    @property
    def odom(self):
        return [(0.0, self._here())] if self.dog is not None else []


async def _慢慢偏到(t, dx, dy):
    """定位器的错一点点攒出来(每拍不到 0.05 m,低于运动学 FATAL 的速度上限),之后稳稳地错。

    Phase 1 之后,一帧里跳出几米 = 不可解释的物理跳变 → 锁存、等人;这些用例测的是点云套图抓住
    「稳稳地错」的那一路(原来直接改 ``offset``,现在慢慢改)。

    先等起步那次设位置之后的点云核对(后台线程)算完:不然它在偏的半路上核出「错了」,把按点云重定位的
    次数先用掉。"""
    await _拍到(t, lambda: not t.rt._running(t.rt._scan_job))
    n = max(1, math.ceil(math.hypot(dx, dy) / 0.05))
    t.loc.drift_per_step = (dx / n, dy / n)
    await t.拍(n)
    t.loc.drift_per_step = (0.0, 0.0)


def _写图(d, occ):
    d.mkdir(parents=True, exist_ok=True)
    img = np.where(np.flipud(occ), 0, 254).astype(np.uint8)
    h, w = occ.shape
    (d / "floor.pgm").write_bytes(b"P5\n%d %d\n255\n" % (w, h) + img.tobytes())
    (d / "floor.yaml").write_text(f"resolution: {RES}\norigin: [0.0, 0.0, 0.0]\nnegate: 0\n"
                                  "occupied_thresh: 0.65\nfree_thresh: 0.196\n")


@pytest.fixture
async def 台(tmp_path):
    t = await 台子().起(tmp_path)
    t.dog.teleport(*TRUE)
    occ, _ = _房间(extra=不对称)
    _写图(tmp_path / "map", occ)
    t.view = 假视图(_扫(occ, *TRUE, noise=0.02), t.dog)
    t.rt.globalloc = GlobalLoc(t.view)
    t.rt.globalloc.set_map(("m", "1"), tmp_path / "map")
    t.occ = occ
    yield t
    await t.收()


async def test_能力报能自动找位置_命令找到_请定位器按它重定位(台):
    t = 台
    await t.连()
    await t.rt._publish_caps()
    await t.broker.drain()
    assert t.ears.by["capabilities"][-1]["tasks"]["relocalize"]["global"] is True
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    a = _ack(t.ears)
    assert a["result"] == "accepted", a
    assert a["data"]["fit"] > 0.7 and len(a["data"]["candidates"]) >= 1
    r = t.loc.relocs[-1]
    assert math.hypot(r.x - TRUE[0], r.y - TRUE[1]) < 0.15 and r.sigma_xy == pytest.approx(0.3)
    ev = _事件(t.ears, "relocalized")[-1]
    assert ev["source"] == "global" and ev["fit"] > 0.7


async def test_命令_认不出_说原因_不请定位器(台):
    t = 台
    await t.连()
    t.view.pts = None
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and "not_found" in a["reason"] and "点云" in a["reason"], a
    t.view.pts = [(1.0, 0.0)] * 3
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r2", t.c))
    await t.拍(1)
    assert "太少" in _ack(t.ears)["reason"]
    await t.rt._on_cmd(_cmd("relocalize", {"global": 1}, "r3", t.c))
    await t.拍(1)
    assert "global 只能是 true" in _ack(t.ears)["reason"]
    assert t.loc.relocs[t.relocs0:] == []


async def test_定位器自信地锁错了_核出来_按对的那处重定位(台):
    t = 台
    await t.连()
    t.rt._conflict_next = math.inf      # 测的是稳下来后的点云核对(工单 10 的两处核对另有测试)
    await _慢慢偏到(t, -3.0, 2.0)                         # 定位器报到 3.6 m 外,还说可信
    await t.拍(15)
    await t.rt._scan_check(-math.inf)
    await t.拍(2)
    wrong = _事件(t.ears, "loc_wrong_solution")
    assert wrong and wrong[-1]["fit"] < 0.5 and "reloc" in wrong[-1], wrong
    r = t.loc.relocs[-1]
    assert math.hypot(r.x - TRUE[0], r.y - TRUE[1]) < 0.15 and not r.human


async def test_定位器给的对_核了不动(台):
    t = 台
    await t.连()
    await t.rt._scan_check(-math.inf)
    await t.拍(2)
    assert not _事件(t.ears, "loc_wrong_solution") and t.loc.relocs[t.relocs0:] == []
    assert t.rt.parts.nav.anchor.scan_disagree == ""


async def test_锁错了又认不出对的那处_标不可信_等人设位置(台):
    t = 台
    occ, free = _房间(w=10.0, h=10.0)                    # 对称的空房间
    _写图(t.tmp / "sym", occ)
    t.rt.globalloc.set_map(("m", "1"), t.tmp / "sym")
    t.dog.teleport(5.0, 5.0, 0.3)
    t.view.pts = _扫(occ, 5.0, 5.0, 0.3)
    await t.连()
    t.rt._conflict_next = math.inf      # 测的是全图也认不出那条路(工单 10 的两处核对另有测试)
    await _慢慢偏到(t, -2.0, -1.5)
    await t.拍(15)
    await t.rt._scan_check(-math.inf)
    await t.拍(2)
    anchor = t.rt.parts.nav.anchor
    assert "请重新设位置" in anchor.scan_disagree and t.loc.relocs[t.relocs0:] == []
    assert anchor.why_not(True) == anchor.scan_disagree
    assert _事件(t.ears, "loc_wrong_solution")[-1]["stuck"] is True
    await t.rt._on_cmd(_cmd("relocalize", {"x": 5.0, "y": 5.0, "yaw": 0.3}, "r1", t.c))
    await t.拍(2)
    assert anchor.scan_disagree == "", "人给了位置:点云套图的结论作废"


async def test_工单10_人给错了3点5米_定位器自己回对了_点云核出来信定位器_不用等人(台):
    """2026-10-28 3z.18:设错 3 m(超过核对的线)后代理一直「人给的位置跟定位器稳住的地方差
    3.0 m:请重新设位置」,
    定位器那边 σ 已回到 0.1。拿点云在两处各套一次图,哪处贴合度高信哪处。"""
    t = 台
    t.loc.reloc_basin_m = 10.0                       # 仿真:给错了定位器也能自己回到真实位置
    await t.连()
    # 原来给错 4 m。Phase 1 起,收敛到离给的位置超过「核对线 + 暂定余量」(约 3.8 m)= 严重异常锁存、
    # 等人重设(test_loc_fatal 管);这里测核对线以内的那一段(现场 10-28 是 3 m),给错 3.5 m
    await t.rt._on_cmd(_cmd("relocalize", {"x": TRUE[0] + 3.5, "y": TRUE[1], "yaw": TRUE[2]},
                            "r1", t.c))
    anchor = t.rt.parts.nav.anchor
    said: list[str] = []
    real_off = anchor._off_anchor

    def off(new):
        why = real_off(new)
        said.append(why)
        return why
    anchor._off_anchor = off           # 记下判没判过「对不上」(核对可能同一拍就解开,事后看不到)
    for _ in range(60):
        await t.拍(1)
        if anchor.ok(True):
            break
    assert any("请重新设位置" in w for w in said), "先是判了对不上(原来的样子)"
    assert anchor.ok(True), anchor.why_not(True)
    await t.拍(2)
    ev = _事件(t.ears, "loc_conflict_resolved")
    assert ev and ev[-1]["trust"] == "localizer" and ev[-1]["fit_localizer"] > ev[-1]["fit_given"]
    assert t.loc.relocs[-1].human, "没替人另请重定位:信的是定位器现在的位置"


@pytest.mark.xfail(strict=True, reason=(
    "已知回退(Phase 2 评审登记,归 Phase 4):人给错约 3.8 m 以上、定位器自己收敛回对的地方,Phase 1 起按"
    "严重异常锁存、等人重设;原来点云核出来就信定位器。Phase 4 要分开「候选收敛到先验范围外 → 拒候选、"
    "扩大搜索或求助」与「物理上不可能的位姿变化 → FATAL」,不靠放大 3.8 m 门槛"))
async def test_工单10_人给错了4米_定位器自己回对了_点云核出来信定位器_不用等人(台):
    """2026-10-28 3z.18:设错 3 m(超过核对的线)后代理一直「人给的位置跟定位器稳住的地方差
    3.0 m:请重新设位置」,
    定位器那边 σ 已回到 0.1。拿点云在两处各套一次图,哪处贴合度高信哪处。"""
    t = 台
    t.loc.reloc_basin_m = 10.0                       # 仿真:给错了定位器也能自己回到真实位置
    await t.连()
    await t.rt._on_cmd(_cmd("relocalize", {"x": TRUE[0] + 4.0, "y": TRUE[1], "yaw": TRUE[2]},
                            "r1", t.c))
    anchor = t.rt.parts.nav.anchor
    said: list[str] = []
    real_off = anchor._off_anchor

    def off(new):
        why = real_off(new)
        said.append(why)
        return why
    anchor._off_anchor = off           # 记下判没判过「对不上」(核对可能同一拍就解开,事后看不到)
    for _ in range(60):
        await t.拍(1)
        if anchor.ok(True):
            break
    assert any("请重新设位置" in w for w in said), "先是判了对不上(原来的样子)"
    assert anchor.ok(True), anchor.why_not(True)
    await t.拍(2)
    ev = _事件(t.ears, "loc_conflict_resolved")
    assert ev and ev[-1]["trust"] == "localizer" and ev[-1]["fit_localizer"] > ev[-1]["fit_given"]
    assert t.loc.relocs[-1].human, "没替人另请重定位:信的是定位器现在的位置"


# ------------------------------------------------------------ W68 开机自己找位置(用户 11-02)


def _乱点(n=400, seed=3):
    """跟图上哪儿都对不上的点云(机器人不在这张图上)。"""
    rs = np.random.default_rng(seed)
    a, d = rs.uniform(0, 2 * math.pi, n), rs.uniform(1.0, 6.0, n)
    return list(zip((d * np.cos(a)).tolist(), (d * np.sin(a)).tolist(), strict=True))


async def _没初值地连上(t):
    t.loc.need_init = True
    assert await t.loc.connect(), t.loc.error
    await t.拍(3)


async def _拍到(t, ok, *, wall_s: float = 30.0) -> None:
    """易用性 37 用户 11-27 轮:找位置在线程里算(``asyncio.to_thread``),三套测试一起跑、机器卡的时候
    固定拍数等不到它算完 —— 一拍一拍推,每拍多让线程 20 ms,直到 ``ok()`` 或墙钟 ``wall_s`` 秒。"""
    import time
    end = time.monotonic() + wall_s
    while not ok() and time.monotonic() < end:
        await t.拍(1)
        await asyncio.sleep(0.02)


async def test_W68_开机没有初值_自己找位置_请定位器按它重定位_之后可信(台):
    t = 台
    await _没初值地连上(t)
    assert "等人给初始位置" in _遥测(t.ears).loc["reason"]
    await t.拍(60)
    await _拍到(t, lambda: t.loc.relocs and _事件(t.ears, "relocalized"))
    assert len(t.loc.relocs) == 1, t.loc.relocs
    r = t.loc.relocs[-1]
    assert math.hypot(r.x - TRUE[0], r.y - TRUE[1]) < 0.15 and not r.human
    ev = _事件(t.ears, "relocalized")[-1]
    assert ev["source"] == "auto_global" and ev["fit"] > 0.7
    await t.拍(20)
    assert _遥测(t.ears).loc["reason"] == ""


async def test_W68_开机自己找_不在地图上_报位置偏差过大_导航不许起飞_三次后不再找(台):
    t = 台
    t.view.pts = _乱点()
    await _没初值地连上(t)
    await t.拍(60)
    assert t.loc.relocs == []
    nf = _事件(t.ears, "loc_not_found")
    assert nf and nf[-1]["cause"] == "off_map", nf
    reason = _遥测(t.ears).loc["reason"]
    assert "位置偏差过大" in reason and "可能不在地图上" in reason, reason
    await t.rt._on_cmd(_goto(4.0, 3.0, "g1", t.c))
    await t.拍(40)
    failed = _事件(t.ears, "task_failed")
    assert failed and "定位" in failed[-1]["reason"], t.ears.by.get("event")
    assert math.hypot(t.dog.x - TRUE[0], t.dog.y - TRUE[1]) < 0.01, "没动"
    await t.拍(10 * 200)                                  # 200 秒:最多再找两次
    assert len(_事件(t.ears, "loc_not_found")) == 3
    assert "请到场设位置" in _遥测(t.ears).loc["reason"]
    assert t.loc.relocs == []


async def test_W68_开机自己找_几处差不多像_说无法确定_不请定位器(台):
    t = 台
    occ, _ = _房间(w=10.0, h=10.0)                        # 对称的空房间
    _写图(t.tmp / "sym", occ)
    t.rt.globalloc.set_map(("m", "1"), t.tmp / "sym")
    t.dog.teleport(5.0, 5.0, 0.3)
    t.view.pts = _扫(occ, 5.0, 5.0, 0.3)
    await _没初值地连上(t)
    await t.拍(60)
    await _拍到(t, lambda: _事件(t.ears, "loc_not_found"))
    assert t.loc.relocs == []
    nf = _事件(t.ears, "loc_not_found")
    assert nf and nf[-1]["cause"] == "ambiguous", nf
    assert "无法确定" in _遥测(t.ears).loc["reason"]


async def test_W68_找位置时还没有点云_不算一次_有了再找(台):
    t = 台
    pts, t.view.pts = t.view.pts, None
    await _没初值地连上(t)
    await t.拍(60)
    assert t.loc.relocs == [] and not _事件(t.ears, "loc_not_found")
    t.view.pts = pts
    await t.拍(80)
    assert len(t.loc.relocs) == 1


async def test_W68_有初值但对不上_不等30秒_几秒内就自己找(台):
    t = 台
    await t.连()
    await t.拍(120)                                       # 稳下来后那次点云核对先核完
    t.loc.paused = 10 ** 6                                # 定位器不出位姿了(按旧初值对不上)
    await t.loc.lose("初值附近不匹配")
    t.dog.teleport(8.0, 2.0, 0.0)                         # 关机时被搬走了
    t.view.pts = _扫(t.occ, 8.0, 2.0, 0.0, noise=0.02)
    await t.拍(80)
    assert any(math.hypot(r.x - 8.0, r.y - 2.0) < 0.15 for r in t.loc.relocs), t.loc.relocs


async def test_W68_定位器在出位置_跟找到的一致_不打扰它(台):
    t = 台
    await t.连()
    await t.拍(120)
    t.loc.sigma_xy = 2.0                                  # 位置对、自己说偏差大:代理不信
    await t.拍(100)
    assert t.loc.relocs[t.relocs0:] == [] and not _事件(t.ears, "loc_not_found")


async def test_W68_人刚设过位置_给它30秒对上_过了还不行再自己找(台):
    t = 台
    await _没初值地连上(t)
    t.view.pts, pts = None, t.view.pts                    # 先别让它自己找到
    await t.rt._on_cmd(_cmd("relocalize", {"x": 0.5, "y": 0.5, "yaw": 0.0}, "r1", t.c))
    await t.拍(5)
    assert t.loc.relocs[-1].human                         # 人给错了 3.5 m:定位器对不上
    t.view.pts = pts
    await t.拍(200)
    assert len(t.loc.relocs) == 1, "30 秒以内不抢人设的"
    await t.拍(150)
    r = t.loc.relocs[-1]
    assert not r.human and math.hypot(r.x - TRUE[0], r.y - TRUE[1]) < 0.15


async def test_W68_定位一直可信_不自动找(台):
    t = 台
    await t.连()
    await t.拍(500)
    assert t.loc.relocs[t.relocs0:] == [] and not _事件(t.ears, "loc_not_found")


async def test_W68_手动设位置照样能用_自动找的结论作废(台):
    t = 台
    t.view.pts = _乱点()
    await _没初值地连上(t)
    await t.拍(60)
    assert "可能不在地图上" in _遥测(t.ears).loc["reason"]
    t.view.pts = _扫(t.occ, *TRUE, noise=0.02)
    await t.rt._on_cmd(_cmd("relocalize", {"x": TRUE[0], "y": TRUE[1], "yaw": TRUE[2]},
                            "r1", t.c))
    await t.拍(20)
    assert t.loc.relocs[-1].human
    assert _遥测(t.ears).loc["reason"] == ""


async def test_W68_外审_自动找在排队时人设了位置_拿到锁后不覆盖人设的(台):
    """codex r1 #3:自动找位置等着 _cmd_lock 时人设位置成功,拿到锁后原来不复查、
    立刻提交另一个初值。"""
    t = 台
    await _没初值地连上(t)
    async with t.rt._cmd_lock:
        await t.拍(40)                                    # 自动找已经起了、在等锁
        assert t.rt._running(t.rt._find_job)
        from nexwar_contract.messages import Command
        cmd = Command(command_id="r1", task_id="r1", kind="relocalize", issued_at=t.c.ms,
                      expires_at=t.c.ms + 60_000, control_epoch=1,
                      payload={"x": 0.5, "y": 0.5, "yaw": 0.0})
        assert await t.rt._relocalize(cmd) == ""          # = 站点命令在锁里跑的那一步
    await t.拍(20)
    assert len(t.loc.relocs) == 1 and t.loc.relocs[-1].human, t.loc.relocs


async def test_W68_外审_机器人在动_不找_不计次不报(台, monkeypatch):
    """codex r1 #9:找之前原来不查静止,在动时套出「不在地图上」也计次、马上报 P2。"""
    t = 台
    t.view.pts = _乱点()
    在动 = [True]

    async def stopped():
        return not 在动[0]

    monkeypatch.setattr(t.rt.hal, "stopped", stopped)
    await _没初值地连上(t)
    await t.拍(80)
    assert not _事件(t.ears, "loc_not_found") and t.rt._find_tries == 0
    在动[0] = False
    await t.拍(80)
    assert _事件(t.ears, "loc_not_found")


async def test_W68_外审r2_找的这会儿定位自己好了_不提交(台, monkeypatch):
    """codex r2 #3:拿锁时不可信,套图这几秒定位自己恢复了,原来照样提交自动找到的位置、打断它。"""
    t = 台
    await _没初值地连上(t)
    anchor = t.rt.parts.nav.anchor
    orig = t.rt._global_find

    async def 找完时已经好了():
        got = await orig()
        monkeypatch.setattr(anchor, "ok", lambda *_a, **_k: True)
        return got

    monkeypatch.setattr(t.rt, "_global_find", 找完时已经好了)
    await t.拍(60)
    assert t.loc.relocs == []


async def test_W68_外审r2_找的这会儿机器人动了_没找到不计次不报(台, monkeypatch):
    """codex r2 #9:入口查过静止,套图途中动了,「不在地图上」原来照样计次、报 P2。"""
    t = 台
    t.view.pts = _乱点()
    n = [0]

    async def stopped():
        n[0] += 1
        return n[0] % 2 == 1                              # 入口问:停着;找完再问:在动

    monkeypatch.setattr(t.rt.hal, "stopped", stopped)
    await _没初值地连上(t)
    await t.拍(80)
    assert not _事件(t.ears, "loc_not_found") and t.rt._find_tries == 0


async def test_W71_趴着不找也不计次_站起来才找(台, monkeypatch):
    """11-03 C40221:装第八批前趴下了,雷达太低对不上图,8 分钟里 3 次「位置偏差过大」用完了次数。"""
    from nexwar_contract.hal import MotionStatus
    t = 台
    pose = {"s": MotionStatus.LYING}

    async def 姿势():
        return pose["s"]
    monkeypatch.setattr(t.rt.hal, "motion_status", 姿势)
    t.view.pts = _乱点()
    await _没初值地连上(t)
    await t.拍(10 * 200)
    assert not _事件(t.ears, "loc_not_found") and t.loc.relocs == []
    assert "趴" in _遥测(t.ears).loc["reason"], _遥测(t.ears).loc["reason"]
    pose["s"] = MotionStatus.STANDING
    t.view.pts = _扫(t.occ, *TRUE, noise=0.02)
    await t.拍(80)
    assert len(t.loc.relocs) == 1, "站起来就找"


async def test_W71_三次用完_隔两分钟再开一轮(台):
    t = 台
    t.view.pts = _乱点()
    await _没初值地连上(t)
    await t.拍(10 * 200)
    assert len(_事件(t.ears, "loc_not_found")) == 3
    t.view.pts = _扫(t.occ, *TRUE, noise=0.02)              # 人把它搬回图上了
    await t.拍(10 * 150)
    assert len(t.loc.relocs) == 1, "用完 3 次不是永远不找:隔两分钟再开一轮"


async def test_真机1124_贴合度差一点_先交定位器精配_精配完复核不到门槛_标不可信(台, monkeypatch):
    """用户 11-24 同意「先精配再判」:首轮贴合度在 SOFT_FIT–MIN_FIT 之间、又不跟别处分不清
    → 先请定位器按它精配;稳下来以后点云套图还是到 MIN_FIT 才算数。
    这里把 MIN_FIT 抬到够不着,看复核那一关拦得住。"""
    import nexwar_agent.globalloc as G
    t = 台
    monkeypatch.setattr(G, "MIN_FIT", 0.99)              # 连上之前就改:开机那次核对也按它
    monkeypatch.setattr(G, "REFINE_FIT", 0.99)
    monkeypatch.setattr(G, "SOFT_FIT", 0.3)
    await t.连()
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    a = _ack(t.ears)
    assert a["result"] == "accepted" and a["data"]["refine"] is True, a
    assert t.loc.relocs and t.rt._soft_check
    t.rt._conflict_next = math.inf
    await t.拍(15)                                       # 定位器稳下来;稳下来以后代理自己核一遍
    if t.rt._soft_check:
        await t.rt._scan_check(-math.inf)
    await t.拍(2)
    anchor = t.rt.parts.nav.anchor
    assert "精配后" in anchor.scan_disagree and anchor.why_not(True) == anchor.scan_disagree
    assert _事件(t.ears, "loc_wrong_solution")[-1]["stuck"] is True
    assert not t.rt._soft_check, "复核过一次就算完"


async def test_真机1124_先认的_精配完复核到门槛_照常可信(台):
    t = 台
    await t.连()
    t.rt._soft_check = True
    await t.rt._scan_check(-math.inf)
    await t.拍(2)
    assert t.rt.parts.nav.anchor.scan_disagree == "" and not t.rt._soft_check
    assert not _事件(t.ears, "loc_wrong_solution")


async def test_真机1125_精配完复核_0点42算数_0点38不算_别处明显更像的照旧不认(台):
    """用户 11-25 选「两处不像就放宽到 0.4」:C40221 那张图对的位置精配后 0.42 被 0.5 拒了。"""
    from nexwar_agent.globalloc import Candidate, Verdict
    t = 台
    await t.连()
    anchor = t.rt.parts.nav.anchor
    for fit, verdict, trusted in (
            (0.42, Verdict(True, 0.42), True),
            (0.38, Verdict(True, 0.38), False),
            (0.45, Verdict(False, 0.45, reloc=Candidate(25.3, 13.5, 0.0, 0.62),
                           reason="点云套图:定位器多半锁错了"), False)):
        anchor.scan_disagree = ""

        async def check(pts, pose, v=verdict):
            return v
        t.rt.globalloc.check = check
        t.rt._soft_check = True
        await t.rt._scan_check(-math.inf)
        await t.拍(2)
        if verdict.reloc is None:
            assert (anchor.scan_disagree == "") is trusted, (fit, anchor.scan_disagree)
        else:
            ev = _事件(t.ears, "loc_wrong_solution")[-1]
            assert ev.get("reloc", {}).get("x") == 25.3, "别处明显更像:不认这里,按那处重定位"


async def test_真机1124_贴合度够的_不标精配(台):
    t = 台
    await t.连()
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    assert "refine" not in _ack(t.ears)["data"] and not t.rt._soft_check


# -------------------------------------------- 用户 11-27:另一处也很像 → 可疑、等人确认

def _另一处也很像(t, gap=0.15, far=(8.0, 3.0)):
    """套图结果:真位置第一,远处另一处只差 ``gap``(C40221 11-26:两处相隔 21 m,挑了错的那处)。"""
    from nexwar_agent.globalloc import Candidate
    real = t.rt.globalloc.locate

    async def locate(pts):
        got = await real(pts)
        best = got[0]
        return [best, Candidate(far[0], far[1], 0.0, best.fit - gap)] + got[1:]
    t.rt.globalloc.locate = locate


async def test_用户1127_自动找到的位置另一处也很像_照用_标可疑_不收要走的任务_人确认后收(台):
    t = 台
    await t.连()
    _另一处也很像(t)                                    # 过了 MIN_GAP(认了),但没过 RIVAL_GAP
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    a = _ack(t.ears)
    assert a["result"] == "accepted" and a["data"]["rival"]["x"] == pytest.approx(8.0), a
    assert t.loc.relocs, "位置照用:请定位器按它重定位"
    ev = _事件(t.ears, "relocalized")[-1]
    assert ev["rival"]["x"] == pytest.approx(8.0)
    await t.拍(20)
    loc = _遥测(t.ears).loc
    assert "另一处 (8.0, 3.0) 也很像" in loc["unconfirmed"]
    assert loc["rival"]["x"] == pytest.approx(8.0)
    await t.rt._on_cmd(_goto(4.0, 3.0, "g1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected", a
    assert a["reason"].startswith("loc_unconfirmed: 位置是自动找的"), a
    await t.rt._on_cmd(_cmd("relocalize", {"confirm": True}, "c1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "accepted" and a["data"] == {"confirmed": True}, a
    await t.拍(2)
    assert "unconfirmed" not in _遥测(t.ears).loc
    await t.rt._on_cmd(_goto(4.0, 3.0, "g2", t.c))
    await t.拍(1)
    assert _ack(t.ears)["result"] == "accepted"
    # 再点一次确认:本来就不可疑,照收、不报错
    await t.rt._on_cmd(_cmd("relocalize", {"confirm": True}, "c2", t.c))
    await t.拍(1)
    assert _ack(t.ears)["data"] == {"confirmed": False}
    await t.rt._on_cmd(_cmd("relocalize", {"confirm": 1}, "c3", t.c))
    await t.拍(1)
    assert "confirm 只能是 true" in _ack(t.ears)["reason"]


async def test_用户1127_可疑的时候人设位置_就不可疑了_自动的重定位不清(台):
    t = 台
    await t.连()
    _另一处也很像(t)
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    loc = t.rt.parts.nav.anchor
    assert loc.unconfirmed
    # 自动的(丢定位后的重置、点云核对)不清
    assert not await loc.relocalize(("m", "1"), TRUE, 0.3, human=False)
    assert loc.unconfirmed
    await t.rt._on_cmd(_cmd("relocalize", {"x": TRUE[0], "y": TRUE[1], "yaw": TRUE[2]}, "r2", t.c))
    await t.拍(3)
    assert _ack(t.ears)["result"] == "accepted"
    assert not loc.unconfirmed and loc.rival is None


async def test_用户1127_另一处差得多_不算可疑(台):
    t = 台
    await t.连()
    _另一处也很像(t, gap=0.3)
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    a = _ack(t.ears)
    assert a["result"] == "accepted" and "rival" not in a["data"], a
    assert not t.rt.parts.nav.anchor.unconfirmed


async def test_用户1127_换图_可疑跟着清(台):
    t = 台
    await t.连()
    _另一处也很像(t)
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(3)
    loc = t.rt.parts.nav.anchor
    assert loc.unconfirmed
    loc.on_map(("m", "2"))
    assert not loc.unconfirmed and loc.rival is None


async def test_用户1127_停着的那一趟_找回来的位置可疑_中止不接着走(台):
    from nexwar_agent.engine.machine import RunState
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(6.0, 3.0, "g1", t.c))
    await t.拍(5)
    assert _ack(t.ears)["result"] == "accepted"
    await t.rt.parts.engine.pause()                   # 丢定位停着(引擎在 PAUSED 才收设位置)
    for _ in range(50):
        await t.拍(1)
        if t.rt.parts.engine.state is RunState.PAUSED:
            break
    assert t.rt.parts.engine.state is RunState.PAUSED
    for _ in range(50):
        await t.拍(1)
        if await t.rt.hal.stopped():
            break
    _另一处也很像(t)
    await t.rt._on_cmd(_cmd("relocalize", {"global": True}, "r1", t.c))
    await t.拍(20)
    assert _ack(t.ears)["result"] == "accepted", _ack(t.ears)["reason"]
    ended = _事件(t.ears, "task_aborted") + _事件(t.ears, "task_failed")
    assert ended and ended[-1]["task_id"] == "goto-g1", ended
    assert "loc_unconfirmed" in ended[-1]["reason"], ended
