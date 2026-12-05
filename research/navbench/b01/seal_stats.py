#!/usr/bin/env python3
"""E-B01-BAND-01: how often the production `sealed` seal holds on real data (research only).
Re-feeds the recorded grids (grids.npz: occ/known + odom pose at acquisition) through the production
ObstacleView._seal_note (which calls _seal_changed) and counts: re-seal because the robot moved
(> MEMORY_STILL_M; back = memory_s) vs re-seal because the visible scene within SEAL_R changed
(back = 0, i.e. sealed degenerates to strict)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
for _p in ("packages/contract/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / _p))
from nexwar_agent.obstacles import ObstacleView, _Frame  # noqa: E402


def changed_cells(a, b) -> int:
    """Research copy of production _seal_changed (obstacles.py:724-748) that returns HOW MANY cells
    triggered instead of a bool (diagnostic only; the seal decision itself uses production code)."""
    from nexwar_agent.obstacles import SEAL_R, _dilate
    import math
    n = b.size
    c = (np.arange(n) - n / 2 + 0.5) * b.res
    lx = np.broadcast_to(c[:, None], (n, n)).ravel()
    ly = np.broadcast_to(c[None, :], (n, n)).ravel()
    sel = (b.occ == 1) & (np.hypot(lx, ly) <= SEAL_R)
    if not sel.any():
        return 0
    lx, ly = lx[sel], ly[sel]
    cb, sb = math.cos(b.pose[2]), math.sin(b.pose[2])
    wx, wy = b.pose[0] + cb * lx - sb * ly, b.pose[1] + sb * lx + cb * ly
    ca, sa = math.cos(a.pose[2]), math.sin(a.pose[2])
    dx, dy = wx - a.pose[0], wy - a.pose[1]
    ax, ay = ca * dx + sa * dy, -sa * dx + ca * dy
    m = a.size
    r = np.floor(ax / a.res + m / 2).astype(int)
    k = np.floor(ay / a.res + m / 2).astype(int)
    inb = (r >= 0) & (r < m) & (k >= 0) & (k < m)
    idx = r[inb] * m + k[inb]
    near = _dilate(a.occ.reshape(m, m).astype(bool)).ravel()
    return int(((a.known[idx] == 1) & ~near[idx]).sum())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    a = ap.parse_args()
    z = np.load(a.run / "grids.npz")
    n = int(z["size"])
    res = float(z["res"])
    ok = (z["check"] == "ok") & np.isfinite(z["pose"]).all(1)
    v = ObstacleView(monotonic=lambda: 0.0)
    v.band_policy = "sealed"
    counts = {"frames": 0, "reseal_moved": 0, "reseal_changed": 0, "kept": 0}
    still_frames = 0
    still_broken = 0
    still_valid = 0
    prev_pose = None
    ncells = []
    for i in np.nonzero(ok)[0]:
        f = _Frame(at=float(z["t"][i]), pose=tuple(float(x) for x in z["pose"][i]),
                   occ=np.unpackbits(z["occ"][i])[:n * n].astype(np.uint8),
                   known=np.unpackbits(z["known"][i])[:n * n].astype(np.uint8), size=n, res=res)
        ref0 = v._seal_ref
        v._seal_note(f)
        if v._seal_ref is f and v._seal_back == 0 and ref0 is not None:
            ncells.append(changed_cells(ref0, f) + changed_cells(f, ref0))
        counts["frames"] += 1
        if v._seal_ref is f:
            if v._seal_back > 0:
                counts["reseal_moved"] += 1
            else:
                counts["reseal_changed"] += 1
        else:
            counts["kept"] += 1
        # "still" = robot within 0.02 m / 0.02 rad of previous frame
        if prev_pose is not None and np.hypot(f.pose[0] - prev_pose[0], f.pose[1] - prev_pose[1]) < 0.02 \
                and abs(f.pose[2] - prev_pose[2]) < 0.02:
            still_frames += 1
            still_valid += int(v._seal_back > 0)
            if v._seal_ref is f and v._seal_back == 0 and ref0 is not None:
                still_broken += 1
        prev_pose = f.pose
    counts["still_frames"] = still_frames
    counts["still_frames_seal_broken"] = still_broken
    counts["still_frames_seal_valid_frac"] = round(still_valid / still_frames, 3) if still_frames else None
    counts["still_break_rate_per_min"] = round(still_broken / (still_frames / 9.8 / 60), 2) if still_frames else None
    if ncells:
        counts["changed_cells_per_break_q10_50_90"] = np.quantile(ncells, [0.1, 0.5, 0.9]).tolist()
        counts["breaks_with_le2_cells_frac"] = round(float(np.mean(np.array(ncells) <= 2)), 3)
    print(json.dumps(counts))
    (a.run / "seal_stats.json").write_text(json.dumps(counts, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
