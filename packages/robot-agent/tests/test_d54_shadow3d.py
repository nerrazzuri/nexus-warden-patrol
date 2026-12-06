"""D54 三维影子接口(隔离原型):影子只旁听、只记录,**生产判定不受影子结果影响**。

| 要求 | 测试 |
|---|---|
| 默认关 | ``开关_*`` |
| 影子拿不到生产对象、源码里不碰生产状态 | ``隔离_*`` |
| 生产判定跟影子无关(关 / 开 × 接受、拒绝、崩溃、超时、乱回) | ``端到端_生产判定一样_*`` |
| 有界队列、丢最旧 / 换图、超时、取消、记录有界 | ``队列_*``、``超时_*``、``关闭_*``、``记录_*`` |
| 研究结果文件(代理)对上 / 对不上 | ``文件提供者_*`` |
"""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import json
from pathlib import Path

import pytest
from test_relocalize import _goto
from test_runtime_localizer import (
    _候选不等时间,  # noqa: F401 - autouse 夹具跟着用
    台子,
)
from test_runtime_maps import _cmd

from nexwar_agent import shadow3d
from nexwar_agent.shadow3d import (
    FileProvider,
    Shadow3D,
    ShadowCandidate,
    ShadowQuery,
    ShadowResult,
    StubProvider,
)


def _q(i=1, map_ref=("m", "1"), committed=True, wall=1000):
    return ShadowQuery(qid=f"q{i}", wall_ms=wall, mono_s=float(i), map_ref=map_ref, map_dir="",
                       loc_session=3, src_epoch="e-1", src_seq=7, candidate=(1.0, 2.0, 0.1),
                       candidate_gen=i, prod_verify_ok=committed, prod_verify_why="x",
                       prod_ambiguous=False, prod_detail_json="{}", prod_committed=committed,
                       prod_verify_s=0.1, icp_quality=0.8)


def _rows(d: Path):
    out = []
    for p in sorted(d.glob("shadow3d.*.jsonl")):
        out += [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln]
    return out


# ------------------------------------------------------------ 开关


def test_开关_默认关(tmp_path):
    assert shadow3d.from_env(tmp_path, {}) is None
    assert shadow3d.from_env(tmp_path, {"NEXWAR_SHADOW3D": "0"}) is None
    s = shadow3d.from_env(tmp_path, {"NEXWAR_SHADOW3D": "1"})
    assert isinstance(s, Shadow3D) and isinstance(s.provider, StubProvider)


# ------------------------------------------------------------ 隔离


def test_隔离_快照全是值_没有对象引用():
    q = _q()

    def prim(v):
        if isinstance(v, (str, int, float, bool, type(None))):
            return True
        if isinstance(v, tuple):
            return all(prim(x) for x in v)
        return False
    assert all(prim(getattr(q, f.name)) for f in dataclasses.fields(q))
    with pytest.raises(dataclasses.FrozenInstanceError):
        q.prod_committed = False  # type: ignore[misc]


def test_隔离_影子源码不碰生产状态():
    """影子模块里不出现任何会改生产状态的名字(定位源、仲裁、许可、任务、HAL、提交 / 作废)。"""
    src = Path(shadow3d.__file__).read_text(encoding="utf-8")
    names = {n.attr for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Attribute)}
    names |= {n.id for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Name)}
    bad = {"anchor", "arbiter", "permits", "processor", "hal", "confirm_verified",
           "verify_failed", "confirm_found", "renew_absolute", "_void", "relocalize",
           "fault_latch", "engine", "parts"}
    assert not (names & bad), names & bad
    imports = [n for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.Import, ast.ImportFrom))]
    mods = {getattr(n, "module", None) or n.names[0].name for n in imports}
    assert not any(m and m.startswith("nexwar_agent") for m in mods), "不 import 代理别的模块"


# ------------------------------------------------------------ 队列、超时、关闭、记录


class _慢:
    name = "slow"

    def __init__(self, s):
        self.s, self.seen = s, []

    async def evaluate(self, q):
        self.seen.append(q.qid)
        await asyncio.sleep(self.s)
        return ShadowResult(provider="slow", proxy=True, decision="reject")


async def test_队列_过载丢最旧的_计数(tmp_path):
    p = _慢(0.05)
    s = Shadow3D(p, tmp_path)
    for i in range(10):
        s.offer(_q(i))
    await asyncio.sleep(1.0)
    assert s.stats["dropped_full"] >= 10 - shadow3d.QUEUE_MAX - 1
    assert "q9" in p.seen, "最新的留着"
    await s.close()


async def test_队列_换图_旧图待算的丢掉(tmp_path):
    p = _慢(0.2)
    s = Shadow3D(p, tmp_path)
    s.offer(_q(1))
    s.offer(_q(2))
    s.offer(_q(3, map_ref=("m", "2")))
    await asyncio.sleep(0.8)
    assert s.stats["dropped_map"] >= 1 and "q2" not in p.seen and "q3" in p.seen
    await s.close()


async def test_超时_记下_不卡(tmp_path, monkeypatch):
    monkeypatch.setattr(shadow3d, "EVAL_TIMEOUT_S", 0.05)
    s = Shadow3D(_慢(5.0), tmp_path)
    s.offer(_q(1))
    await asyncio.sleep(0.4)
    rows = _rows(tmp_path)
    assert s.stats["timeout"] == 1 and rows and rows[0]["shadow"] is None \
        and "超时" in rows[0]["shadow_error"]
    await s.close()


async def test_关闭_正在算的取消_之后不收(tmp_path):
    p = _慢(5.0)
    s = Shadow3D(p, tmp_path)
    s.offer(_q(1))
    await asyncio.sleep(0.05)
    await asyncio.wait_for(s.close(), 1.0)
    s.offer(_q(2))
    assert s.stats["offered"] == 1


def test_记录_有界_满了换文件_最多留几个(tmp_path, monkeypatch):
    monkeypatch.setattr(shadow3d, "LOG_MAX_BYTES", 200)
    lg = shadow3d._Log(tmp_path)
    for i in range(50):
        lg.write({"i": i, "pad": "x" * 80})
    files = sorted(tmp_path.glob("shadow3d.*.jsonl"))
    assert len(files) <= shadow3d.LOG_KEEP


async def test_记录_一行里有地图清单_生产结论_影子结论_耗时_分歧(tmp_path):
    md = tmp_path / "map"
    md.mkdir()
    (md / "floor.pgm").write_bytes(b"P5 1 1 255 x")
    s = Shadow3D(StubProvider(), tmp_path / "log")
    q = dataclasses.replace(_q(), map_dir=str(md))
    s.offer(q)
    await asyncio.sleep(0.3)
    r = _rows(tmp_path / "log")[0]
    assert r["query"]["prod_committed"] is True and r["query"]["src_seq"] == 7
    assert r["manifest"]["files"]["floor.pgm"]["sha256"] and \
        r["manifest"]["files"]["superlio_map.pcd"] == "missing"
    assert r["shadow"]["proxy"] is True and r["agree"] == "n/a" and "wall_s" in r["cost"]
    await s.close()


# ------------------------------------------------------------ 研究结果文件(代理)


async def test_文件提供者_对上最近的那一行_对不上没结果(tmp_path):
    f = tmp_path / "u3.jsonl"
    f.write_text("\n".join(json.dumps(d) for d in [
        {"map_ref": ["m", "1"], "wall_ms": 1000, "decision": "accept", "pose": [1.0, 2.0, 0.1],
         "topk": [{"x": 1, "y": 2, "yaw": 0.1, "score": 0.9, "source": "T5"}],
         "registration": {"inlier": 0.82, "amb": 0.7}},
        {"map_ref": ["m", "1"], "wall_ms": 9000, "decision": "reject"},
        "not json"]), encoding="utf-8")
    p = FileProvider(f)
    r = await p.evaluate(_q(wall=1300))
    assert r.decision == "accept" and r.proxy and r.topk[0] == ShadowCandidate(1, 2, 0.1, 0.9, "T5")
    assert shadow3d._agree(_q(), r) == "both_accept"
    assert shadow3d._agree(_q(committed=False), r) == "shadow_only_accept"
    r2 = await p.evaluate(_q(wall=5000))
    assert r2.decision == "no_result"
    r3 = await p.evaluate(_q(wall=1000, map_ref=("m", "2")))
    assert r3.decision == "no_result", "别的图不对"


# ------------------------------------------------------------ 端到端:生产判定跟影子无关


class _固定:
    def __init__(self, how):
        self.name, self.how = how, how

    async def evaluate(self, q):
        if self.how == "raise":
            raise RuntimeError("影子炸了")
        if self.how == "slow":
            await asyncio.sleep(10)
        if self.how == "garbage":
            return "不是结果"
        return ShadowResult(provider=self.how, proxy=True,
                            decision="accept" if self.how == "accept_far" else "reject",
                            pose=(50.0, 50.0, 3.0) if self.how == "accept_far" else None)


async def _跑一遍(tmp_path, how, monkeypatch):
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", None)   # 走运行时核对那一路
    monkeypatch.setattr(shadow3d, "EVAL_TIMEOUT_S", 0.2)
    t = await 台子().起(tmp_path)
    try:
        if how is not None:
            t.rt.shadow3d = Shadow3D(_固定(how), tmp_path / "sh")
        await t.连()
        x, y, yaw = t.loc.truth()
        await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r1", t.c))
        await t.拍(40)
        a = t.rt.parts.nav.anchor
        before = (a.session is not None, a.ok(True))
        await t.rt._on_cmd(_goto(2.0, 0.0, "g1", t.c))
        await t.拍(40)
        out = (before, round(t.dog.x, 1), round(t.dog.y, 1), t.rt.arbiter.permit is not None)
        st = dict(t.rt.shadow3d.stats) if t.rt.shadow3d is not None else None
        return out, st
    finally:
        await t.收()


@pytest.mark.parametrize("how", ["accept_far", "reject", "raise", "slow", "garbage"])
async def test_端到端_生产判定一样_影子关与开(tmp_path, monkeypatch, how):
    base, _ = await _跑一遍(tmp_path / "off", None, monkeypatch)
    got, st = await _跑一遍(tmp_path / "on", how, monkeypatch)
    assert got == base, (how, got, base)
    assert st["offered"] >= 1, "影子确实收到了生产核对的快照"
