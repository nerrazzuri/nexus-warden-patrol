"""3D-P0 D04:真实调用路径 —— 代理的 ``Loc3DProvider`` 起真的 ``python -m nexwar_loc3d.worker`` 进程,
用合成请求 / 故障走一遍(不需要 scipy / small_gicp:这些用例在建地图模型之前就作废)。"""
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
                    local_radius_m=3.0)
    return dataclasses.replace(q, **kw)


def _prov(tmp_path: Path) -> Loc3DProvider:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    return Loc3DProvider([sys.executable, "-m", "nexwar_loc3d.worker", "--cache",
                          str(tmp_path / "cache")], env=env, hard_timeout_s=30.0)


async def test_真进程_换图_录包不在_没开在线_都作废进程不死(tmp_path):
    from nexwar_loc3d.mapmodel import manifest_digest
    d = tmp_path / "map"
    d.mkdir()
    (d / "frames.json").write_text("{}")
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_q(str(d)))                         # 摘要不对
        assert r.void == "map_mismatch" and r.decision == "no_result"
        good = manifest_digest(d)
        r = await p.evaluate(_q(str(d), map_digest=good, qid="q2"))   # 录包不在
        assert r.void == "capture_error" and r.decision == "no_result"
        r = await p.evaluate(_q(str(d), map_digest=good, qid="q3", capture_source="live",
                                bag_id=None))                     # worker 没开 --live
        assert r.void == "no_source"
        assert p.stats["started"] == 1                            # 一直是同一个进程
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
    proc.stdin.write((json.dumps(old) + "\n" + "not json\n").encode())
    await proc.stdin.drain()
    a = json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    b = json.loads(await asyncio.wait_for(proc.stdout.readline(), 30))
    proc.stdin.close()
    await proc.wait()
    assert a["void"] == "unsupported_schema" and a["req_id"] == "r-old" and "decision" not in a
    assert b["void"] == "bad_request" and b["req_id"] is None
