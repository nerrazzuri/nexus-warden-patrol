"""定位回放基线(tools/loc_baseline.py,nav-foundation CI-1):合成用例在本次代码上跑,结果分类必须
与登记的一致 —— 已知缺陷必须仍是 XFAIL(变 XPASS 要人工核查后改登记,不能悄悄过),其余必须 PASS。"""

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


def test_六类结果的判法():
    assert B.classify(True, None) == "PASS"
    assert B.classify(False, None) == "FAIL"
    assert B.classify(False, "审计 F2") == "XFAIL"
    assert B.classify(True, "审计 F2") == "XPASS"
    assert B.classify(None, None) == "NOT_RUN"
    assert B.classify(True, None, invalid="重复运行不一致") == "INVALID"


def _real(tmp_path, **params):
    m = tmp_path / "cases.json"
    m.write_text(json.dumps({"cases": [{"id": "R1", "kind": "chain", "title": "t", "params": {
        "bag": "b", "prior": "p", "init": [0, 0, 0], **params}}]}))
    return B.load_real(m)


def test_真实录包_没有数据是_NOT_RUN_不是通过(tmp_path):
    res = B.run_cases(_real(tmp_path), root=None, store=tmp_path / "store", work=tmp_path)
    assert res["outcomes"][0]["result"] == "NOT_RUN"


def test_真实录包_哈希不符是_INVALID(tmp_path):
    store = tmp_path / "store"
    (store / "b").mkdir(parents=True)
    (store / "b" / "x.mcap").write_bytes(b"1")
    (store / "p").mkdir()
    (store / "p" / "map.pcd").write_bytes(b"2")
    cases = _real(tmp_path, bag_sha256="0" * 64, prior_sha256=B._sha256(store / "p"))
    res = B.run_cases(cases, root=None, store=store, work=tmp_path)
    assert res["outcomes"][0]["result"] == "INVALID"
    assert "哈希不符" in res["outcomes"][0]["note"]


def test_被测模块不在被测代码目录里就拒绝(tmp_path):
    with pytest.raises(RuntimeError, match="不是被测代码"):
        B.check_imports(tmp_path)


def test_实验A未实现时是_NOT_RUN(tmp_path):
    c = B.Case("A1", "score", "固定位姿打分", (), "")
    res = B.run_cases([c], root=None, store=tmp_path, work=tmp_path)
    assert res["outcomes"][0]["result"] == "NOT_RUN"
