"""P0 T1: the PRODUCTION 2D map check, called unchanged (nexwar_agent.globalloc / prior_verify, read-only import).

Scan -> production wall layer: nexwar_localizer.obstacles.wall_cells (WALL_BAND 0.4-1.8 m above ground, 0.1 m cells,
200 x 200, >= 0.7 m from the body) -> cell centres exactly like nexwar_contract.obsbridge.Wall.points.
Difference from the robot (documented): the robot ORs ~1 s of frames while standing still; here one query cloud
(single scan S, or the 3 s local map L) is used for every method alike.
"""
from __future__ import annotations

import asyncio, math
from pathlib import Path

import numpy as np

import common as C  # noqa: F401  (sys.path for production packages)
from nexwar_agent import globalloc as G
from nexwar_agent import prior_verify as PV
from nexwar_localizer.obstacles import WALL_RES, WALL_SIZE, wall_cells


def wall_points(Slev, hs=C.HS):
    """levelled cloud (ground at z=-hs) -> production wall points (base frame, metres)"""
    b = wall_cells(Slev, hs)
    n, r = WALL_SIZE, WALL_RES
    idx = np.nonzero(b)[0]
    return [((i // n - n / 2 + 0.5) * r, (i % n - n / 2 + 0.5) * r) for i in idx]


class _GL:
    """minimal stand-in for nexwar_agent.globalloc.GlobalLoc that GlobalLocVerifier.verify needs (read-only)"""

    def __init__(self, m: G.Matcher, pts, memo=None):
        self.m, self.pts, self.memo = m, pts, memo
        self.ready, self.map_key = True, ("p0", "map")

    def scan_ref(self):
        return (0.0, 0.0, 0.0)

    def scan(self, since=-math.inf):
        return self.pts

    def still_valid(self, ref, odom=None):
        return True

    async def fits(self, pts, poses):
        return [self.m.fit(pts, p) for p in poses]

    async def locate(self, pts):
        # same point list -> same deterministic search result; cached so several candidate poses of one query share it
        if self.memo is not None and self.memo.get("id") == id(pts):
            return self.memo["cands"]
        c = self.m.search(pts)
        if self.memo is not None:
            self.memo.update(id=id(pts), cands=c)
        return c


class _RT:
    def __init__(self, gl):
        self.globalloc = gl


class Prod2D:
    def __init__(self, map_dir: Path):
        self.m = G.Matcher.from_dir(Path(map_dir))
        self._memo = {}

    def search(self, pts):
        """auto-find path: full-map search + decide(soft=False) -> (cands, accepted or None, why)"""
        try:
            cands = self.m.search(pts)
        except G.GlobalLocError as e:
            return [], None, f"error: {e}"
        best, why = G.decide(cands)
        return cands, best, why

    def verify(self, pts, pose):
        """operator-prior path: production GlobalLocVerifier.verify on a candidate pose (x, y, yaw_rad)"""
        v = asyncio.run(PV.GlobalLocVerifier(_RT(_GL(self.m, pts, self._memo))).verify(tuple(pose)))
        return {"ok": bool(v.ok), "ambiguous": bool(v.ambiguous), "why": v.why,
                "fit": v.detail.get("fit"), "sectors": v.detail.get("sectors"), "near_fit": v.detail.get("near_fit")}

    def fit(self, pts, pose):
        return self.m.fit(pts, pose)
