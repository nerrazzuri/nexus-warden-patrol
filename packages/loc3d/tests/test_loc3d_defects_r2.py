"""3D-P0 第 2 轮缺陷复现 —— 第 3 轮整改后**真实通过**(已去掉 xfail)。

每条断言都是第 2 轮写下的「整改后应当成立」,期望没改;只把请求翻成 ``loc3d/3``(工程模式,
见 ``loc3dreq``)并在请求前预热地图(预热不算在请求截止里;R2-3c 例外:它测的就是冷启动)。
第 2 轮的失败事实见 ``docs/三维定位P0-开发线-第2轮整改设计与缺陷复现-20261211.md``。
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
from test_loc3d_engine import BBS, BBS2, TRUTH, FakeSource, _req, run


@pytest.fixture(scope="module")
def maps(tmp_path_factory):
    root = tmp_path_factory.mktemp("loc3d-r2")
    room, P = synth.write_map(root / "room", "room")
    cor, Pc = synth.write_map(root / "corridor", "corridor")
    return {"room": (room, P), "corridor": (cor, Pc), "root": root}


@pytest.fixture(scope="module")
def engine(maps):
    e = U3Engine(bbs_cli=BBS, cache=maps["root"] / "cache", threads=2, bbs_cli2=BBS2)
    yield e
    e.close()


def _pos(ev):
    return ev["position"]["x"], ev["position"]["y"]


# ------------------------------------------------------------ 方向 1:局部有界
def test_R2_1a_局部_各源搜索范围本身就是局部(engine, maps):
    room, P = maps["room"]
    ev = run(engine, room, FakeSource(P, TRUTH), level="local", prior=[12.4, 9.2, 33.0],
             local_radius_m=3.0, forms=["L"])["forms"]["L"]
    per = ev["search"]["per_source"]
    for k in ("T1", "T3", "T5"):
        if per[k]["status"] in ("NOT_RUN", "SKIPPED"):
            continue
        assert not str(per[k]["range"]["kind"]).startswith("whole_map"), (k, per[k]["range"])


def test_R2_1b_局部_最终解必须在半径内(engine, maps):
    room, P = maps["room"]
    # 先验离真值 3.2 m、半径 3.0:粗候选(0.3 m 栅格)可能落在半径内,精配后收敛到真值 → 出了半径
    prior = [TRUTH[0] + 3.2, TRUTH[1], math.degrees(TRUTH[2])]
    ev = run(engine, room, FakeSource(P, TRUTH), level="local", prior=prior,
             local_radius_m=3.0, forms=["L"])["forms"]["L"]
    if ev["position"]["status"] == "NOT_RUN":
        return
    x, y = _pos(ev)
    d = math.hypot(x - prior[0], y - prior[1])
    gate = ev["research_gate"]["decision"]
    # 出了半径的解不能还带着「接受」和可用的种子
    assert d <= 3.0 or (gate != "accept" and ev["seed"] is None), (d, gate)


# ---------------------------------------- 方向 2:失败升级、不拿没核过的旧位置当可信
def test_R2_2a_走廊滑移_先验自证不能记有效(engine, maps):
    cor, Pc = maps["corridor"]
    truth = (30.0, 2.0, 0.0)
    prior = [31.5, 2.0, 0.0]          # 沿走廊错 1.5 m(运行时传的是没核过的二维候选)
    ev = run(engine, cor, FakeSource(Pc, truth), level="local", prior=prior,
             local_radius_m=1.0, forms=["L"])["forms"]["L"]
    if ev["position"]["status"] == "NOT_RUN":
        return
    # 第 2 轮的事实(最优解来自 PRIOR 本身、内点率 > 0.9、错 1.5 m)整改后不再成立:先验不是候选源
    assert ev["research_gate"]["owner_source"] != "PRIOR" and "PRIOR" not in ev["per_source"]
    err = math.hypot(ev["position"]["x"] - truth[0], ev["position"]["y"] - truth[1])
    # 整改后应当:先验自证的解不能记成有效位置(要么不当证据,要么标明来源没核过)
    assert ev["position"]["status"] != "VALID" or ev["position"].get("prior_unverified"), \
        (ev["position"]["status"], err)


def test_R2_2b_局部落空_给出升级全局的结论(engine, maps):
    room, P = maps["room"]
    ev = run(engine, room, FakeSource(P, TRUTH), level="local", prior=[3.0, 15.0, 0.0],
             local_radius_m=2.0, forms=["L"])["forms"]["L"]
    assert ev["search"].get("escalate") == "global", ev["search"].get("local")


# ------------------------------------------------------------ 方向 3:统一单调截止
def test_R2_3a_收尾阶段过了截止_不得留有效候选(maps, monkeypatch):
    room, P = maps["room"]
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache3", threads=2)
    try:
        run(e, room, FakeSource(P, TRUTH), forms=["S"])                # 先把图载好
        t0 = time.monotonic()
        run(e, room, FakeSource(P, TRUTH), forms=["S"])
        normal = time.monotonic() - t0
        real = ENG.T1Prod2D.verify2d

        def slow(self, *a, **kw):
            time.sleep(normal + 2.0)                                    # 收尾阶段越过截止
            return real(self, *a, **kw)

        monkeypatch.setattr(ENG.T1Prod2D, "verify2d", slow)
        dl = round(normal + 1.0, 2)
        out = run(e, room, FakeSource(P, TRUTH), forms=["S"], deadline_s=dl)
        S = out["forms"].get("S", {})
        assert out["timing"]["wall_s"] > dl                             # 确实过了截止
        assert not (out["status"] == "done" and S.get("seed") is not None
                    and S["position"]["status"] == "VALID"), \
            (out["status"], out["timing"], S["freshness"]["status"], S["research_gate"]["decision"])
    finally:
        e.close()


def test_R2_3b_截止用单调钟(maps, monkeypatch):
    room, P = maps["room"]
    e = U3Engine(bbs_cli=None, cache=maps["root"] / "cache3b", threads=2)
    try:
        run(e, room, FakeSource(P, TRUTH), forms=["S"])
        real, base, n = time.time, time.time(), {"n": 0}

        def clock():
            n["n"] += 1
            return real() if n["n"] == 1 else real() - 3600.0      # 读过一次后墙钟往回跳 1 h
        monkeypatch.setattr(ENG.time, "time", clock)
        t0 = time.monotonic()
        out = run(e, room, FakeSource(P, TRUTH), forms=["S"], deadline_s=0.1)
        took = time.monotonic() - t0
        assert base > 0 and (out["status"] == "void" and took <= 0.6), (out["status"], took)
    finally:
        e.close()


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


def test_R2_3d_T5超时没有补时下限():
    """第 2 轮记的事实:T5 超时 = max(100 ms, 剩余) —— 剩余 < 100 ms 时会超出截止。
    第 3 轮:工程模式 T5 超时 = 剩余 − 余量,不够就 NOT_RUN(不补时);冻结的复现路径保持原样。"""
    import inspect

    from nexwar_loc3d import candidates as C
    assert "max(100," not in inspect.getsource(C.T5BbsWin.run)
    assert "max(100," not in inspect.getsource(ENG.U3Engine._form_eng)
    assert "max(100," in inspect.getsource(ENG.U3Engine._form_repro)     # 冻结复现不改
