"""定位实施 Phase 4:候选位姿的独立核对(生产那一份 ``GlobalLocVerifier``),按评审的预期行为表。

点云套图换成假的(给定候选处贴合度、全图搜索结果),只测判法;套图本身见 ``test_globalloc.py``。"""

from __future__ import annotations

import math

import pytest

from nexwar_agent import globalloc as G
from nexwar_agent.globalloc import Candidate, GlobalLocError
from nexwar_agent.prior_verify import GlobalLocVerifier

P = (2.0, 1.0, 0.0)


class 假套图:
    def __init__(self, fit, cands, *, ready=True, moved=False, boom=None):
        self.ready = ready
        self._fit, self._cands, self.moved, self.boom = fit, cands, moved, boom

    def scan_ref(self):
        return (0.0, 0.0, 0.0)

    def scan(self):
        if self.boom:
            raise GlobalLocError(self.boom)
        return [(1.0, 0.0)]

    async def fits(self, pts, poses):
        return [self._fit for _ in poses]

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
