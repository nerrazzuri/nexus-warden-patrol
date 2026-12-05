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
    assert o["contract_result"] == "NOT_RUN"          # 还没有独立的契约测试(评审 R04)


def test_六类结果的判法():
    assert B.classify(True, None) == "PASS"
    assert B.classify(False, None) == "FAIL"
    assert B.classify(False, "审计 F2") == "XFAIL"
    assert B.classify(True, "审计 F2") == "XPASS"
    assert B.classify(None, None) == "NOT_RUN"
    assert B.classify(True, None, invalid="重复运行不一致") == "INVALID"


def _o(i, result="PASS", contract="PASS", required=True):
    return {"id": i, "result": result, "contract_result": contract,
            "case": {"required": required}}


def test_门禁():
    assert B.gate([], "diagnostic") and B.gate([], "release") and B.gate([], "none")
    assert not B.gate([_o("a"), _o("b", "XFAIL"), _o("c", "NOT_RUN")], "diagnostic")
    for bad in ("FAIL", "XPASS", "INVALID"):
        assert B.gate([_o("a"), _o("b", bad)], "diagnostic")
    assert not B.gate([_o("a"), _o("b")], "release")
    for bad in ("XFAIL", "NOT_RUN", "FAIL", "XPASS", "INVALID"):
        assert B.gate([_o("a"), _o("b", bad)], "release")
    assert B.gate([_o("a", required=False)], "release")          # 没登记必做 → 不过


def test_release_门禁_行为全过但必做契约没跑_必须失败():
    """评审 R04 反例。"""
    outs = [_o("a", "PASS", "NOT_RUN"), _o("b", "PASS", "PASS")]
    assert not B.gate(outs, "diagnostic")
    assert "a" in B.gate(outs, "release")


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


def test_真值_覆盖区间外与间隔太大是不知道_朝向按角度插值():
    f = B._truth_fn([(0.0, 0.0, 0.0, 3.1), (1.0, 1.0, 0.0, -3.1), (5.0, 2.0, 0.0, 0.0)],
                    max_gap_s=2.0)
    assert f(-0.1) is None and f(5.1) is None and f(3.0) is None
    x, _y, w = f(0.5)
    assert x == 0.5 and abs(abs(w) - 3.14159) < 0.01                # 跨 ±π 走近路


def test_真值_乱序重复非有限都拒绝():
    for bad in ([(0.0, 0, 0, 0), (0.0, 1, 0, 0)], [(1.0, 0, 0, 0), (0.0, 1, 0, 0)],
                [(0.0, float("nan"), 0, 0)]):
        with pytest.raises(B.TruthError):
            B._truth_fn(bad, max_gap_s=1.0)


def test_真值不覆盖的时段不算对也不算错():
    rows = [(0.0, True, "", (9.0, 0.0, 0.0)), (1.0, True, "", (9.0, 0.0, 0.0)),
            (2.0, False, "x", None)]
    m = B.trust_metrics(rows, lambda t: None, -1.0)
    assert m["wrong_trust_duration_s"] == 0.0 and m["truth_unknown_s"] == 2.0
    assert m["truth_coverage"] == 0.0


def test_里程报文停了当断流(monkeypatch):
    """报文彻底停发(不是标无效)超过 ODOM_STALE_S,代理收到的是「里程无效」。"""
    from nexwar_localizer import replay
    from nexwar_localizer.core import SLIO_QUALITY
    from nexwar_localizer.frames import Frames

    from nexwar_agent.bridge_localizer import BridgeLocalizer
    case = next(c for c in B.SYNTHETIC if c.id == "S16")
    frames, odom, _t, _te = B._scenario(case.params)
    assert odom[-1][0] < frames[-1].stamp - 10                      # 报文真的停了,不是标无效
    assert all(ok for _t, _p, ok in odom)
    seen = []
    orig = BridgeLocalizer.update
    monkeypatch.setattr(BridgeLocalizer, "update",
                        lambda self, o, ok=True: (seen.append(ok), orig(self, o, ok))[1])
    flat = Frames(up=(0.0, 0.0, 1.0), sensor_up=(0.0, 0.0, 1.0),
                  sensor_forward=(1.0, 0.0, 0.0), sensor_height=0.0)
    msgs = replay.simulate(frames[:100], flat, (0.0, 0.0, 0.0), quality=SLIO_QUALITY)
    B.agent_timeline(msgs, odom[:30], (0.0, 0.0, 0.0), until=frames[99].stamp, odometry=True)
    assert True in seen and seen[-1] is False


def _chain_store(tmp_path, **extra):
    store = _store(tmp_path)
    (store / "slio").mkdir()
    cfg = store / "slio.yaml"
    cfg.write_text("x: 1\n")
    p = {"bag": "b", "bag_sha256": B._sha256(store / "b"), "prior": "p",
         "prior_sha256": B._sha256(store / "p"), "init": [0, 0, 0],
         "superlio_root": str(store / "slio"), "superlio_config": str(cfg), **extra}
    return store, p


def test_真实录包_SuperLIO_参数哈希与现场不符是_INVALID(tmp_path):
    store, p = _chain_store(tmp_path, superlio_config_sha256="0" * 64)
    o = B.run_cases([B.Case("R4", "chain", "t", (), "", params=p)], root=None, store=store,
                    work=tmp_path / "w")["outcomes"][0]
    assert o["result"] == "INVALID" and "现场" in o["note"]


def test_真实录包_真值元数据不全是_INVALID(tmp_path):
    store, p = _chain_store(tmp_path)
    (store / "ref.tum").write_text("0 0 0 0 0 0 0 1\n")
    p.update(reference_tum="ref.tum", reference_tum_sha256=B._sha256(store / "ref.tum"),
             reference_frame="map")
    o = B.run_cases([B.Case("R5", "chain", "t", (), "", params=p)], root=None, store=store,
                    work=tmp_path / "w")["outcomes"][0]
    assert o["result"] == "INVALID" and "元数据" in o["note"]


def test_用户1205_AB只比代码_复用同一份SuperLIO输出(tmp_path, monkeypatch):
    """同一程序同一配置,人给初值那一段 8 遍落点有 4 种:两版各跑各的,差别归不到代码。"""
    work = tmp_path / "B" / "work" / "B02" / "repeat-02"
    work.mkdir(parents=True)
    monkeypatch.delenv(B.LIO_FROM_ENV, raising=False)
    assert B._lio_from("B02", work) is None
    src = tmp_path / "A" / "work"
    (src / "B02" / "repeat-02" / "lio_bag").mkdir(parents=True)
    (src / "B02" / "repeat-02" / "lio_bag" / "metadata.yaml").write_text("x")
    monkeypatch.setenv(B.LIO_FROM_ENV, str(src))
    got = B._lio_from("B02", work)
    assert got == src / "B02" / "repeat-02" / "lio_bag"
    assert (work / "lio_bag" / "metadata.yaml").read_text() == "x"
    with pytest.raises(FileNotFoundError):
        B._lio_from("B03", tmp_path / "w" / "B03" / "repeat-01")


def test_用户1205_同一份SuperLIO输出_哈希跟着走(tmp_path):
    d = tmp_path / "lio_bag"
    d.mkdir()
    (d / "lio_bag_0.db3").write_bytes(b"abc")
    (d / "metadata.yaml").write_text("不算进哈希")
    h = B._dir_sha256(d)
    (d / "metadata.yaml").write_text("改了也一样")
    assert B._dir_sha256(d) == h
    (d / "lio_bag_0.db3").write_bytes(b"abd")
    assert B._dir_sha256(d) != h


def test_用户1205_固定的SuperLIO输出进长期回归_按清单哈希核(tmp_path):
    store, work = tmp_path / "store", tmp_path / "w"
    (store / "o").mkdir(parents=True)
    (store / "o" / "x_0.db3").write_bytes(b"lio")
    work.mkdir()
    assert B._fixed_output({}, store, work) == (None, "")
    p = {"superlio_output": "o", "superlio_output_sha256": B._sha256(store / "o")}
    src, why = B._fixed_output(p, store, work)
    assert why == "" and src == store / "o" and (work / "lio_bag" / "x_0.db3").exists()
    p["superlio_output_sha256"] = "0" * 64
    assert B._fixed_output(p, store, tmp_path / "w2")[1].startswith("INVALID:")


def test_用户1205_清单里固定输出的用例_都登记了哈希和来源():
    cases = json.loads((Path(B.__file__).with_name("loc_baseline_cases.json")).read_text())
    cases = cases["cases"] if isinstance(cases, dict) else cases
    fixed = [c for c in cases if c["params"].get("superlio_output")]
    assert {c["id"] for c in fixed} >= {"B02-S", "B02-D"}
    for c in fixed:
        assert len(c["params"]["superlio_output_sha256"]) == 64
        assert c["params"]["superlio_output_source"]
        assert c["params"]["expect"]["trusted_without_valid_pose"] == ["<=", 0]
