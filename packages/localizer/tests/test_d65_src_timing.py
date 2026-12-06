"""D65:D53 源端身份在 12-03 POC 真录包时序下的行为(把真包里量到的时序做成小样例)。

真包(nav-20261203-145355,整包 17728 帧位姿)量到:
- Super-LIO 位姿帧头 = 它用的那帧点云帧头 + 一个扫描周期(0.1 s,差 1–5 ms);
- 那帧点云比位姿**晚到**定位器(接收顺序:位姿先、点云后)。

所以生产 ``match_scan(位姿帧头)`` 在线时几乎对不上(整包 0.58%),对上的只有晚了 1–21 帧的旧位姿。
这里钉住**现状**(不是期望行为):改不改 D53 关联规则等所有者决定(见 D65 文档)。
"""
from __future__ import annotations

import collections

from nexwar_localizer import slioloc as L


def _stream(n: int = 50, period: float = 0.1, t0: float = 1000.0):
    """真包时序:第 i 帧点云帧头 t0+i*T;对应位姿帧头 +T+1.3 ms,位姿先到、点云后到。"""
    ev = []
    for i in range(n):
        ev.append(("pose", t0 + i * period + period + 0.0013))
        ev.append(("scan", t0 + (i + 1) * period))      # 下一帧点云(帧头 = 这帧结束)随后才到
    return ev


def _run(ev, shift: float = 0.0):
    scans = collections.deque(maxlen=L.SRC_KEEP)
    n, hit = 0, 0
    for kind, st in ev:
        if kind == "scan":
            n += 1
            scans.append((st, n))
        elif L.match_scan(scans, st - shift) is not None:
            hit += 1
    return hit


def test_现状_位姿先到_按位姿帧头对_对不上():
    ev = _stream()
    # 第一帧之前一帧点云都没有;之后位姿帧头离最近收到的那帧整整一个周期(> 50 ms)
    assert _run(ev) == 0


def test_对照假设_减一个扫描周期_对得上():
    ev = _stream()
    assert _run(ev, shift=0.1) >= len(ev) // 2 - 1
