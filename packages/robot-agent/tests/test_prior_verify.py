"""定位实施 Phase 4:候选位姿的独立核对(生产那一份 ``GlobalLocVerifier``),按评审的预期行为表。

点云套图换成假的(给定候选处贴合度、全图搜索结果),只测判法;套图本身见 ``test_globalloc.py``。"""

from __future__ import annotations

import math

import pytest

from nexwar_agent import globalloc as G
from nexwar_agent.globalloc import Candidate, GlobalLocError
from nexwar_agent.prior_verify import GlobalLocVerifier

P = (2.0, 1.0, 0.0)


#: 四周都看得到墙的一圈点(覆盖够)
四周 = [(3 * math.cos(a / 8), 3 * math.sin(a / 8)) for a in range(0, 50)]


class 假套图:
    def __init__(self, fit, cands, *, ready=True, moved=False, boom=None, near=None, pts=None,
                 swap_map=False):
        self.ready = ready
        self._fit, self._cands, self.moved, self.boom = fit, cands, moved, boom
        self._near = fit - 0.3 if near is None else near
        self._pts = 四周 if pts is None else pts
        self.map_key, self._swap = ("m", "1"), swap_map

    def scan_ref(self):
        return (0.0, 0.0, 0.0)

    def scan(self):
        if self.boom:
            raise GlobalLocError(self.boom)
        return list(self._pts)

    async def fits(self, pts, poses):
        if self._swap:
            self.map_key = ("别的图", "1")
        return [self._fit] + [self._near for _ in poses[1:]]

    async def locate(self, pts):
        return list(self._cands)

    def still_valid(self, ref):
        return not self.moved


class 运行时:
    def __init__(self, gl):
        self.globalloc = gl


def _核(gl):
    import asyncio
    return asyncio.run(GlobalLocVerifier(运行时(gl)).verify(P))


def test_先验对_候选处贴合_全图没有别处像_核过():
    v = _核(假套图(0.8, [Candidate(2.05, 1.0, 0.0, 0.8), Candidate(9.0, 9.0, 0.0, 0.4)]))
    assert v.ok and not v.ambiguous and v.detail["fit"] == 0.8


def test_收敛到相似的错地方_图上另一处明显更像_不提交():
    v = _核(假套图(0.6, [Candidate(8.0, 1.0, 0.0, 0.6 + G.WRONG_GAP + 0.05)]))
    assert not v.ok and not v.ambiguous and "多半错了" in v.why


def test_两个高分候选_不提交_说不准继续消歧():
    v = _核(假套图(0.8, [Candidate(2.0, 1.0, 0.0, 0.8), Candidate(6.0, 1.0, 0.0, 0.75)]))
    assert not v.ok and v.ambiguous and "两处说不准" in v.why
    assert v.detail["rivals"][0]["x"] == 6.0


def test_转了180度的同一处也算另一个假设():
    """对称的房间:位置一样、朝向差半圈,同样像 → 说不准。"""
    v = _核(假套图(0.8, [Candidate(2.0, 1.0, math.pi, 0.78)]))
    assert not v.ok and v.ambiguous


def test_搜索不充分_前K名都没拉开_不提交():
    cands = [Candidate(2.0, 1.0, 0.0, 0.9)] + [
        Candidate(2.0 + 0.1 * i, 1.0, 0.0, 0.9) for i in range(1, G.TOP_K)]
    cands[-1] = Candidate(2.3, 1.0, 0.0, 0.9 - G.RIVAL_GAP + 0.05)   # 第 K 名在附近、但没拉开
    v = _核(假套图(0.9, cands))
    assert not v.ok and v.ambiguous and "搜索不充分" in v.why


def test_候选处贴合度不够_不提交():
    v = _核(假套图(G.TRUST_FIT - 0.05, [Candidate(2.0, 1.0, 0.0, 0.5)]))
    assert not v.ok and "贴合度" in v.why


@pytest.mark.parametrize("gl", [None, 假套图(0.9, [], ready=False)])
def test_位置不明_没有独立核对的手段_不提交_请现场人员(gl):
    v = _核(gl)
    assert not v.ok and "请现场人员" in v.why


def test_核的时候动过_或者套图出错_都不提交():
    assert "动过" in _核(假套图(0.9, [Candidate(2.0, 1.0, 0.0, 0.9)], moved=True)).why
    v = _核(假套图(0.9, [], boom="没有点云"))
    assert not v.ok and "核不了" in v.why


# ------------------------------------------------------------ Phase 6(评审 P5-I4):fail-closed


def test_P5_I4_全图一个候选都没有_不提交():
    v = _核(假套图(0.9, []))
    assert not v.ok and v.ambiguous and "一个候选都没有" in v.why


def test_P5_I4_贴合度不是有限数_不提交():
    v = _核(假套图(math.nan, [Candidate(2.0, 1.0, 0.0, 0.9)]))
    assert not v.ok and "有限数" in v.why
    v = _核(假套图(0.9, [Candidate(2.0, 1.0, 0.0, math.inf)]))
    assert not v.ok and "有限数" in v.why


def test_P5_I4_点云只落在一两个方向_覆盖不够_不提交():
    一面墙 = [(2.0, 0.1 * i) for i in range(1, 10)]
    v = _核(假套图(0.9, [Candidate(2.0, 1.0, 0.0, 0.9)], pts=一面墙))
    assert not v.ok and v.ambiguous and "覆盖不够" in v.why


def test_P5_I4_近邻假设分不开_走廊里前后定不下来_不提交():
    v = _核(假套图(0.9, [Candidate(2.0, 1.0, 0.0, 0.9)], near=0.88))
    assert not v.ok and v.ambiguous and "近邻假设分不开" in v.why


def test_P5_I4_核的时候换了图_不算_结论记下套的是哪张图():
    v = _核(假套图(0.9, [Candidate(2.0, 1.0, 0.0, 0.9)], swap_map=True))
    assert not v.ok and "换了图" in v.why
    v = _核(假套图(0.9, [Candidate(2.0, 1.0, 0.0, 0.9)]))
    assert v.ok and v.detail["map"] == ["m", "1"]


def test_P5_I4_搜索超时_不提交(monkeypatch):
    import asyncio

    from nexwar_agent import prior_verify as PV
    monkeypatch.setattr(PV, "VERIFY_TIMEOUT_S", 0.05)

    class 慢(假套图):
        async def locate(self, pts):
            await asyncio.sleep(1.0)
            return list(self._cands)
    v = _核(慢(0.9, [Candidate(2.0, 1.0, 0.0, 0.9)]))
    assert not v.ok and "没算完" in v.why

