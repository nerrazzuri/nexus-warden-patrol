"""W09e RTK 核对定位器,代理这一层:真代理 + 仿真狗 + 仿真定位器(本机桥)。RTK 说狗在别处 →
定位不可信、请定位器在 RTK 的位置重定位;对回来 → 解除。"""

from __future__ import annotations

import pytest
from test_relocalize import _遥测
from test_runtime_localizer import _候选不等时间, 台子  # noqa: F401 - 夹具(autouse)跟着用

from nexwar_contract.geo import GeoRef, enu_to_llh

GEO = GeoRef(5.41, 100.32, 10.0, yaw_deg=0.0, tx=0.0, ty=0.0)


class 假RTK:
    kind = "own"

    def __init__(self, clock=lambda: 0):
        self.at = (0.0, 0.0)
        self.clock = clock

    def start(self):
        pass

    def close(self):
        pass

    def feed(self, data):
        pass

    def latest(self):
        lat, lon = enu_to_llh(self.at[0], self.at[1], GEO.lat0, GEO.lon0)
        return {"fix": "fixed", "lat": lat, "lon": lon, "std_h_m": 0.02, "age_s": 1.0,
                "stale": False, "sats": 20, "stamp_ms": self.clock()}


async def _慢慢偏(t, dx):
    """定位器的错一点点攒出来(每拍 0.05 m,低于运动学 FATAL 的速度上限),之后稳稳地错 ``dx``。

    Phase 1 之后,一帧里跳出 2 m(哪怕定位器自己标了 jump)= 不可解释的物理跳变 → 锁存,等人;这些用例
    测的是 RTK 抓住「稳稳地错」的那一路,所以错要慢慢来。"""
    n = round(abs(dx) / 0.05)
    t.loc.drift_per_step = (0.05 if dx > 0 else -0.05, 0.0)
    await t.拍(n)
    t.loc.drift_per_step = (0.0, 0.0)


@pytest.fixture
async def 台(tmp_path):
    t = await 台子().起(tmp_path)
    yield t
    await t.收()


async def test_定位器稳定地错了两米_RTK抓住_不可信_按RTK重定位_对回来解除(台):
    """W09a 的已知限制:定位器自信地跳错、之后一直稳定地错,交叉校验(只跟里程比)抓不住。原来错得不到
    3 m 的跟锚比(W35)也放过、全靠 RTK;工单 27 之后锚是最后可信的位置时按 1 m 核,2 m 代理自己就不认,
    RTK 照样能把它请回来。"""
    t = 台
    await t.连()
    rtk = 假RTK(t.c)
    t.rt.rtk = rtk
    t.rt._rtk_check.on_map(GEO)
    await _慢慢偏(t, 2.0)                                  # 错一点点攒到 2 m,之后稳稳地错
    await t.拍(30)
    # 原来这里先断言「跟最后可信的位置差 2 m,代理自己就不认」(工单 27):那是一帧跳 2 m 的场景,
    # Phase 1 起由严重异常锁存管(test_loc_fatal)。慢慢攒出来的错锚核对挡不住 —— 已登记的 S06
    # (缓慢漂移,Phase 5 绝对锚预算)—— 这里只测 RTK 那一路
    o = await t.dog.odometry()
    rtk.at = (o.x, o.y)                                   # RTK 说的是真话
    await t.拍(40)
    assert t.loc.relocs[t.relocs0:], "请定位器在 RTK 的位置重定位了"
    r = t.loc.relocs[-1]
    assert (r.x, r.y) == pytest.approx((o.x, o.y), abs=0.1) and r.map_id == "m"
    await t.拍(60)                                        # 仿真定位器在初值附近对上了真实位置
    assert _遥测(t.ears).loc["reason"] == "", "对回来连续 3 s:解除"


async def test_定位器稳在四米外_跟锚对不上先不认_RTK照样能把它请回来(台):
    """W35:错得远的代理自己就不认(不用等 RTK);卡在那儿的时候 RTK 核对照常跑、按 RTK 重定位之后
    新的锚是 RTK 给的位置,对回来就解除。"""
    t = 台
    await t.连()
    rtk = 假RTK(t.c)
    t.rt.rtk = rtk
    t.rt._rtk_check.on_map(GEO)
    await _慢慢偏(t, 4.0)
    await t.拍(30)                                        # (锚核对挡不住慢慢攒的错:S06,见上一条)
    o = await t.dog.odometry()
    rtk.at = (o.x, o.y)
    await t.拍(40)
    assert t.loc.relocs[t.relocs0:], "请定位器在 RTK 的位置重定位了"
    await t.拍(60)
    assert _遥测(t.ears).loc["reason"] == ""


async def test_RTK说不对的那几秒_遥测里说原因(台):
    t = 台
    await t.连()
    rtk = 假RTK(t.c)
    t.rt.rtk = rtk
    t.rt._rtk_check.on_map(GEO)
    t.loc.refuse_reloc = "测试:先不让它对回来"
    await _慢慢偏(t, 2.0)
    await t.拍(30)
    o = await t.dog.odometry()
    rtk.at = (o.x, o.y)
    await t.拍(40)
    assert "RTK 说位置差 2.0 m" in _遥测(t.ears).loc["reason"]
    assert not t.rt.parts.nav.anchor.ok(True)
    evs = [e["data"] for e in t.ears.by.get("event", []) if e["kind"] == "rtk_disagree"]
    assert len(evs) == 1 and evs[0]["gap_m"] == pytest.approx(2.0, abs=0.1), "发事件给站点"


async def test_RTK的解太旧_不拿来比(台):
    """W09e 内审小:两秒前的解跟此刻的位姿比会差出 v·Δt。"""
    t = 台
    await t.连()
    rtk = 假RTK(lambda: t.c.ms - 1000)
    t.rt.rtk = rtk
    t.rt._rtk_check.on_map(GEO)
    await _慢慢偏(t, 2.0)
    await t.拍(30)
    o = await t.dog.odometry()
    rtk.at = (o.x, o.y)
    await t.拍(40)
    assert not t.loc.relocs[t.relocs0:], "太旧的 RTK 解不拿来比、不按它重定位"


async def test_没有配准_不核(台):
    t = 台
    await t.连()
    rtk = 假RTK(t.c)
    rtk.at = (100.0, 100.0)
    t.rt.rtk = rtk
    await t.拍(40)
    assert _遥测(t.ears).loc["reason"] == "" and not t.loc.relocs[t.relocs0:]


async def test_换图_读新图的geo_json(tmp_path):
    import json

    from test_runtime_localizer import 真狗样
    from test_runtime_maps import _cmd, _跑, 站点

    from nexwar_agent.maps import MapKeeper
    site = 站点()
    keeper = MapKeeper(tmp_path / "keep", fetch=site.fetch)
    t = 台子()
    await t.起(tmp_path / "agent", dog=真狗样, maps=keeper)
    try:
        await t.连()
        geo = json.dumps(GeoRef(5.4, 100.3, 1.0, 12.0, 3.0, 4.0).to_wire()).encode()
        wire = site.add("m", "2", {"prior.mm": b"p", "frames.json": b"{}", "superlio_map.pcd": b"c",
                                 "geo.json": geo})
        await t.rt._on_cmd(_cmd("map_activate", wire, "a1", t.c))
        await _跑(t.rt, t.broker)
        assert t.rt._rtk_check.geo == GeoRef(5.4, 100.3, 1.0, 12.0, 3.0, 4.0)
        wire = site.add("m", "3", {"prior.mm": b"q", "frames.json": b"{}",
                                 "superlio_map.pcd": b"c"})
        await t.rt._on_cmd(_cmd("map_activate", wire, "a2", t.c))
        await _跑(t.rt, t.broker)
        assert t.rt._rtk_check.geo is None, "新图没有 geo.json:不核"
    finally:
        await t.收()


async def test_定位器正在重定位时不拿RTK比(台):
    """W09e 内审小:重定位还没收敛又按 RTK 请一次,互相打架。"""
    t = 台
    await t.连()
    rtk = 假RTK(t.c)
    t.rt.rtk = rtk
    t.rt._rtk_check.on_map(GEO)
    anchor = t.rt.parts.nav.anchor
    anchor._reloc = (999, True)                          # 人给的位置还在等定位器收敛
    o = await t.dog.odometry()
    rtk.at = (o.x + 4.0, o.y)
    await t.拍(40)
    assert t.rt._rtk_check._flagged == "" and not t.loc.relocs[t.relocs0:]


async def test_人给了位置_RTK的结论作废_一阵子不按RTK自动请(台):
    """W09e 内审应修 4。"""
    from test_runtime_maps import _cmd
    t = 台
    await t.连()
    rtk = 假RTK(t.c)
    t.rt.rtk = rtk
    t.rt._rtk_check.on_map(GEO)
    t.loc.refuse_reloc = "测试:先不让它对回来"
    await _慢慢偏(t, 2.0)
    await t.拍(30)
    o = await t.dog.odometry()
    rtk.at = (o.x, o.y)
    await t.拍(40)
    anchor = t.rt.parts.nav.anchor
    assert anchor.rtk_disagree
    t.loc.refuse_reloc = ""
    await t.rt._on_cmd(_cmd("relocalize", {"x": o.x, "y": o.y, "yaw": 0.0}, "r1", t.c))
    await t.broker.drain()
    assert anchor.rtk_disagree == "", "人给的位置:结论作废"
    assert t.rt._rtk_check._quiet_until > t.c.mono, "一阵子不按 RTK 自动请"
