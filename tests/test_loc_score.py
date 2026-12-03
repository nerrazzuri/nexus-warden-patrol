"""实验 A 最小工具(tools/loc_score.py):合成房间里,生产打分函数在真位姿 / 扰动位姿上的表现;扰动的
三维、二维一致;不适用记 None 不记 0;z 扰动二维不适用;Recall@K;
经 loc_baseline 跑出「已测量、未判定」。"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


S = _load("loc_score")
B = _load("loc_baseline")
TRUTH = (5.5, 4.0, 0.3)


def _room():
    """12 × 8 m 的屋子,墙高 2.5 m;里面一段隔墙、一根方柱(破对称)。"""
    pts = []
    zs = np.arange(0.0, 2.5, 0.1)

    def wall(a, b):
        n = int(math.hypot(b[0] - a[0], b[1] - a[1]) / 0.05) + 1
        for t in np.linspace(0, 1, n):
            x, y = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
            pts.extend((x, y, z) for z in zs)
    for a, b in (((0, 0), (12, 0)), ((12, 0), (12, 8)), ((12, 8), (0, 8)), ((0, 8), (0, 0)),
                 ((4, 0), (4, 3)), ((8, 5), (9, 5)), ((9, 5), (9, 6)), ((9, 6), (8, 6)),
                 ((8, 6), (8, 5))):
        wall(a, b)
    walls = np.array(pts)
    gx, gy = np.meshgrid(np.arange(0.1, 12, 0.1), np.arange(0.1, 8, 0.1))
    floor = np.stack([gx.ravel(), gy.ravel(), np.zeros(gx.size)], axis=1)
    return walls, floor


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    from nexwar_localizer import slioloc as L
    from nexwar_localizer.backend import FRAMES_FILE
    from nexwar_localizer.frames import Frames
    d = tmp_path_factory.mktemp("prior")
    fr = Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0), sensor_forward=(1.0, 0.0, 0.0),
                sensor_height=0.5)
    fr.save(d / FRAMES_FILE)
    walls, floor = _room()
    L.write_pcd(d / L.MAP_FILE, np.vstack([walls, floor]) - [0, 0, 0.0])
    res, ox, oy, w, h = 0.05, -1.0, -1.0, 280, 200
    img = np.full((h, w), 254, dtype=np.uint8)
    c = np.floor((walls[:, 0] - ox) / res).astype(int)
    r = np.floor((walls[:, 1] - oy) / res).astype(int)
    img[h - 1 - r, c] = 0
    (d / "floor.pgm").write_bytes(f"P5\n{w} {h}\n255\n".encode() + img.tobytes())
    (d / "floor.yaml").write_text(f"image: floor.pgm\nmode: trinary\nresolution: {res}\n"
                                  f"origin: [{ox}, {oy}, 0.0]\nnegate: 0\n"
                                  "occupied_thresh: 0.65\nfree_thresh: 0.196\n")
    x, y, yaw = TRUTH
    pts = np.vstack([walls, floor]) - [x, y, 0.5]
    pts = pts[np.hypot(pts[:, 0], pts[:, 1]) <= 10.0]
    cz, sz = math.cos(-yaw), math.sin(-yaw)
    scan = pts @ np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]).T
    return d, fr, [scan.astype(np.float32)] * 3


def test_扰动_三维二维是同一个刚体变换(site):
    _d, fr, _s = site
    p, q = fr.to_mola(*TRUTH)
    for dx, dy, dw, dz in ((1, 0, 0, 0), (0, -3, 0.5, 0), (0.5, 0.5, -0.2, 0.3)):
        p2, q2, b2 = S.perturb(fr, p, q, dx, dy, dw, dz)
        got = fr.to_map2d(p2, q2)
        assert all(abs(a - b) < 1e-6 for a, b in zip(got, b2, strict=True))


def test_固定位姿打分_真位姿最高_z_二维不适用_候选能找回(site):
    d, _fr, scans = site
    r = S.measure(d, scans, pose2d=TRUTH)
    assert abs(r["lidar_height_m"] - 0.5) < 0.05 and r["lidar_height_from"] == "fit_ground"
    rows = {(x["kind"], tuple(x["delta"])): x for x in r["rows"]}
    t = rows[("truth", (0.0, 0.0, 0.0, 0.0))]
    assert t["score3d"] > 0.9 and t["score2d"] > 0.7 and t["runtime_2d_verdict"]["ok"]
    for k, x in rows.items():
        if k[0] in ("x", "y") and max(abs(k[1][0]), abs(k[1][1])) >= 1.0:
            assert x["score3d"] < t["score3d"] and x["score2d"] < t["score2d"], k
        if k[0] == "z":
            assert x["score2d"] is None and x["why_not2d"] == "二维没有高度维"
            assert x["score3d"] is not None
    assert r["recall"]["applicable"] and r["recall"]["rank"] is not None \
        and r["recall"]["hit@3"]


def test_点不够是不适用_不是零分(site):
    d, _fr, _s = site
    few = [np.array([[1.0, 0.0, 0.0]] * 5, dtype=np.float32)]
    r = S.measure(d, few, pose2d=TRUTH, lidar_height_m=0.5)
    t = r["rows"][0]
    assert t["score3d"] is None and not t["applicable3d"]
    assert t["score2d"] is None and not t["applicable2d"] and "墙体点" in t["why_not2d"]
    assert r["recall"]["applicable"] is False


def test_经基线工具跑_已测量未判定_重复一致(site, tmp_path):
    d, _fr, scans = site
    store = tmp_path / "store"
    store.mkdir()
    (store / "prior").symlink_to(d)
    np.save(store / "s.npy", scans[0])
    c = B.Case("A9", "score", "t", (), "", required=True, params={
        "prior": "prior", "prior_sha256": B._sha256(store / "prior"), "scans": ["s.npy"],
        "scans_sha256": [B._sha256(store / "s.npy")], "pose2d": list(TRUTH),
        "truth_source": "synthetic", "grid": {"xy_m": [1.0]}})
    o = B.run_cases([c], root=None, store=store, work=tmp_path / "w", repeat=2)["outcomes"][0]
    assert o["result"] == "NOT_RUN" and o["note"].startswith("已测量、未判定")
    assert "敏感性分析" in o["note"] and o["observed"]["rows"]
    assert json.loads((tmp_path / "w" / "A9" / "repeat-02" / "score.json").read_text())["rows"]
