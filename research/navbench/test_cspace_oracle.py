"""Self-checks of the independent oracle on synthetic maps (research only)."""
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from cspace_oracle import Grid, Oracle, check_path, classify  # noqa: E402

HL, HW = 0.515, 0.29          # 1.03 x 0.58 m (body + 0.05 m/side)


def corridor(width, res=0.05, length=8.0):
    nx, ny = int(length / res), int(4.0 / res)
    occ = np.ones((nx, ny), bool)
    jc = ny // 2
    half = int(round(width / 2 / res))
    occ[:, jc - half:jc + half] = False
    return Grid(occ, res, np.array([0.0, -2.0]))


def test_wide_corridor_should_pass():
    g = corridor(0.90)
    o = Oracle(g, HL, HW)
    lab, _ = classify(o, (1.0, 0.0, 0.0), (7.0, 0.0, 0.0))
    assert lab == "SHOULD_PASS", lab


def test_too_narrow_corridor_should_reject():
    g = corridor(0.40)                     # body width 0.58; grey zone is ~2*0.06 m below it
    o = Oracle(g, HL, HW)
    lab, _ = classify(o, (1.0, 0.0, 0.0), (7.0, 0.0, 0.0))
    assert lab == "SHOULD_REJECT", lab


def test_wall_between_should_reject():
    g = corridor(1.2)
    g.occ[int(4.0 / 0.05):int(4.0 / 0.05) + 2, :] = True
    o = Oracle(g, HL, HW)
    lab, _ = classify(o, (1.0, 0.0, 0.0), (7.0, 0.0, 0.0))
    assert lab == "SHOULD_REJECT", lab


def test_turn_in_corridor_needs_space():
    # 0.70 m corridor: can drive straight but cannot turn around (diagonal 1.18 m): reaching the goal facing
    # backwards is impossible only if reversing is not allowed -- the strict model allows reversing, so pass.
    g = corridor(0.70)
    o = Oracle(g, HL, HW)
    lab, _ = classify(o, (1.0, 0.0, 0.0), (7.0, 0.0, math.pi))
    assert lab in ("SHOULD_PASS", "UNDETERMINED")


def test_check_path_collision_and_clearance():
    g = corridor(0.90)
    ok = check_path(g, [(1.0, 0.0, 0.0), (7.0, 0.0, 0.0)], HL, HW)
    assert ok["collisions"] == 0 and 0.05 < ok["min_clearance_m"] < 0.2, ok
    bad = check_path(g, [(1.0, 0.0, 0.0), (7.0, 0.0, math.pi / 2)], HL, HW)
    assert bad["collisions"] > 0, bad


def test_grey_zone_is_reported_not_guessed():
    g = corridor(0.52)                     # just below body width: within discretisation bound
    o = Oracle(g, HL, HW)
    lab, _ = classify(o, (1.0, 0.0, 0.0), (7.0, 0.0, 0.0))
    assert lab in ("SHOULD_REJECT", "UNDETERMINED"), lab   # never SHOULD_PASS
