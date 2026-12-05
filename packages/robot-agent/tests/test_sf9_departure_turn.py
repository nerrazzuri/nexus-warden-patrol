"""SF9(导航研究 2026-12-05,`docs/research/navigation-benchmark/work/sf-list.md`):现场缺省 legacy
盲带下,机器人**站了一会儿再出发**时转身(原地转、半径小于机身外角的弧线),扫过两侧盲带里看不见、
或只有站着以前旧记忆说「空」的格子,整条安全链没有一层拦:

- 出发前路线检查只看地图墙,起步 0.5 m 不查;
- 桥的 ``_turn_hits_map`` 只看地图墙;
- Nav2 代价图里没有从没看见过的东西;
- 守卫 legacy:看不见 → ``unknown`` → 原地转不降速放行;站着时 60 s 内的旧「空」照样算。

最小修复(只在这一种情形收紧,行驶中的 legacy 规则不变):legacy 下站着不动(没挪窝)
≥ :data:`~nexwar_agent.obstacles.DEPART_STILL_S` 以后的转身,按 strict 的规矩判 —— 两侧盲带里
看不见的停(``blind``、``band_only``,桥先直着挪、看清再转),站着以前超过 ``memory_s`` 的旧帧只认
「有东西」。
"""
from __future__ import annotations

from test_guard_unknown_rules import N, _band, _c
from test_obstacle_avoid import _grid

from nexwar_agent.obstacles import DEPART_STILL_S, MEMORY_S, ObstacleGuard, ObstacleView

G = ObstacleGuard()


def _standing(policy: str, seconds: float, *, first_all_known: bool = False,
              see_band: bool = False) -> ObstacleView:
    """机器人在原点站 ``seconds`` 秒,每秒一帧。每帧只看得见盲带以外(真机可见区是前后两个锥,
    两侧几乎从来看不见);``first_all_known``:第 0 秒那一帧全看过、空(走到这儿时看过);
    ``see_band``:每帧连盲带也看得见、空(对照:看得见就不该被拦)。"""
    t = [0.0]
    v = ObstacleView(monotonic=lambda: t[0], latency_s=0.0, band_policy=policy)
    v.note_odom(0.0, 0.0, 0.0)
    see = [(r, k) for r in range(N) for k in range(N) if see_band or not _band(_c(r), _c(k))]
    v.on_grid(_grid(size=N) if first_all_known else _grid(cells_known=see, size=N))
    for i in range(1, int(seconds) + 1):
        t[0] = float(i)
        v.note_odom(0.0, 0.0, 0.0)
        v.on_grid(_grid(cells_known=see, seq=i + 1, size=N))
    return v


# ---------------------------------------------------------------- 反例:修复前放行,修复后要停

def test_SF9_legacy_开机站着_盲带从没看见_原地转_停():
    v = _standing("legacy", DEPART_STILL_S + 2)
    verdict = G.check(0.0, 0.6, 0.0, v, (0, 0, 0))
    assert verdict.cause == "blind" and verdict.stops and verdict.band_only, verdict


def test_SF9_legacy_开机站着_盲带从没看见_小半径弧线_停():
    v = _standing("legacy", DEPART_STILL_S + 2)
    verdict = G.check(0.15, 0.6, 0.0, v, (0, 0, 0))
    assert verdict.cause == "blind" and verdict.stops, verdict


def test_SF9_legacy_站了15秒_盲带只有站着以前的旧记忆说空_原地转_停():
    """人从看不见的侧面走进盲带:旧帧(> memory_s)说空不能证明现在是空的。"""
    v = _standing("legacy", 15, first_all_known=True)
    verdict = G.check(0.0, 0.6, 0.0, v, (0, 0, 0))
    assert verdict.cause == "blind" and verdict.stops, verdict


# ---------------------------------------------------------------- 范围:这些照旧(不扩大成 strict)

def test_SF9_范围_legacy_刚停下不到门槛_原地转照旧降速放行():
    v = _standing("legacy", 0)
    v._depart_at = None                   # 阶段 4:已经走出了出发窗口、刚停下(不是开机)
    verdict = G.check(0.0, 0.6, 0.0, v, (0, 0, 0))
    assert verdict.cause == "unknown" and not verdict.stops, verdict


def test_SF9_范围_legacy_站久了_直着往前出发_车头视野外看不见照旧降速():
    v = _standing("legacy", DEPART_STILL_S + 2)
    verdict = G.check(0.4, 0.0, 0.0, v, (0, 0, 0))
    assert not verdict.stops, verdict


def test_SF9_范围_legacy_站久了_盲带看得见且空_原地转放行():
    v = _standing("legacy", DEPART_STILL_S + 2, see_band=True)
    verdict = G.check(0.0, 0.6, 0.0, v, (0, 0, 0))
    assert verdict.ok, verdict


def test_SF9_范围_legacy_站着以内的旧记忆没过memory_s_原地转照旧():
    """站了 DEPART_STILL_S 多一点,第 0 秒那一帧全看过、空,还在 memory_s 以内:算数,放行。"""
    assert DEPART_STILL_S + 2 < MEMORY_S
    v = _standing("legacy", DEPART_STILL_S + 2, first_all_known=True)
    verdict = G.check(0.0, 0.6, 0.0, v, (0, 0, 0))
    assert verdict.ok, verdict


def test_SF9_范围_strict_sealed_不受影响():
    for pol in ("strict", "sealed"):
        v = _standing(pol, DEPART_STILL_S + 2)
        verdict = G.check(0.0, 0.6, 0.0, v, (0, 0, 0))
        assert verdict.cause == "blind" and verdict.stops, (pol, verdict)
