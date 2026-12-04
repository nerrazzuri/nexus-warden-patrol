"""tools/loc_run_stability.py:无真值时「稳不稳」的指标(用户 12-05 后端对照)。"""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "loc_run_stability", Path(__file__).resolve().parents[1] / "tools" / "loc_run_stability.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)


def test_静止稳住_不算发散_停顿按接收时刻数():
    t = [i * 0.1 for i in range(200)]
    xy = [(1.0 + 0.01 * math.sin(i), -5.0, 0.1) for i in range(200)]
    recv = list(t)
    recv[100:] = [r + 2.0 for r in recv[100:]]          # 中间停了 2 秒
    s = M.stability(t, xy, recv)
    assert s["frames"] == 200 and not s["diverged"] and s["drift_max_m"] < 0.05
    assert s["gaps"] == 1 and s["gap_max_s"] == 2.1
    assert (s["x"], s["y"]) == (1.0, -5.0) and s["yaw_deg"] == 5.7


def test_先稳后飘_记第一次离收敛位置超过5米的时刻():
    t = [i * 0.1 for i in range(400)]
    xy = [(0.0, 0.0, 0.0) if i < 300 else (0.05 * (i - 300) ** 1.5, 0.0, 0.0) for i in range(400)]
    s = M.stability(t, xy)
    assert s["diverged"] and 30.0 < s["diverged_at_s"] < 40.0


def test_帧太少只报帧数():
    assert M.stability([0.0, 0.1], [(0, 0, 0), (0, 0, 0)]) == {"frames": 2}
