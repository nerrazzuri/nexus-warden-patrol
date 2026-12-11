"""3D-D02 / D05:合成地图上的端到端(构造真值)。要 scipy + small_gicp;没装就跳过。

T5(3D-BBS):复现模式要冻结的 ``bbs_cli``(``NEXWAR_LOC3D_BBS_CLI``);工程模式要 ``bbs_cli2``
(``NEXWAR_LOC3D_BBS_CLI2``,没设就找 ``runs/bbs/bbs_cli2``)。都没有 → T5 记 NOT_RUN。
第 3 轮起请求是 ``loc3d/3``(见 ``loc3dreq``),默认工程模式。
"""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("scipy")
pytest.importorskip("small_gicp")

sys.path.insert(0, str(Path(__file__).parent))

import loc3dreq
import synth
from nexwar_loc3d.engine import U3Engine
from nexwar_loc3d.protocol import SCHEMA
from nexwar_loc3d.query import Capture, Frame, OdomSample

BBS = os.environ.get("NEXWAR_LOC3D_BBS_CLI")
_B2 = Path(__file__).resolve().parents[3] / "runs" / "bbs" / "bbs_cli2"
BBS2 = os.environ.get("NEXWAR_LOC3D_BBS_CLI2") or (str(_B2) if _B2.exists() else None)
TRUTH = (12.0, 9.0, math.radians(35.0))


class FakeSource:
    """按构造真值出一个窗口:10 帧、里程站定(或在动)。"""

    def __init__(self, P, pose, *, moving=False, frames=11, native=False):
        self.P, self.pose, self.moving, self.n = P, pose, moving, frames
        self.native = native          # 第 4 轮:构造「驱动给了原生采集身份」的情形

    def capture(self, t_ns, t_kind, local_s, map_dir):
        t0 = t_ns - int(local_s * 1e9)
        ts = np.linspace(t0, t_ns, self.n).astype(np.int64)
        fr = [Frame(int(t), synth.scan_at(self.P, *self.pose, rng=i)) for i, t in enumerate(ts)]
        od = [OdomSample(int(t), 0.3 * i / self.n if self.moving else 0.0, 0.0, 0.0)
              for i, t in enumerate(ts)]
        integ = {"n_frames": len(fr), "max_gap_s": float(np.max(np.diff(ts)) / 1e9),
                 "seq_gaps": 0, "neg_stamps": 0, "resends": 0, "reordered": 0}
        if self.native:
            integ["native"] = {"available": True, "restamped": 0, "sensor_seq_not_increasing": 0,
                               "driver_boots": 1, "fields_missing": 0, "clock_verified": True}
        return Capture("bag:synthetic", int(t_ns), local_s, fr, od, integ), "", ""


@pytest.fixture(scope="module")
def maps(tmp_path_factory):
    root = tmp_path_factory.mktemp("loc3d")
    room, P = synth.write_map(root / "room", "room")
    cor, Pc = synth.write_map(root / "corridor", "corridor")
    return {"room": (room, P), "corridor": (cor, Pc), "root": root}


@pytest.fixture(scope="module")
def engine(maps):
    e = U3Engine(bbs_cli=BBS, cache=maps["root"] / "cache", threads=2, bbs_cli2=BBS2)
    yield e
    e.close()


_req = loc3dreq.req


def run(engine, map_dir, src, **kw):
    """预热(不算在请求截止里)→ 发请求。"""
    if kw.get("mode", "engineered") == "engineered":
        loc3dreq.warm(engine, map_dir, kw.get("digest"))
    return engine.handle(_req(map_dir, **kw), src)


def _err(ev, truth=TRUTH):
    p = ev["position"]
    return math.hypot(p["x"] - truth[0], p["y"] - truth[1]), \
        abs((ev["heading"]["yaw_deg"] - math.degrees(truth[2]) + 180) % 360 - 180)


def test_对的图_找到构造真值_分项证据齐(engine, maps):
    room, P = maps["room"]
    out = run(engine, room, FakeSource(P, TRUTH, native=True))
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
        per = ev["search"]["per_source"]
        assert per["T1"]["status"] in ("OK", "EMPTY") and per["T3"]["complete"]
        assert per["T3"]["range"]["yaw_bins_done"] == 72
        if BBS2 is None:
            assert per["T5"]["status"] == "NOT_RUN"
            assert ev["search"]["status"] == "INCOMPLETE"          # 少一个源 = 不完整
            assert ev["seed"] is None                               # 没搜完不给种子
        else:
            assert ev["search"]["status"] == "VALID", per["T5"]
            eng = ev["engineering"]
            if form == "S":                                  # 第 4 轮 B4:S 只当候选 / 诊断
                assert eng["role"] == "candidate_diagnostic" and not eng["usable"]
                assert "S_candidate_diagnostic_only" in eng["blockers"] and ev["seed"] is None
            elif eng["usable"]:
                assert ev["seed"]["authoritative"] is False
                assert "superlio_converge" in ev["seed"]["requires"]
            else:                                            # 有卡点就不给种子、写明卡在哪
                assert ev["seed"] is None and ev["seed_withheld"], eng
        cons = ev["candidate_consistency"]
        assert cons["same_sensor"] is True and cons["n_agree"] >= 1
        assert ev["direction_degeneracy"]["status"] == "VALID"
        assert ev["map_coverage"]["inside_bbox"] is True
        assert ev["freshness"]["status"] == "NOT_APPLICABLE"


def test_错图_不被研究门接受(engine, maps):
    room, P = maps["room"]
    cor, _ = maps["corridor"]
    out = run(engine, cor, FakeSource(P, TRUTH))
    for form in ("S", "L"):
        gate = out["forms"][form]["research_gate"]
        assert gate["decision"] != "accept", (form, out["forms"][form]["position"])


def test_换图_摘要不对_不算(engine, maps):
    room, P = maps["room"]
    out = run(engine, room, FakeSource(P, TRUTH), digest="0" * 64)
    assert out["status"] == "void" and out["void"] == "map_mismatch" and not out["forms"]
    assert engine._bundle is None                                   # 旧模型丢掉
    # 复现模式:D63 清单摘要对不上
    out = run(engine, room, FakeSource(P, TRUTH), mode="research_repro", digest="0" * 64)
    assert out["status"] == "void" and out["void"] == "map_mismatch" and not out["forms"]
    assert out["identity"]["status"] == "INVALID"
    assert engine._m is None


def test_在动_L不拼_S照算(engine, maps):
    room, P = maps["room"]
    out = run(engine, room, FakeSource(P, TRUTH, moving=True))
    L, S = out["forms"]["L"], out["forms"]["S"]
    assert L["input_integrity"]["status"] == "INVALID"
    assert L["search"]["status"] == "NOT_RUN" and L["seed"] is None
    assert S["input_integrity"]["status"] == "VALID" and _err(S)[0] < 0.3


def test_截止_超时作废不冒充(engine, maps):
    room, P = maps["room"]
    out = run(engine, room, FakeSource(P, TRUTH), deadline_s=0.1)
    assert out["status"] == "void" and out["void"] == "timeout"
    assert out["forms"] == {} and out["partial_diag"]["not_evidence"] is True


def test_走廊_沿向退化量得出来(engine, maps):
    room, P = maps["room"]
    cor, Pc = maps["corridor"]
    t = (30.0, 2.0, 0.0)
    oc = run(engine, cor, FakeSource(Pc, t), forms=["L"])["forms"]["L"]
    orr = run(engine, room, FakeSource(P, TRUTH), forms=["L"])["forms"]["L"]
    dc, dr = oc["direction_degeneracy"], orr["direction_degeneracy"]
    assert dc["hmin"] < 0.2 * dr["hmin"], (dc, dr)
    # 最弱方向沿走廊(x 轴,0° 或 180°)
    assert min(dc["weak_dir_deg"], 180 - dc["weak_dir_deg"]) < 10.0
    assert dc["threshold"] is None                                 # 只报告,不判


def test_局部重定位_窗口内搜_出窗就丢_先验精配只作诊断(engine, maps):
    """第 3 轮替换第 1 轮的「只筛候选、先验作种子」(那是缺陷 R2-1a / R2-2a 的行为)。"""
    room, P = maps["room"]
    trust = {"verified": True, "source": "test"}
    near = run(engine, room, FakeSource(P, TRUTH), level="local", prior=[12.5, 9.3, 30.0],
               local_radius_m=3.0, yaw_half_deg=30.0, trust=trust, forms=["L"])
    ev = near["forms"]["L"]
    per = ev["search"]["per_source"]
    # 第 4 轮 E:局部配置 local_eng/v2 = T3 有界 + 精配;T5 窗口充分性没证明 → 不跑、不进分母
    assert ev["search"]["scope"] == "window" and ev["search"]["applicable"] == ["T3"]
    assert ev["search"]["config"] == "local_eng/v2"
    assert ev["search"]["config_prev"]["applicable"] == ["T3", "T5"]
    assert per["T5"]["status"] == "SKIPPED" and not per["T5"]["applicable"]
    assert per["T5"]["range"]["kind"] == "window_sufficiency_unproven"
    assert per["T1"]["status"] == "SKIPPED"                        # 不重复全图二维
    assert per["T3"]["range"]["kind"] == "local_elev"
    assert "PRIOR" not in per and ev["prior_seeded"]["used_in_pool"] is False
    assert _err(ev)[0] < 0.3
    assert near["escalate"]["to"] is None and near["escalate"]["why"] == "found_in_window"
    far = run(engine, room, FakeSource(P, TRUTH), level="local", prior=[3.0, 15.0, 0.0],
              local_radius_m=2.0, yaw_half_deg=30.0, trust=trust, forms=["L"])
    fev = far["forms"]["L"]
    if fev["position"]["status"] != "NOT_RUN":                     # 有解:一定在窗口里
        assert math.hypot(fev["position"]["x"] - 3.0, fev["position"]["y"] - 15.0) <= 2.0
    assert far["escalate"]["to"] == "global" and fev["seed"] is None


def test_复现模式_冻结路径照旧_不收局部(engine, maps):
    room, P = maps["room"]
    out = run(engine, room, FakeSource(P, TRUTH), mode="research_repro", forms=["S"])
    S = out["forms"]["S"]
    assert out["mode"] == "research_repro" and _err(S)[0] < 0.3
    assert S["search"]["per_source"]["T3"]["range"]["kind"] == "whole_map_elev"
    with pytest.raises(Exception, match="局部"):
        _req(room, mode="research_repro", level="local", prior=[1, 2, 3])


def test_轻量核验_不搜候选(engine, maps):
    room, P = maps["room"]
    out = run(engine, room, FakeSource(P, TRUTH), op="check", level="tracking",
              pose=[12.1, 9.05, 34.0], forms=["S"])
    S = out["forms"]["S"]
    assert S["light_check"]["shift_m"] < 0.3 and S["seed"] is None
    assert S["search"]["status"] == "NOT_APPLICABLE" and "per_source" not in S
