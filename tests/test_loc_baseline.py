"""定位回放基线(tools/loc_baseline.py,runner v2,nav-foundation CI-1):合成用例在本次代码上跑,行为层
结果必须与登记的一致 —— 已知缺陷必须仍是 XFAIL(变 XPASS 要人工核查后改登记,不能悄悄过),其余必须
PASS;契约层现有系统没有对应机制的必须是 NOT_RUN。另测:六类判法、门禁、重复运行隔离、真实录包数据缺失
与哈希不符、真值坐标系、被测代码来源核对。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "loc_baseline.py"
_spec = importlib.util.spec_from_file_location("loc_baseline", TOOL)
B = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
sys.modules["loc_baseline"] = B                   # dataclass 要在 sys.modules 里找到模块
_spec.loader.exec_module(B)


@pytest.mark.parametrize("case", B.SYNTHETIC, ids=[c.id for c in B.SYNTHETIC])
def test_合成用例的结果与登记一致(case, tmp_path):
    res = B.run_cases([case], root=None, store=tmp_path, work=tmp_path, repeat=2)
    o = res["outcomes"][0]
    want = "XFAIL" if case.known_gap else "PASS"
    assert o["result"] == want, (
        f"{case.id} {case.title}:登记为 {want},这次是 {o['result']} —— XPASS 要人工核查后改登记;"
        f"观测 {json.dumps(o['observed'], ensure_ascii=False)}")
    assert o["contract_result"] == ("NOT_RUN" if case.contract else want)


def test_六类结果的判法():
    assert B.classify(True, None) == "PASS"
    assert B.classify(False, None) == "FAIL"
    assert B.classify(False, "审计 F2") == "XFAIL"
    assert B.classify(True, "审计 F2") == "XPASS"
    assert B.classify(None, None) == "NOT_RUN"
    assert B.classify(True, None, invalid="重复运行不一致") == "INVALID"


def _counts(**kw):
    return {k: kw.get(k, 0) for k in B.RESULTS}


def test_门禁():
    assert B.gate(_counts(), "diagnostic")                       # 空用例集不是通过
    assert B.gate(_counts(), "none")
    assert not B.gate(_counts(PASS=3, XFAIL=2, NOT_RUN=1), "diagnostic")
    for bad in ("FAIL", "XPASS", "INVALID"):
        assert B.gate(_counts(PASS=1, **{bad: 1}), "diagnostic")
    assert not B.gate(_counts(PASS=3), "release")
    for bad in ("XFAIL", "NOT_RUN", "FAIL", "XPASS", "INVALID"):
        assert B.gate(_counts(PASS=1, **{bad: 1}), "release")


def test_重复运行各用独立目录_第二次无效不被第一次掩盖(tmp_path):
    seen = []

    def flaky(c, store, work):
        seen.append(work)
        if len(seen) == 2:
            return B.Outcome(c.id, "INVALID", None, {}, "第二次坏了")
        return B.Outcome(c.id, "", True, {}, digest="d")
    c = B.Case("X1", "synthetic", "t", (), "")
    res = B.run_cases([c], root=None, store=tmp_path, work=tmp_path, repeat=2,
                      runners={"synthetic": flaky})
    assert len(set(seen)) == 2 and all(p.is_dir() for p in seen)
    assert res["outcomes"][0]["result"] == "INVALID"


def test_重复运行时间线不一致是_INVALID(tmp_path):
    n = iter(range(10))

    def drift(c, store, work):
        return B.Outcome(c.id, "", True, {}, digest=str(next(n)))
    c = B.Case("X2", "synthetic", "t", (), "")
    res = B.run_cases([c], root=None, store=tmp_path, work=tmp_path, repeat=2,
                      runners={"synthetic": drift})
    assert res["outcomes"][0]["result"] == "INVALID"


def test_没有位姿却被信_直接算错位():
    rows = [(0.0, True, "", None), (1.0, True, "", (0.0, 0.0, 0.0)), (2.0, True, "", None)]
    m = B.trust_metrics(rows, lambda t: (0.0, 0.0, 0.0), -1.0)
    assert m["trusted_without_valid_pose"] == 2 and m["wrong_trust_duration_s"] == 1.0


def test_极短的错位被信不会被取整成零():
    rows = [(0.0, True, "", (0.0, 0.0, 0.0)), (0.0004, True, "", (0.0, 0.0, 0.0)),
            (0.0008, False, "x", None)]
    m = B.trust_metrics(rows, lambda t: (1.0, 0.0, 0.0), -1.0)
    assert 0 < m["wrong_trust_duration_s"] < 0.001
    assert m["wrong_trust_events"] == 1


def test_朝向错也算错位():
    rows = [(0.0, True, "", (0.0, 0.0, 0.5)), (1.0, False, "x", None)]
    m = B.trust_metrics(rows, lambda t: (0.0, 0.0, 0.0), -1.0)
    assert m["wrong_trust_duration_s"] == 1.0


def test_没有真值时错位相关的量是_None_不是零():
    m = B.trust_metrics([(0.0, True, "", (0.0, 0.0, 0.0))], None, -1.0)
    assert m["truth"] == "unknown" and m["wrong_trust_duration_s"] is None


def test_清单里必做用例没数据是_NOT_RUN(tmp_path):
    cases = B.load_real(B.REPO / "tools" / "loc_baseline_cases.json")
    assert cases and all(c.required for c in cases)
    res = B.run_cases(cases, root=None, store=tmp_path / "store", work=tmp_path)
    assert {o["result"] for o in res["outcomes"]} == {"NOT_RUN"}


def _store(tmp_path):
    store = tmp_path / "store"
    (store / "b").mkdir(parents=True)
    (store / "b" / "x.mcap").write_bytes(b"1")
    (store / "p").mkdir()
    (store / "p" / "map.pcd").write_bytes(b"2")
    return store


def test_真实录包_哈希不符是_INVALID(tmp_path):
    store = _store(tmp_path)
    c = B.Case("R1", "chain", "t", (), "", params={
        "bag": "b", "bag_sha256": "0" * 64, "prior": "p", "prior_sha256": B._sha256(store / "p"),
        "init": [0, 0, 0]})
    o = B.run_cases([c], root=None, store=store, work=tmp_path / "w")["outcomes"][0]
    assert o["result"] == "INVALID" and "哈希不符" in o["note"]


def test_真实录包_不给现场_SuperLIO_版本就不跑(tmp_path):
    store = _store(tmp_path)
    c = B.Case("R2", "chain", "t", (), "", params={
        "bag": "b", "bag_sha256": B._sha256(store / "b"), "prior": "p",
        "prior_sha256": B._sha256(store / "p"), "init": [0, 0, 0]})
    o = B.run_cases([c], root=None, store=store, work=tmp_path / "w")["outcomes"][0]
    assert o["result"] == "NOT_RUN" and "superlio_root" in o["note"]


def test_真实录包_真值不在地图系就拒绝(tmp_path):
    store = _store(tmp_path)
    (store / "ref.tum").write_text("0 0 0 0 0 0 0 1\n")
    (store / "slio").mkdir()
    cfg = store / "slio.yaml"
    cfg.write_text("x: 1\n")
    c = B.Case("R3", "chain", "t", (), "", params={
        "bag": "b", "bag_sha256": B._sha256(store / "b"), "prior": "p",
        "prior_sha256": B._sha256(store / "p"), "init": [0, 0, 0],
        "reference_tum": "ref.tum", "reference_tum_sha256": B._sha256(store / "ref.tum"),
        "reference_frame": "other", "superlio_root": str(store / "slio"),
        "superlio_config": str(cfg)})
    o = B.run_cases([c], root=None, store=store, work=tmp_path / "w")["outcomes"][0]
    assert o["result"] == "INVALID" and "地图系" in o["note"]


def test_被测模块不在被测代码目录里就拒绝(tmp_path):
    import nexwar_localizer.core  # noqa: F401  确保至少加载了一个
    with pytest.raises(RuntimeError, match="不是被测代码"):
        B.check_imports(tmp_path)
