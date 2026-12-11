"""3D-P0 第 2 轮(Owner 12-11 整改方向)—— **缺陷复现**,先不修。

每条都写成「整改后应当成立」的断言,现在用 ``xfail(strict=True)`` 钉住:
现在失败 = 缺陷复现成立;哪天修好了会变成 XPASS → strict 报错,提醒把标记去掉。
合成地图、构造真值,轻量(不需要 3D-BBS;装了也只多一个源)。
"""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("scipy")
pytest.importorskip("small_gicp")

sys.path.insert(0, str(Path(__file__).parent))

import synth
from nexwar_loc3d import engine as ENG
from nexwar_loc3d.engine import U3Engine
from test_loc3d_engine import BBS, TRUTH, FakeSource, _req


@pytest.fixture(scope="module")
def maps(tmp_path_factory):
    root = tmp_path_factory.mktemp("loc3d-r2")
    room, P = synth.write_map(root / "room", "room")
    cor, Pc = synth.write_map(root / "corridor", "corridor")
    return {"room": (room, P), "corridor": (cor, Pc), "root": root}


@pytest.fixture(scope="module")
def engine(maps):
    e = U3Engine(bbs_cli=BBS, cache=maps["root"] / "cache", threads=2)
    yield e
    e.close()


def _pos(ev):
    return ev["position"]["x"], ev["position"]["y"]


# ------------------------------------------------------------ 方向 1:局部有界
@pytest.mark.xfail(strict=True, reason="R2-1a:局部重定位仍是全图搜索再按半径筛(搜索范围不是局部)")
def test_R2_1a_局部_各源搜索范围本身就是局部(engine, maps):
    room, P = maps["room"]
    ev = engine.handle(_req(room, level="local", prior=[12.4, 9.2, 33.0], local_radius_m=3.0,
                            forms=["L"]), FakeSource(P, TRUTH))["forms"]["L"]
    per = ev["search"]["per_source"]
    for k in ("T1", "T3", "T5"):
        if per[k]["status"] == "NOT_RUN":
            continue
        assert not str(per[k]["range"]["kind"]).startswith("whole_map"), (k, per[k]["range"])


@pytest.mark.xfail(strict=True, reason="R2-1b:精配 / 合并后的最终解不再核搜索半径")
def test_R2_1b_局部_最终解必须在半径内(engine, maps):
    room, P = maps["room"]
    # 先验离真值 3.2 m、半径 3.0:粗候选(0.3 m 栅格)可能落在半径内,精配后收敛到真值 → 出了半径
    prior = [TRUTH[0] + 3.2, TRUTH[1], math.degrees(TRUTH[2])]
    ev = engine.handle(_req(room, level="local", prior=prior, local_radius_m=3.0, forms=["L"]),
                       FakeSource(P, TRUTH))["forms"]["L"]
    if ev["position"]["status"] == "NOT_RUN":
        return
    x, y = _pos(ev)
    d = math.hypot(x - prior[0], y - prior[1])
    gate = ev["research_gate"]["decision"]
    # 出了半径的解不能还带着「接受」和可用的种子
    assert d <= 3.0 or (gate != "accept" and ev["seed"] is None), (d, gate)


# ---------------------------------------- 方向 2:失败升级、不拿没核过的旧位置当可信
@pytest.mark.xfail(strict=True, reason="R2-2a:没核过的先验精配后自证,"
                   "位置照样记 VALID,不标来源不可信")
def test_R2_2a_走廊滑移_先验自证不能记有效(engine, maps):
    cor, Pc = maps["corridor"]
    truth = (30.0, 2.0, 0.0)
    prior = [31.5, 2.0, 0.0]          # 沿走廊错 1.5 m(运行时传的是没核过的二维候选)
    ev = engine.handle(_req(cor, level="local", prior=prior, local_radius_m=1.0, forms=["L"]),
                       FakeSource(Pc, truth))["forms"]["L"]
    owner = ev["research_gate"]["owner_source"]
    err = math.hypot(ev["position"]["x"] - truth[0], ev["position"]["y"] - truth[1])
    # 复现事实:最优解来自 PRIOR 本身,内点率 > 0.9,错 1.5 m
    assert owner == "PRIOR" and ev["per_source"]["PRIOR"]["inlier"] > 0.9 and err > 1.0
    # 整改后应当:先验自证的解不能记成有效位置(要么不当证据,要么标明来源没核过)
    assert ev["position"]["status"] != "VALID" or ev["position"].get("prior_unverified"), \
        (ev["position"]["status"], err)


@pytest.mark.xfail(strict=True, reason="R2-2b:没有「局部失败 → 升级全局」的明确结论字段")
def test_R2_2b_局部落空_给出升级全局的结论(engine, maps):
    room, P = maps["room"]
    ev = engine.handle(_req(room, level="local", prior=[3.0, 15.0, 0.0], local_radius_m=2.0,
                            forms=["L"]), FakeSource(P, TRUTH))["forms"]["L"]
    assert ev["search"].get("escalate") == "global", ev["search"].get("local")


# ------------------------------------------------------------ 方向 3:统一单调截止
@pytest.mark.xfail(strict=True, reason="R2-3a:截止只在阶段边界查;"
                   "过了截止仍回 done + 有效位置 + 种子")
def test_R2_3a_收尾阶段过了截止_不得留有效候选(maps, monkeypatch):
    room, P = maps["room"]
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache3", threads=2)
    try:
        e.handle(_req(room, forms=["S"]), FakeSource(P, TRUTH))        # 先把图载好
        t0 = time.monotonic()
        e.handle(_req(room, forms=["S"]), FakeSource(P, TRUTH))
        normal = time.monotonic() - t0
        real = ENG.T1Prod2D.verify2d

        def slow(self, *a, **kw):
            time.sleep(normal + 2.0)                                    # 收尾阶段越过截止
            return real(self, *a, **kw)

        monkeypatch.setattr(ENG.T1Prod2D, "verify2d", slow)
        dl = round(normal + 1.0, 2)
        out = e.handle(_req(room, forms=["S"], deadline_s=dl), FakeSource(P, TRUTH))
        S = out["forms"].get("S", {})
        assert out["timing"]["wall_s"] > dl                             # 确实过了截止
        assert not (out["status"] == "done" and S.get("seed") is not None
                    and S["position"]["status"] == "VALID"), \
            (out["status"], out["timing"], S["freshness"]["status"], S["research_gate"]["decision"])
    finally:
        e.close()


@pytest.mark.xfail(strict=True, reason="R2-3b:截止用墙钟 time.time(),对时 / 跳钟会改变截止")
def test_R2_3b_截止用单调钟(maps, monkeypatch):
    room, P = maps["room"]
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache3b", threads=2)
    try:
        e.handle(_req(room, forms=["S"]), FakeSource(P, TRUTH))
        real, base, n = time.time, time.time(), {"n": 0}

        def clock():
            n["n"] += 1
            return real() if n["n"] == 1 else real() - 3600.0      # 读过一次后墙钟往回跳 1 h
        monkeypatch.setattr(ENG.time, "time", clock)
        t0 = time.monotonic()
        out = e.handle(_req(room, forms=["S"], deadline_s=0.1), FakeSource(P, TRUTH))
        took = time.monotonic() - t0
        assert base > 0 and (out["status"] == "void" and took <= 0.6), (out["status"], took)
    finally:
        e.close()


@pytest.mark.xfail(strict=True, reason="R2-3c:加载地图(冷启动 / 换图)不可中断,只在加载前查一次截止")
def test_R2_3c_加载地图也受截止约束(maps, monkeypatch):
    room, P = maps["room"]
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache3c", threads=2)
    real = ENG.MapModel

    def slow_map(*a, **kw):                     # 模拟大图:加载 1.5 s
        time.sleep(1.5)
        return real(*a, **kw)
    monkeypatch.setattr(ENG, "MapModel", slow_map)
    try:
        t0 = time.monotonic()
        out = e.handle(_req(room, forms=["S"], deadline_s=0.3), FakeSource(P, TRUTH))
        took = time.monotonic() - t0
        assert out["status"] == "void"                                  # 没留结果(这点现在成立)
        assert took <= 0.3 + 0.3, ("超出截止", round(took, 2), out["reason"])
    finally:
        e.close()


def test_R2_3d_T5超时下限超过剩余时间_记录():
    """不是断言缺陷,只记事实:T5 超时 = max(100 ms, 剩余) —— 剩余 < 100 ms 时会超出截止。"""
    import inspect
    src = inspect.getsource(ENG.U3Engine._form)
    assert "max(100," in src
