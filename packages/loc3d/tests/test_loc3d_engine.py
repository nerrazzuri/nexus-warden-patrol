"""3D-D02 / D05:合成地图上的端到端(构造真值)。要 scipy + small_gicp;没装就跳过。

T5(3D-BBS)要编好的 ``bbs_cli``:环境变量 ``NEXWAR_LOC3D_BBS_CLI`` 指向它才测,不然 T5 记 NOT_RUN。
"""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("scipy")
pytest.importorskip("small_gicp")

sys.path.insert(0, str(Path(__file__).parent))

import synth
from nexwar_loc3d.engine import U3Engine
from nexwar_loc3d.mapmodel import manifest_digest
from nexwar_loc3d.protocol import SCHEMA, parse_request
from nexwar_loc3d.query import Capture, Frame, OdomSample

BBS = os.environ.get("NEXWAR_LOC3D_BBS_CLI")
TRUTH = (12.0, 9.0, math.radians(35.0))


class FakeSource:
    """按构造真值出一个窗口:10 帧、里程站定(或在动)。"""

    def __init__(self, P, pose, *, moving=False, frames=11):
        self.P, self.pose, self.moving, self.n = P, pose, moving, frames

    def capture(self, t_ns, t_kind, local_s, map_dir):
        t0 = t_ns - int(local_s * 1e9)
        ts = np.linspace(t0, t_ns, self.n).astype(np.int64)
        fr = [Frame(int(t), synth.scan_at(self.P, *self.pose, rng=i)) for i, t in enumerate(ts)]
        od = [OdomSample(int(t), 0.3 * i / self.n if self.moving else 0.0, 0.0, 0.0)
              for i, t in enumerate(ts)]
        integ = {"n_frames": len(fr), "max_gap_s": float(np.max(np.diff(ts)) / 1e9),
                 "seq_gaps": 0, "neg_stamps": 0, "resends": 0, "reordered": 0}
        return Capture("bag:synthetic", int(t_ns), local_s, fr, od, integ), "", ""


@pytest.fixture(scope="module")
def maps(tmp_path_factory):
    root = tmp_path_factory.mktemp("loc3d")
    room, P = synth.write_map(root / "room", "room")
    cor, Pc = synth.write_map(root / "corridor", "corridor")
    return {"room": (room, P), "corridor": (cor, Pc), "root": root}


@pytest.fixture(scope="module")
def engine(maps):
    e = U3Engine(bbs_cli=BBS, cache=maps["root"] / "cache", threads=2)
    yield e
    e.close()


def _req(map_dir, **kw):
    d = {"schema": SCHEMA, "req_id": kw.pop("req_id", "r1"), "map_dir": str(map_dir),
         "map_digest": kw.pop("digest", None) or manifest_digest(map_dir),
         "capture": {"source": "bag", "bag": "/synthetic", "t_ns": 10_000_000_000,
                     "t_kind": "bag"},
         "loc_session": 1, "backend_epoch": "e1", "src_seq": 5, "attempt_id": "a1",
         "deadline_s": 120.0}
    d.update(kw)
    return parse_request(json.dumps(d))


def _err(ev, truth=TRUTH):
    p = ev["position"]
    return math.hypot(p["x"] - truth[0], p["y"] - truth[1]), \
        abs((ev["heading"]["yaw_deg"] - math.degrees(truth[2]) + 180) % 360 - 180)


def test_对的图_找到构造真值_分项证据齐(engine, maps):
    room, P = maps["room"]
    out = engine.handle(_req(room), FakeSource(P, TRUTH))
    assert out["schema"] == SCHEMA and out["status"] == "done" and "decision" not in out
    assert out["identity"]["status"] == "VALID"
    for form in ("S", "L"):
        ev = out["forms"][form]
        d, a = _err(ev)
        assert d < 0.3 and a < 3.0, (form, d, a)
        assert ev["input_integrity"]["status"] == "VALID"
        assert ev["candidate_recall"]["status"] == "UNKNOWN"     # 没有独立真值
        assert ev["pose_correctness"]["status"] == "UNKNOWN"     # 永远不冒充
        assert ev["research_gate"]["research_only"] is True
        assert ev["research_gate"]["decision"] == "accept"
        assert ev["seed"]["authoritative"] is False
        assert "superlio_converge" in ev["seed"]["requires"]
        per = ev["search"]["per_source"]
        assert per["T1"]["status"] in ("OK", "EMPTY") and per["T3"]["complete"]
        assert per["T3"]["range"]["yaw_bins_done"] == 72
        if BBS is None:
            assert per["T5"]["status"] == "NOT_RUN"
            assert ev["search"]["status"] == "INCOMPLETE"          # 少一个源 = 不完整
        cons = ev["candidate_consistency"]
        assert cons["same_sensor"] is True and cons["n_agree"] >= 1
        assert ev["direction_degeneracy"]["status"] == "VALID"
        assert ev["map_coverage"]["inside_bbox"] is True
        assert ev["freshness"]["status"] == "NOT_APPLICABLE"


def test_错图_不被研究门接受(engine, maps):
    room, P = maps["room"]
    cor, _ = maps["corridor"]
    out = engine.handle(_req(cor), FakeSource(P, TRUTH))
    for form in ("S", "L"):
        gate = out["forms"][form]["research_gate"]
        assert gate["decision"] != "accept", (form, out["forms"][form]["position"])


def test_换图_摘要不对_不算(engine, maps):
    room, P = maps["room"]
    out = engine.handle(_req(room, digest="0" * 64), FakeSource(P, TRUTH))
    assert out["status"] == "void" and out["void"] == "map_mismatch" and not out["forms"]
    assert out["identity"]["status"] == "INVALID"
    assert engine._m is None                                        # 旧模型丢掉


def test_在动_L不拼_S照算(engine, maps):
    room, P = maps["room"]
    out = engine.handle(_req(room), FakeSource(P, TRUTH, moving=True))
    L, S = out["forms"]["L"], out["forms"]["S"]
    assert L["input_integrity"]["status"] == "INVALID"
    assert L["search"]["status"] == "NOT_RUN" and L["seed"] is None
    assert S["input_integrity"]["status"] == "VALID" and _err(S)[0] < 0.3


def test_截止_超时作废不冒充(engine, maps):
    room, P = maps["room"]
    out = engine.handle(_req(room, deadline_s=0.1), FakeSource(P, TRUTH))
    assert out["status"] == "void" and out["void"] == "timeout"


def test_走廊_沿向退化量得出来(engine, maps):
    room, P = maps["room"]
    cor, Pc = maps["corridor"]
    t = (30.0, 2.0, 0.0)
    oc = engine.handle(_req(cor, forms=["L"]), FakeSource(Pc, t))["forms"]["L"]
    orr = engine.handle(_req(room, forms=["L"]), FakeSource(P, TRUTH))["forms"]["L"]
    dc, dr = oc["direction_degeneracy"], orr["direction_degeneracy"]
    assert dc["hmin"] < 0.2 * dr["hmin"], (dc, dr)
    # 最弱方向沿走廊(x 轴,0° 或 180°)
    assert min(dc["weak_dir_deg"], 180 - dc["weak_dir_deg"]) < 10.0
    assert dc["threshold"] is None                                 # 只报告,不判


def test_局部重定位_只筛候选_先验作种子(engine, maps):
    room, P = maps["room"]
    near = engine.handle(_req(room, level="local", prior=[12.5, 9.3, 30.0], local_radius_m=3.0,
                              forms=["L"]), FakeSource(P, TRUTH))["forms"]["L"]
    assert near["search"]["level"] == "local"
    assert near["search"]["local"]["radius_m"] == 3.0
    assert "PRIOR" in near["search"]["per_source"]
    assert _err(near)[0] < 0.3
    far = engine.handle(_req(room, level="local", prior=[3.0, 15.0, 0.0], local_radius_m=2.0,
                             forms=["L"]), FakeSource(P, TRUTH))["forms"]["L"]
    kept = far["search"]["local"]["kept"]
    assert all(after <= before for before, after in kept.values())
    # 先验错了:局部只能在先验附近给解,不会跳到真值(是否接受由研究门 / 调用方升级全局决定)
    assert math.hypot(far["position"]["x"] - 3.0, far["position"]["y"] - 15.0) < 3.5
