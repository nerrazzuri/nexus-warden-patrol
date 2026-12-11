"""D63(开发第 6 阶段):D54 影子接真 U3 —— 整个定位尝试的各步、精确对齐、独立进程有界队列。

这里只测接线(提供者用假的计算进程);真 U3 在回放机上跑的结果见 D63 文档。
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest
from test_d54_shadow3d import _q, _rows
from test_runtime_localizer import (
    _候选不等时间,  # noqa: F401 - autouse 夹具跟着用
    台子,
)
from test_runtime_maps import _cmd

from nexwar_agent import shadow3d
from nexwar_agent.shadow3d import Shadow3D, ShadowResult, U3Provider

TOOLS = Path(__file__).resolve().parents[3] / "tools"


def _worker_mod():
    spec = importlib.util.spec_from_file_location("u3_worker", TOOLS / "u3_worker.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


FAKE = r'''
import json, sys, time
for line in sys.stdin:
    r = json.loads(line)
    how = r["bag"]
    if how == "sleep":
        time.sleep(30)
    if how == "stale":
        sys.stdout.write(json.dumps({"req_id": "old#0", "decision": "accept"}) + "\n")
    out = {"req_id": r["req_id"], "decision": "accept", "void": "", "reason": "研究门过",
           "pose": [1.0, 2.0, 90.0], "topk": {"T1": [[1.0, 2.0, 90.0, 0.9]]},
           "rivals": [[0.5, 9.0, 9.0, 0.0]], "registration": {"inlier": 0.9},
           "echo": r}
    if how == "moving":
        out.update(decision="no_result", void="moving", pose=None)
    sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush()
'''


def _prov(tmp_path, **kw):
    w = tmp_path / "fake_worker.py"
    w.write_text(FAKE)
    return U3Provider([sys.executable, str(w)], **kw)


def _aq(bag="ok", **kw):
    q = _q()
    d = dict(bag_id=bag, capture_sensor_ns=1_700_000_000_000_000_000, map_digest="d" * 64,
             map_dir="/maps/m", attempt_id="A1", stage="reloc")
    d.update(kw)
    import dataclasses
    return dataclasses.replace(q, **d)


# ------------------------------------------------------------ 身份 / 对齐


def test_地图摘要_代理和计算进程同一个算法(tmp_path):
    w = _worker_mod()
    d = tmp_path / "m"
    d.mkdir()
    (d / "floor.pgm").write_bytes(b"P5 1 1 255\n\x00")
    (d / "frames.json").write_text("{}")
    assert shadow3d.map_digest(str(d)) == w.manifest_digest(str(d))
    assert tuple(w.MANIFEST_FILES) == tuple(shadow3d.MANIFEST_FILES)
    before = shadow3d.map_digest(str(d))
    (d / "frames.json").write_text('{"x": 1}')                  # 换了文件:摘要跟着变
    assert shadow3d.map_digest(str(d)) != before


def test_报文头对齐_找唯一的那条_找不到或不唯一作废():
    w = _worker_mod()
    w._HDR["b"] = [(1000_000_000, 5), (1040_000_000, 9), (1041_000_000, 11)]
    assert w.align_header("b", 1000_000_000) == (5, "")
    assert w.align_header("b", 1001_000_000) == (5, "")          # 2 ms 以内
    assert w.align_header("b", 1500_000_000)[0] is None
    assert w.align_header("b", 1040_500_000)[0] is None          # 两条都挨着:对不准


def test_站定证明_缺里程_断档_在动_都作废():
    w = _worker_mod()
    t0, t1 = 0, 1_000_000_000
    still = [(i * 50_000_000, 1.0, 2.0, 0.1) for i in range(21)]
    assert w.motion_check(still, t0, t1, 0.05, 2.0, 0.25)[0]
    assert w.motion_check(still[:1], t0, t1, 0.05, 2.0, 0.25)[1] == "motion_unknown"
    gap = still[:5] + still[15:]
    assert w.motion_check(gap, t0, t1, 0.05, 2.0, 0.25)[1] == "motion_unknown"
    mv = still[:10] + [(t, x + 0.2, y, a) for t, x, y, a in still[10:]]
    assert w.motion_check(mv, t0, t1, 0.05, 2.0, 0.25)[1] == "moving"
    late = [(t + 400_000_000, x, y, a) for t, x, y, a in still[:12]]   # 窗口开头没有
    assert w.motion_check(late, t0, t1, 0.05, 2.0, 0.25)[1] == "motion_unknown"


# ------------------------------------------------------------ 提供者(独立进程)


async def test_提供者_没有对齐身份的不送_直接没结果(tmp_path):
    p = _prov(tmp_path)
    for kw in ({"bag_id": None}, {"capture_sensor_ns": None}, {"map_digest": None}):
        r = await p.evaluate(_aq(**kw))
        assert r.decision == "no_result" and r.void == "unaligned"
    assert p.stats["sent"] == 0 and p._proc is None


async def test_提供者_一行请求一行结果_身份原样带过去(tmp_path):
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_aq())
        assert r.decision == "accept" and not r.proxy and r.void == ""
        assert r.pose is not None and abs(r.pose[2] - 1.5708) < 1e-3       # 度 → 弧度
        echo = r.raw["echo"]
        assert echo["t_kind"] == "odom_header" and echo["attempt_id"] == "A1"
        assert echo["map_digest"] == "d" * 64 and echo["t_ns"] == 1_700_000_000_000_000_000
        assert r.topk[0].source == "T1" and r.rivals[0].score == 0.5
        r2 = await p.evaluate(_aq("moving"))
        assert r2.void == "moving" and p.stats["started"] == 1               # 进程复用
    finally:
        await p.close()


async def test_提供者_迟到的旧结果丢掉(tmp_path):
    p = _prov(tmp_path)
    try:
        r = await p.evaluate(_aq("stale"))
        assert r.decision == "accept" and p.stats["stale_reply"] == 1
    finally:
        await p.close()


async def test_提供者_硬超时_杀进程组_下次重起(tmp_path):
    p = _prov(tmp_path, hard_timeout_s=0.5)
    try:
        r = await p.evaluate(_aq("sleep"))
        assert r.void == "timeout" and p.stats["killed"] == 1 and p._proc is None
        r2 = await p.evaluate(_aq())
        assert r2.decision == "accept" and p.stats["started"] == 2
    finally:
        await p.close()


async def test_提供者_取消_杀进程(tmp_path):
    p = _prov(tmp_path)
    t = asyncio.get_running_loop().create_task(p.evaluate(_aq("sleep")))
    await asyncio.sleep(0.5)
    proc = p._proc
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    await asyncio.sleep(0.1)
    assert proc.returncode is not None and p.stats["killed"] == 1


def test_装配_u3_走环境变量(tmp_path):
    s = shadow3d.from_env(tmp_path, {"NEXWAR_SHADOW3D": "1", "NEXWAR_SHADOW3D_PROVIDER": "u3",
                                     "NEXWAR_SHADOW3D_U3_PY": "/x/python"})
    assert isinstance(s.provider, U3Provider)
    assert s.provider.cmd[0] == "/x/python" and s.provider.cmd[1].endswith("tools/u3_worker.py")
    assert Path(s.provider.cmd[1]).exists()


# ------------------------------------------------------------ 队列:1 个在算 + 1 个待处理


class _慢:
    name = "slow"
    queue_max = 1
    hard_timeout_s = 5.0

    def __init__(self):
        self.seen = []

    async def evaluate(self, q):
        self.seen.append(q.qid)
        await asyncio.sleep(0.1)
        return ShadowResult(provider="slow", proxy=False, decision="reject")


async def test_队列_最多一个在算一个待处理_更旧的丢(tmp_path):
    p = _慢()
    s = Shadow3D(p, tmp_path)
    import dataclasses
    for i in range(4):
        s.offer(dataclasses.replace(_q(i), qid=f"q{i}"))
        await asyncio.sleep(0)
    await asyncio.sleep(0.5)
    assert p.seen == ["q0", "q3"], p.seen
    assert s.stats["dropped_full"] == 2


async def test_算的时候换了会话_结果作废不进对照(tmp_path):
    p = _慢()
    s = Shadow3D(p, tmp_path)
    import dataclasses
    s.probe = lambda: Shadow3D._key(_q(1))                # 第 4 轮 C8:地图 / 后端身份没变(探针)
    s.offer(_q(1))
    await asyncio.sleep(0)
    s._latest = (("m", "1"), 99)                          # 算的时候会话换了
    await asyncio.sleep(0.3)
    rows = _rows(tmp_path)
    assert rows[0]["discard"] == "superseded" and rows[0]["agree"] == "n/a"
    assert s.stats["superseded"] == 1
    s.offer(dataclasses.replace(_q(2), qid="q2"))
    await asyncio.sleep(0.3)
    assert _rows(tmp_path)[1]["discard"] == ""


# ------------------------------------------------------------ 运行时:整个定位尝试


class _记:
    name = "rec"

    def __init__(self):
        self.qs = []

    async def evaluate(self, q):
        self.qs.append(q)
        return ShadowResult(provider="rec", proxy=False, decision="no_result")


async def _尝试(tmp_path, monkeypatch, shadow, bag=None):
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", None)
    if bag:
        monkeypatch.setenv("NEXWAR_SHADOW3D_BAG", bag)
    t = await 台子().起(tmp_path)
    rec = _记()
    try:
        if shadow:
            t.rt.shadow3d = Shadow3D(rec, tmp_path / "sh")
        await t.连()
        x, y, yaw = t.loc.truth()
        await t.rt._on_cmd(_cmd("relocalize", {"x": x + 9.0, "y": y, "yaw": yaw}, "r0", t.c))
        await t.拍(20)
        await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r1", t.c))
        await t.拍(40)
        a = t.rt.parts.nav.anchor
        out = (a.session is not None, a.ok(True), round(t.dog.x, 2))
        return out, rec.qs
    finally:
        await t.收()


async def test_整个尝试_重定位_候选等待_最终核对都交影子_同一个尝试号(tmp_path, monkeypatch):
    _, qs = await _尝试(tmp_path / "on", monkeypatch, True, bag="/bags/x")
    stages = [q.stage for q in qs]
    assert {"reloc", "commit_wait", "verify"} <= set(stages), stages
    att = {q.stage: q.attempt_id for q in qs if q.outcome != "accepted" or q.stage != "reloc"}
    last = [q for q in qs if q.stage == "reloc" and q.outcome == "accepted"][-1]
    later = [q for q in qs if q.candidate_gen == last.candidate_gen and q.stage != "reloc"]
    assert later and {q.attempt_id for q in later} == {last.attempt_id}, att
    for q in qs:
        assert q.bag_id == "/bags/x" and q.capture_sensor_ns is not None
        assert q.align_err_s is not None and q.align_err_s <= shadow3d.ALIGN_MAX_S
        assert q.map_digest is None or len(q.map_digest) == 64


async def test_没有录包号_一律不可对齐(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXWAR_SHADOW3D_BAG", raising=False)
    _, qs = await _尝试(tmp_path, monkeypatch, True)
    assert qs and all(q.bag_id is None and q.capture_sensor_ns is None for q in qs)


async def test_生产判定一样_影子关与开(tmp_path, monkeypatch):
    off, _ = await _尝试(tmp_path / "off", monkeypatch, False)
    on, qs = await _尝试(tmp_path / "on", monkeypatch, True, bag="/bags/x")
    assert off == on and qs


def test_影子源码仍不碰生产状态():
    from test_d54_shadow3d import test_隔离_影子源码不碰生产状态
    test_隔离_影子源码不碰生产状态()



def test_提供者_线程数一定限住(tmp_path):
    p = _prov(tmp_path, env={"OPENBLAS_NUM_THREADS": "24"})
    assert p.env["OPENBLAS_NUM_THREADS"] == "2" and p.env["OMP_NUM_THREADS"] == "4"
