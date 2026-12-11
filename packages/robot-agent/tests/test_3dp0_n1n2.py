"""三维定位最后小修 N1 / N2(RES 9d28e82b)。

N1:每一条交给影子的查询都要有逐条终止记录;会话提交时输入已冻结的查询照原截止算完、归档成历史诊断,
其余作废并写记录;不拿新会话的数据补算;历史诊断不进当前定位 / 许可。
N2:导出八类分开;只把适用行交给冻结 v3b;no_result 不记成 reject;写回监控三态。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

from test_3dp0r4_cx import Stub, mkq, rows_of

from nexwar_agent import shadow3d as SH

ROOT = Path(__file__).resolve().parents[3]


def _exporter():
    spec = importlib.util.spec_from_file_location("s2v", ROOT / "tools" / "shadow3d_to_v3b.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _terminal_per_root(d):
    """每个顶层查询号(去掉 /global、/consistency 子查询)有几行。"""
    n: dict[str, int] = {}
    for r in rows_of(d):
        qid = r["query"]["qid"]
        if "/" not in qid:
            n[qid] = n.get(qid, 0) + 1
    return n


# ------------------------------------------------------------------ N1


async def test_N1_提交时排队的冻结查询_算完归档为历史诊断_不丢(tmp_path):
    """RES N1 场景:核验阶段的消歧查询还在队列里,下一拍会话就提交了。"""
    p = Stub(dt=0.3)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    sh.offer(mkq(1, stage="commit_wait"))
    sh.offer(mkq(2, stage="verify", purpose="disambiguation", consistency_deg=(1.0, 2.0, 0.0)))
    await asyncio.sleep(0.05)
    sh.on_identity_change("session_commit", kill=False)
    await asyncio.sleep(1.5)
    await sh.close()
    rs = {r["query"]["qid"]: r for r in rows_of(tmp_path)}
    assert set(rs) == {"q1", "q2", "q2/consistency"}
    for k in ("q1", "q2", "q2/consistency"):
        assert rs[k]["discard"] == "historical_commit", k
        assert rs[k]["evidence_class"] == "historical_diagnostic"
        assert rs[k]["current_use"] == "none"
    assert sh.stats["historical_kept"] == 1 and sh.stats["dropped_gen"] == 0
    # 用的是快照里的采集时刻,没有换成提交之后的
    assert [s["qid"] for s in p.seen] == ["q1", "q2", "q2/consistency"]


async def test_N1_历史诊断不升级全局(tmp_path):
    p = Stub(dt=0.2, escalate="global")
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    sh.offer(mkq(1, stage="commit_wait"))
    sh.offer(mkq(2, stage="recover", level="local", purpose="recovery_local",
                 window=(1.0, 2.0, 0.0, 3.0, 30.0)))
    await asyncio.sleep(0.05)
    sh.on_identity_change("session_commit", kill=False)
    await asyncio.sleep(1.0)
    await sh.close()
    qids = [s["qid"] for s in p.seen]
    assert "q2" in qids and "q2/global" not in qids and sh.stats["escalated"] == 0


async def test_N1_没冻结输入的旧查询_作废但逐条记录(tmp_path):
    p = Stub(dt=0.3)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    sh.offer(mkq(1))
    sh.offer(mkq(2, capture_sensor_ns=None))             # 没对齐采集时刻
    sh.offer(mkq(3, map_identity=None))                  # 没有 D81 身份
    await asyncio.sleep(0.05)
    sh.on_identity_change("session_commit", kill=False)
    await asyncio.sleep(0.8)
    await sh.close()
    rs = {r["query"]["qid"]: r for r in rows_of(tmp_path)}
    for k in ("q2", "q3"):
        assert rs[k]["discard"] == "dropped_gen:session_commit"
        assert rs[k]["evidence_class"] == "void" and rs[k]["shadow"] is None
    assert [s["qid"] for s in p.seen] == ["q1"]


async def test_N1_撤销会话_换图_队列逐条写作废(tmp_path):
    p = Stub(dt=0.3)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    for i in (1, 2, 3):
        sh.offer(mkq(i))
    await asyncio.sleep(0.05)
    sh.on_identity_change("session_revoked")             # kill=True:不留历史诊断
    await asyncio.sleep(0.5)
    await sh.close()
    rs = {r["query"]["qid"]: r for r in rows_of(tmp_path)}
    assert rs["q1"]["discard"].startswith("revoked_gen")
    assert rs["q2"]["discard"] == rs["q3"]["discard"] == "dropped_gen:session_revoked"


async def test_N1_队列满_换图_关闭_都有终止记录(tmp_path):
    p = Stub(dt=0.5)                                       # queue_max = 4
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    for i in range(1, 7):
        sh.offer(mkq(i))
    await asyncio.sleep(0.05)
    sh.offer(mkq(9, mref=("other", "1"), gen=0))         # 换图:旧图排队的作废
    await asyncio.sleep(0.05)
    sh.offer(mkq(10, mref=("other", "1")))
    sh.offer(mkq(11, mref=("other", "1")))
    await sh.close()                                       # 还在排队的:closed
    n = _terminal_per_root(tmp_path)
    assert n == {f"q{i}": 1 for i in (1, 2, 3, 4, 5, 6, 9, 10, 11)}
    disc = {r["query"]["qid"]: r["discard"] for r in rows_of(tmp_path)}
    assert "dropped_full" in disc.values() and "dropped_map" in disc.values()
    assert disc["q11"] == "closed"


async def test_N1_台账完整_每条交来的都恰好一行终止记录(tmp_path):
    """混合时序:提交、撤销、满队列、关闭;交来的查询数 = 顶层记录数,不多不少。"""
    p = Stub(dt=0.05)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    offered = []
    for i in range(1, 25):
        q = mkq(i, gen=sh.identity_gen, capture_sensor_ns=None if i % 5 == 0 else 1)
        sh.offer(q)
        offered.append(q.qid)
        if i % 7 == 0:
            sh.on_identity_change("session_commit", kill=False)
        if i % 11 == 0:
            sh.on_identity_change("session_revoked")
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.3)
    await sh.close()
    n = _terminal_per_root(tmp_path)
    assert sorted(n) == sorted(offered) and set(n.values()) == {1}


async def test_N1_历史诊断截止照旧_过了不再算(tmp_path):
    import time
    p = Stub(dt=0.4)
    sh = SH.Shadow3D(p, tmp_path)
    sh.probe = lambda: sh._latest[:3]
    dl = time.monotonic_ns() + int(0.2e9)
    sh.offer(mkq(1))
    sh.offer(mkq(2, attempt="a2", attempt_deadline_ns=dl))
    await asyncio.sleep(0.05)
    sh.on_identity_change("session_commit", kill=False)
    await asyncio.sleep(1.0)
    await sh.close()
    rs = {r["query"]["qid"]: r for r in rows_of(tmp_path)}
    assert rs["q2"]["discard"] == "attempt_expired" and "q2" not in [s["qid"] for s in p.seen]


# ------------------------------------------------------------------ N2


def _row(qid, *, decision=None, pose=None, discard="", cls=None, purpose="disambiguation",
         level="global", err=""):
    ev = {"forms": {"L": {"query": {"n_pts": 9000}, "map_coverage": {"sectors8": 8},
                          "input_integrity": {"n_frames": 10, "expected_frames": 10}}}}
    sh = None if decision is None else {"decision": decision, "pose": pose, "evidence": ev}
    return {"query": {"qid": qid, "purpose": purpose, "level": level, "gen": 1},
            "shadow": sh, "shadow_error": err, "cost": {"t_in": 1.0, "t_done": 2.0},
            "discard": discard,
            "evidence_class": cls or ("current_run" if not discard else "void")}


def test_N2_八类分开_no_result不是reject_一致性不进拒绝():
    m = _exporter()
    cases = {
        "accept": _row("a", decision="accept", pose=[1, 2, 3]),
        "reject": _row("r", decision="reject"),
        "ambiguous": _row("m", decision="ambiguous"),
        "no_result": _row("n", decision="no_result"),
        "timeout": _row("t", discard="attempt_expired"),
        "void": _row("v", discard="dropped_gen:session_revoked"),
        "consistency": _row("c", decision="no_result", purpose="consistency",
                            level="consistency"),
        "historical_diagnostic": _row("h", decision="accept", pose=[1, 2, 3],
                                      discard="historical_commit",
                                      cls="historical_diagnostic"),
    }
    assert {k: m.outcome8(v) for k, v in cases.items()} == {k: k for k in cases}
    assert m.outcome8(_row("e", err="boom")) == "no_result"
    assert m.outcome8(_row("p", decision="accept", pose=None)) == "no_result"
    assert m.outcome8(_row("k", decision="reject", purpose="tracking_check",
                           level="tracking")) == "consistency"
    # v3b:只有当前运行的消歧 / 恢复行;no_result → error(OK_NO_RESULT),不是 reject
    app = {k for k, v in cases.items() if m.v3b_applicable(v)}
    assert app == {"accept", "reject", "ambiguous", "no_result", "timeout"}
    assert m.outcome(cases["no_result"]) == "error"
    assert m.outcome(cases["accept"]) == "accept_shadow"


def test_N2_写回监控三态():
    m = _exporter()
    mon = {"kind": "monitor", "t": 0.5, "monitored": ["arbiter.accept"]}
    assert m.writes_status(None, 1.0, 2.0) == "log_missing"
    assert m.writes_status([{"kind": "sample", "t": 0.0}], 1.0, 2.0) == "coverage_gap"
    assert m.writes_status([dict(mon, monitored=[]), {"kind": "sample", "t": 5.0}],
                           1.0, 2.0) == "coverage_gap"       # 没包住任何入口
    assert m.writes_status([mon, {"kind": "sample", "t": 1.5}], 1.0, 2.0) == "coverage_gap"
    assert m.writes_status([mon, {"kind": "truncated", "t": 1.2},
                            {"kind": "sample", "t": 5.0}], 1.0, 2.0) == "coverage_gap"
    assert m.writes_status([mon, {"kind": "sample", "t": 5.0}], 1.0, 2.0) == "measured"
    assert m.writes_status([mon, {"kind": "sample", "t": 5.0}], 0.1, 2.0) == "coverage_gap"


def test_N2_导出分文件_台账保留全部分母_v3b只放适用行(tmp_path):
    m = _exporter()
    d = tmp_path / "sh"
    d.mkdir()
    rows = [_row("a", decision="accept", pose=[1, 2, 3]), _row("n", decision="no_result"),
            _row("c", decision="no_result", purpose="consistency", level="consistency"),
            _row("h", decision="accept", pose=[1, 2, 3], discard="historical_commit",
                 cls="historical_diagnostic"),
            _row("v", discard="dropped_full")]
    for r in rows:
        r["query"].update(src_epoch="e", src_seq=1, loc_session=1, mono_s=1.0,
                          map_identity=["m", "1", "alg", "D1"])
    (d / "shadow3d.0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "o"
    assert m.main(["--shadow", str(d), "--out", str(out)]) == 0
    rd = lambda f: [json.loads(x) for x in (out / f).read_text().splitlines()]  # noqa: E731
    assert [r["req_id"] for r in rd("ledger.jsonl")] == ["a", "n", "c", "h", "v"]
    v3b = rd("shadow.jsonl")
    assert [(r["req_id"], r["outcome"]) for r in v3b] == [("a", "accept_shadow"), ("n", "error")]
    assert all(r["writes"] == ["UNKNOWN:log_missing"] for r in v3b)
    assert [r["req_id"] for r in rd("consistency.jsonl")] == ["c"]
    assert [r["req_id"] for r in rd("historical.jsonl")] == ["h"]
    assert [r["req_id"] for r in rd("void.jsonl")] == ["v"]


def test_N2_v3b行符合冻结协议_写回不明时不干扰判不成立(tmp_path):
    """冻结 v3b 的 ``writes`` 是话题名列表;监控不到时放 UNKNOWN 占位 → 裁判把它当不允许的写。
    这里按 v3b 源码里的那一行(``ALLOWED_WRITES`` 集合判断)复算,不引研究仓库。"""
    m = _exporter()
    r = m.shadow_row(_row("a", decision="accept", pose=[1, 2, 3]))
    allowed = {"/shadow_gloc/log"}
    bad = sorted({w for w in r["writes"] if w not in allowed})
    assert bad == ["UNKNOWN:log_missing"]
    assert r["outcome"] in ("accept_shadow", "reject", "timeout", "error")


def test_N2_没有整数seq的适用行_不进v3b_单列不编号(tmp_path):
    m = _exporter()
    d = tmp_path / "sh"
    d.mkdir()
    rows = [_row("a", decision="reject"), _row("b", decision="reject")]
    rows[0]["query"].update(src_epoch="e", src_seq=3)
    rows[1]["query"].update(src_epoch="e", src_seq=None)
    (d / "shadow3d.0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = tmp_path / "o"
    assert m.main(["--shadow", str(d), "--out", str(out)]) == 0
    v3b = (out / "shadow.jsonl").read_text().splitlines()
    unj = [json.loads(x) for x in (out / "v3b_unjudgeable.jsonl").read_text().splitlines()]
    assert len(v3b) == 1 and json.loads(v3b[0])["seq"] == 3
    assert [(r["req_id"], r["v3b_excluded"], r["seq"]) for r in unj] == [("b", "seq_missing", None)]
    assert len((out / "ledger.jsonl").read_text().splitlines()) == 2


def test_N2_适用行缺完整性字段_v3b判不了_单列(tmp_path):
    m = _exporter()
    d = tmp_path / "sh"
    d.mkdir()
    r = _row("t", discard="attempt_expired")               # 超时:没有点数 / 帧数
    r["query"].update(src_epoch="e", src_seq=1)
    (d / "shadow3d.0.jsonl").write_text(json.dumps(r) + "\n")
    out = tmp_path / "o"
    assert m.main(["--shadow", str(d), "--out", str(out)]) == 0
    assert (out / "shadow.jsonl").read_text() == ""
    u = json.loads((out / "v3b_unjudgeable.jsonl").read_text())
    assert u["v3b_excluded"] == "completeness_fields_missing" and u["outcome8"] == "timeout"
