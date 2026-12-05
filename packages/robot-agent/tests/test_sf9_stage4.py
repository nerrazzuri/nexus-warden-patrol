"""SF9 开发阶段 4:出发窗口回归(指令 D-SF9)。

研究线补丁(``test_sf9_departure_turn.py``)只在「站着 ≥ 3 s」的那一拍收紧。
阶段 4 把它补成**出发窗口**:
久站(``DEPART_STILL_S``)或代理刚起来(站了多久不知道)之后,离出发点不到 ``DEPART_CLEAR_M``,
legacy 下的转身、倒车都按 strict 判。这里钉:

| 指令要求 | 测试 |
|---|---|
| 3 秒前后 | ``站2点9秒_不进窗口_残余风险``、``站3点1秒_进窗口_停`` |
| 启动即转 | ``代理刚起来_马上原地转_停``、``代理刚起来_马上小弧线_停`` |
| 小弧线 | ``窗口里_半径小于车角_停``、``窗口里_大半径弧线_照旧`` |
| 旧自由空间 | ``窗口里_只有超过memory_s的旧空记忆_停`` |
| 倒车 | ``窗口里_倒车_身后看不见_停``、``走出窗口_倒车_照旧legacy`` |
| look_go 全扫掠 | ``先挪1点2米_盲带还没看见_转身仍停``、``先挪看清了_转身放行``、
  ``走出1点5米_窗口关`` |
| 研究线 U1–U6 | ``研究线反例_U1到U6_全停`` |

3 s 仍是研究常数;站不到 3 s 就转身不受这条保护(SF1 本体),不宣称 SF1 关闭。
"""
from __future__ import annotations

import pytest
from test_guard_unknown_rules import N, _band, _c
from test_obstacle_avoid import _grid

from nexwar_agent.obstacles import (
    DEPART_CLEAR_M,
    DEPART_STILL_S,
    MEMORY_S,
    ObstacleGuard,
    ObstacleView,
)

G = ObstacleGuard()
#: 真机的可见区是前后两个窄锥(研究线 E-B01-BAND:机身两侧 4 m 内几乎从来看不见)。用「除了盲带
#: 全看得见」会在往前走的时候把之后的侧面先看全,测不出盲带问题。
SEE_CONE = [(r, k) for r in range(N) for k in range(N)
            if abs(_c(k)) <= 0.3 and abs(_c(r)) > 0.45]
SEE_ALL = [(r, k) for r in range(N) for k in range(N)]
#: 两侧盲带里一整片「有东西」(人腿、箱子贴着机身)
BAND_OCC = [(r, k) for r in range(N) for k in range(N)
            if _band(_c(r), _c(k)) and abs(_c(k)) < 0.7]


class _台:
    """一只 legacy 的观察者 + 手动的钟。``at(x)`` 报一帧里程,``see(cells)`` 报一帧栅格。"""

    def __init__(self, policy="legacy"):
        self.t = [0.0]
        self.v = ObstacleView(monotonic=lambda: self.t[0], latency_s=0.0, band_policy=policy)
        self.x, self.seq = 0.0, 0

    def tick(self, dt, *, x=None, see=SEE_CONE, occ=()):
        self.t[0] += dt
        if x is not None:
            self.x = x
        self.v.note_odom(self.x, 0.0, 0.0)
        self.seq += 1
        self.v.on_grid(_grid(cells_known=see, cells_occ=occ, seq=self.seq, size=N))

    def walk(self, to, *, see=SEE_CONE):
        """以 0.5 m/s 走到 ``to``(每 0.1 s 一拍)。"""
        while self.x < to - 1e-9:
            self.tick(0.1, x=min(to, self.x + 0.05), see=see)

    def stand(self, secs, *, see=SEE_CONE):
        n = round(secs / 0.1)
        for _ in range(n):
            self.tick(0.1, see=see)

    def check(self, vx, wz):
        return G.check(vx, wz, 0.0, self.v, (self.x, 0.0, 0.0))


def _已经在走(policy="legacy"):
    """开机窗口已经走出去了(走了 DEPART_CLEAR_M 多一点)。"""
    t = _台(policy)
    t.tick(0.0)
    t.walk(DEPART_CLEAR_M + 0.3)
    assert not t.v.departing()
    return t


# ------------------------------------------------------------ 3 秒前后


def test_站2点9秒_不进窗口_残余风险():
    """站不到 DEPART_STILL_S 就转身:legacy 照旧(看不见降速放行)。这是**残余风险**(SF1 本体),
    钉在这里是为了它一变就有人看见。"""
    t = _已经在走()
    t.stand(DEPART_STILL_S - 0.1)
    assert not t.v.departing()
    v = t.check(0.0, 0.6)
    assert v.cause == "unknown" and not v.stops, v


def test_站3点1秒_进窗口_停():
    t = _已经在走()
    t.stand(DEPART_STILL_S + 0.1)
    assert t.v.departing()
    v = t.check(0.0, 0.6)
    assert v.cause == "blind" and v.stops and v.band_only, v


# ------------------------------------------------------------ 启动即转


def test_代理刚起来_马上原地转_停():
    """开机(或代理重启)第一帧:之前站了多久不知道 → 按久站。研究线补丁这里放行(站立计时从 0 起)。"""
    t = _台()
    t.tick(0.0)
    assert t.v.stood_s() < DEPART_STILL_S and t.v.departing()
    v = t.check(0.0, 0.6)
    assert v.cause == "blind" and v.stops, v


def test_代理刚起来_马上小弧线_停():
    t = _台()
    t.tick(0.0)
    v = t.check(0.15, 0.6)
    assert v.cause == "blind" and v.stops, v


# ------------------------------------------------------------ 小弧线


def test_窗口里_半径小于车角_停():
    t = _已经在走()
    t.stand(DEPART_STILL_S + 1)
    v = t.check(0.1, 0.5)                    # 半径 0.2 m
    assert v.cause == "blind" and v.stops, v


def test_窗口里_大半径弧线_照旧():
    """半径大于车角(车角不甩进盲带)不算转身:照 legacy。"""
    t = _已经在走()
    t.stand(DEPART_STILL_S + 1)
    v = t.check(0.5, 0.2)                    # 半径 2.5 m
    assert not v.stops, v


# ------------------------------------------------------------ 旧自由空间


def test_窗口里_只有超过memory_s的旧空记忆_停():
    """走到这儿时盲带看过、空;之后站了 memory_s 以上,只看得见前后锥:旧的「空」不证明现在空。"""
    t = _已经在走()
    t.stand(1.0, see=SEE_ALL)
    t.stand(MEMORY_S + 2)
    v = t.check(0.0, 0.6)
    assert v.cause == "blind" and v.stops, v


def test_窗口里_旧空记忆还在memory_s以内_放行():
    t = _已经在走()
    t.stand(1.0, see=SEE_ALL)
    t.stand(DEPART_STILL_S + 1)
    assert t.v.departing()
    v = t.check(0.0, 0.6)
    assert v.ok, v


# ------------------------------------------------------------ 倒车


def test_窗口里_倒车_身后看不见_停():
    """站了 memory_s 以上、只看得见前方(身后走过来时看过的已经过期):倒车扫过的身后算看不见。"""
    front = [(r, k) for r, k in SEE_CONE if _c(r) > 0]
    t = _已经在走()
    t.stand(MEMORY_S + 2, see=front)
    v = t.check(-0.2, 0.0)
    assert v.stops and v.cause == "blind", v


def test_窗口里_倒车_身后刚走过_看过且空_放行():
    """对照:身后是刚走过来的路(memory_s 以内看过、空),倒车放行 —— 窗口不是一律禁倒车。"""
    t = _已经在走()
    t.stand(DEPART_STILL_S + 1)
    v = t.check(-0.2, 0.0)
    assert v.ok, v


def test_走出窗口_倒车_照旧legacy():
    t = _已经在走()
    v = t.check(-0.2, 0.0)
    assert not v.stops, v


# ------------------------------------------------------------ look_go 全扫掠


def test_先挪1点2米_盲带还没看见_转身仍停():
    """研究线补丁:挪出 MEMORY_STILL_M 就不算站着,挪完那一下转身回到 legacy、看不见放行 —— 先挪
    看清那一步成了绕过去的路。阶段 4:挪 LOOK_M(1.2 m)还在窗口里,转身照 strict。"""
    t = _已经在走()
    t.stand(DEPART_STILL_S + 1)
    t.walk(t.x + 1.2)                         # 挪的一路只看得见前后锥
    assert t.v.departing(), "1.2 m < DEPART_CLEAR_M,还在出发窗口里"
    v = t.check(0.0, 0.6)
    assert v.cause == "blind" and v.stops, v


def test_先挪看清了_转身放行():
    t = _已经在走()
    t.stand(DEPART_STILL_S + 1)
    t.walk(t.x + 1.2, see=SEE_ALL)            # 挪的时候盲带看清了、空
    v = t.check(0.0, 0.6)
    assert v.ok, v


def test_走出1点5米_窗口关():
    t = _已经在走()
    t.stand(DEPART_STILL_S + 1)
    start = t.x
    t.walk(start + DEPART_CLEAR_M - 0.1)
    assert t.v.departing()
    t.walk(start + DEPART_CLEAR_M + 0.1)
    assert not t.v.departing()
    v = t.check(0.0, 0.6)
    assert v.cause == "unknown" and not v.stops, "窗口外照 legacy(SF1 本体不在这里改)"


# ------------------------------------------------------------ 研究线 U1–U6


def _物体(x, y):
    """狗身系 (x, y) 那一格。"""
    return (round(x / 0.1 + N / 2 - 0.5), round(y / 0.1 + N / 2 - 0.5))


@pytest.mark.parametrize("用例", ["U1", "U2", "U3", "U4", "U5", "U6"])
def test_研究线反例_U1到U6_全停(用例):
    """研究线 E-B08-SF9-01 的 6 个起步用例(合成):修复前 legacy 停 2/6(U5、U6),阶段 4 要 6/6。"""
    if 用例 in ("U1", "U2"):                  # 开机,侧面 0.11 m 未建图物体,从没看见过
        t = _台()
        t.tick(0.0)
        vx, wz = (0.0, 0.6) if 用例 == "U1" else (0.15, 0.6)
    elif 用例 in ("U3", "U4"):                # 走 3 m、站 15 s,站着时有人走到侧面(看不见)
        t = _台()
        t.tick(0.0)
        t.walk(3.0, see=SEE_ALL)
        t.stand(15.0)
        vx, wz = (0.0, 0.6) if 用例 == "U3" else (0.15, 0.6)
    elif 用例 == "U5":                         # 物体在靠近时被看见过(占用),原地转
        t = _台()
        t.tick(0.0, see=SEE_ALL, occ=BAND_OCC)
        t.stand(1.0, see=SEE_CONE)
        vx, wz = 0.0, 0.6
    else:                                     # U6:开机倒车,物体在身后 0.33 m 外(后雷达锥里)
        t = _台()
        t.tick(0.0, see=SEE_ALL, occ=[_物体(-0.75, 0.0)])
        vx, wz = -0.2, 0.0
    v = t.check(vx, wz)
    assert v.stops, (用例, v)
