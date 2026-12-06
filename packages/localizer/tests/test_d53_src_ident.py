"""D53:定位器给每帧位姿配上源端采样身份(引擎会话号 + 对上的雷达帧序号)。

真实 Super-LIO 不给序号、不给会话,位姿时间戳也不等于雷达帧头时间(12-03 POC 录包:差的中位约
1 ms,97–98% 在 50 ms 内)—— 所以身份是按时间**推出来**的,这里只测推法本身。"""
from __future__ import annotations

import struct

from nexwar_localizer import slioloc as L
from nexwar_localizer.core import Estimate, LocalizerCore
from nexwar_localizer.frames import Frames, mat_to_quat

from nexwar_contract.locbridge import Pose

FLAT = Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
              sensor_height=0.0)
M = ("estate-1", "7")


def _raw(sec, ns):
    return b"\x00\x01\x00\x00" + struct.pack("<iI", sec, ns) + b"rest"


def test_帧头时间从原始CDR读_读不出回None():
    assert L.scan_stamp(_raw(100, 500_000_000)) == 100.5
    assert L.scan_stamp(b"\x00\x01") is None


def test_位姿对最近的雷达帧_超过容差不对():
    scans = [(10.0, 1), (10.1, 2), (10.2, 3)]
    assert L.match_scan(scans, 10.101) == 2
    assert L.match_scan(scans, 10.149) == 2
    assert L.match_scan(scans, 10.151) == 3
    assert L.match_scan(scans, 10.3 + L.SRC_MATCH_S + 0.001) is None, "对不上 = 不给身份"
    assert L.match_scan([], 10.0) is None


class 钟:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _est(stamp, src):
    R = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    return Estimate(stamp=stamp, p=(0.0, 0.0, 0.0), q=mat_to_quat(R), quality=0.95, src_seq=src)


def _poses(core):
    return [m for m in core.drain() if isinstance(m, Pose)]


def test_核心_带上会话号和序号_引擎重启换会话号_对不上的帧不带():
    c = 钟()
    core = LocalizerCore(monotonic=c)
    core.prior_loaded(M, FLAT)
    core.backend_started()
    assert core.relocalized(req=1, x=0.0, y=0.0, yaw=0.0, sigma=0.5, human=True)
    e1 = core.src_epoch
    got = []
    for i in range(1, 6):
        c.t += 0.1
        core.on_scan(1000)
        core.on_estimate(_est(5000.0 + 0.1 * i, i if i != 3 else None))
        got += _poses(core)
    assert got, "要有位姿出来"
    for p in got:
        if p.src_seq is None:
            assert p.src_epoch is None
        else:
            assert p.src_epoch == e1
    assert [p.src_seq for p in got] == [1, 2, None, 4, 5]
    core.backend_started()
    assert core.src_epoch != e1 and core.src_epoch.split("-")[0] == e1.split("-")[0]
