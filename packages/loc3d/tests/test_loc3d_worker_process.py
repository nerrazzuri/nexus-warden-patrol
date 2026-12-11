"""3D-P0 D04:真实调用路径 —— 代理的 ``Loc3DProvider`` 起真的 ``python -m nexwar_loc3d.worker`` 进程,
用合成请求 / 故障走一遍(不需要 scipy / small_gicp:这些用例在建地图模型之前就作废)。
第 3 轮:``loc3d/3`` 工程模式 —— 地图要 D81 身份,先预热(不挂在请求截止上),
没热好回 ``map_not_ready``。"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

from nexwar_agent.shadow3d import Loc3DProvider, ShadowQuery

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="进程组 / rlimit 只在 Linux 上测")


def _q(map_dir: str, **kw) -> ShadowQuery:
    q = ShadowQuery(qid="q1", wall_ms=1, mono_s=1.0, map_ref=("m", "1"), map_dir=map_dir,
                    loc_session=3, src_epoch="e-1", src_seq=7, candidate=(1.0, 2.0, 0.1),
                    candidate_gen=1, prod_verify_ok=False, prod_verify_why="x",
                    prod_ambiguous=False, prod_detail_json="{}", prod_committed=False,
                    prod_verify_s=0.1, icp_quality=None, stage="reloc", attempt_id="A1",
                    bag_id="/nonexistent/bag", capture_sensor_ns=1_700_000_000_000_000_000,
                    map_digest="0" * 64, level="local", prior_deg=(1.0, 2.0, 5.7),
                    local_radius_m=3.0, map_identity=("m", "1", "tree_sha256/v1", "0" * 64),
                    window=(1.0, 2.0, 5.7, 3.0, 20.0),
                    window_trust_json=json.dumps({"verified": True}))
    return dataclasses.replace(q, **kw)


def _prov(tmp_path: Path) -> Loc3DProvider:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    return Loc3DProvider([sys.executable, "-m", "nexwar_loc3d.worker", "--cache",
                          str(tmp_path / "cache")], env=env, hard_timeout_s=30.0)


async def _until_ready(p, q, tries=60):
    """预热是后台的:没热好回 map_not_ready(不是「没找到」);等它出结论。"""
    import asyncio
    for i in range(tries):
        r = await p.evaluate(dataclasses.replace(q, qid=f"{q.qid}-{i}"))
        if r.void != "map_not_ready":
            return r
        await asyncio.sleep(0.2)
    return r


async def test_真进程_换图_图坏_没开在线_都作废进程不死(tmp_path):
    from nexwar_loc3d.mapident import d81_digest
    d = tmp_path / "map"
    d.mkdir()
    (d / "frames.json").write_text("{}")
    p = _prov(tmp_path)
    try:
        r = await _until_ready(p, _q(str(d)))                    # D81 身份对不上
        assert r.void == "map_mismatch" and r.decision == "no_result" and r.pose is None
        good = ("m", "1", "tree_sha256/v1", d81_digest(d))
        r = await _until_ready(p, _q(str(d), map_identity=good, qid="q2"))   # 图本身坏(没点云)
        assert r.void == "map_error" and r.decision == "no_result"
        r = await p.evaluate(_q(str(d), map_identity=good, qid="q3", capture_source="live",
                                bag_id=None))                     # worker 没开 --live
        assert r.void == "no_source"
        assert p.stats["started"] == 1 and p.stats["killed"] == 0  # 一直是同一个进程
        r = await p.evaluate(_q(str(d), map_identity=None, qid="q4"))  # 旧图:不送
        assert r.void == "legacy_map_no_manifest"
    finally:
        await p.close()


async def test_真进程_旧协议请求_回不支持(tmp_path):
    import asyncio
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nexwar_loc3d.worker", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, env=env)
    old = {"req_id": "r-old", "bag": "/b", "t_ns": 1, "map_dir": "/m", "map_digest": "x"}
    v2 = dict(old, schema="loc3d/2", req_id="r-v2")
    proc.stdin.write((json.dumps(old) + "\n" + json.dumps(v2) + "\n" + "not json\n").encode())
    await proc.stdin.drain()
    a = json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    a2 = json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    b = json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    proc.stdin.close()
    await proc.wait()
    assert a["void"] == "unsupported_schema" and a["req_id"] == "r-old" and "decision" not in a
    assert a2["void"] == "unsupported_schema" and a2["forms"] == {}    # 第 2 轮协议也不认
    assert b["void"] == "bad_request" and b["req_id"] is None
