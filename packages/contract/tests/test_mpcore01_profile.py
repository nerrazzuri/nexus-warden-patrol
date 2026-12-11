"""MP-CORE-01 P0:能力档案契约 + D1 Max 黄金表(跟今天的常数逐位相等)+ 不回落 D1 Max。"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from nexwar_contract import footprint as FP
from nexwar_contract import robot_profile as RP
from nexwar_contract.errors import ContractError
from nexwar_contract.robot_profile import D1MAX, Val

ROOT = Path(__file__).resolve().parents[3]


#: 黄金表:今天(12-11)D1 Max 的数,写死在测试里。档案或 footprint 哪边动了数都会红。
GOLDEN = {"BODY_LEN": 0.93, "BODY_WID": 0.48, "BASE_MARGIN": 0.05, "ROUTE_MARGIN": 0.20,
          "ROUTE_MARGIN_MIN": 0.10, "BASE_HALF_LEN": 0.93 / 2 + 0.05,
          "BASE_HALF_WID": 0.48 / 2 + 0.05, "ROUTE_MIN_WIDTH": 2 * (0.48 / 2 + 0.05 + 0.20),
          "ROUTE_FLOOR_WIDTH": 2 * (0.48 / 2 + 0.05 + 0.10)}


def test_黄金表_D1Max写死的数():
    d = RP.derived(D1MAX)
    assert set(d) == set(GOLDEN)
    for k, v in GOLDEN.items():
        assert d[k] == v, k


def test_黄金表_D1Max派生尺寸跟footprint逐位相等():
    d = RP.derived(D1MAX)
    for k in ("BODY_LEN", "BODY_WID", "BASE_MARGIN", "ROUTE_MARGIN", "ROUTE_MARGIN_MIN",
              "BASE_HALF_LEN", "BASE_HALF_WID", "ROUTE_MIN_WIDTH", "ROUTE_FLOOR_WIDTH"):
        assert d[k] == getattr(FP, k), k                    # == 不是近似:一个数都不能变


def test_黄金表_Nav2_footprint四点():
    d = RP.derived(D1MAX)
    txt = (ROOT / "deploy" / "nav2" / "params.yaml").read_text(encoding="utf-8")
    fps = re.findall(r"footprint: '(\[\[.*\]\])'", txt)
    assert len(fps) == 2
    want = [[round(d["BASE_HALF_LEN"], 3), round(d["BASE_HALF_WID"], 3)]]
    for f in fps:
        pts = ast.literal_eval(f)
        assert [[abs(x), abs(y)] for x, y in pts] == want * 4


def test_没有档案就是没有_不回落D1Max():
    assert RP.profile_for(None) is None
    assert RP.profile_for("") is None
    assert RP.profile_for("d1edu") is None
    assert RP.profile_for("unitree_go2") is None
    st = RP.status_for("d1edu")
    assert not st.present and not st.teleop_ok and "profile_missing:d1edu" in st.warnings
    assert RP.status_for(None).warnings[0] == "profile_missing:undeclared"


def test_缺尺寸算不了_不拿别的机型补():
    p = RP.parse_profile(dict(D1MAX.to_wire(), envelope={"body_len": {"source": "unknown"}}))
    with pytest.raises(ContractError, match="body_wid"):
        RP.derived(p)


def test_运动停车没核实_不给默认遥控():
    ok, why = RP.teleop_default(D1MAX)
    assert ok and why == ""
    w = D1MAX.to_wire()
    w["braking"]["teleop_stop_on_link_loss"] = {"value": True, "source": "provisional",
                                                "evidence": "现场感觉"}
    ok, why = RP.teleop_default(RP.parse_profile(w))
    assert not ok and "braking.teleop_stop_on_link_loss" in why
    assert RP.teleop_default(None) == (False, "没有能力档案")


def test_值的来源规则():
    with pytest.raises(ContractError):
        Val(1.0, "unknown")                   # 不知道就不许带数
    with pytest.raises(ContractError):
        Val(None, "provisional")
    with pytest.raises(ContractError):
        Val(1.0, "measured")                  # 核实过要写证据
    with pytest.raises(ContractError):
        Val(1.0, "guess", "x")
    assert Val(1.0, "measured", "rec-1").verified and not Val(1.0, "provisional").verified


def test_线上来回_机型范围():
    assert RP.parse_profile(D1MAX.to_wire()) == D1MAX
    w = dict(D1MAX.to_wire(), model="d1edu")
    with pytest.raises(ContractError):
        RP.parse_profile(w)
    with pytest.raises(ContractError):
        RP.register(RP.parse_profile(D1MAX.to_wire()))   # 不能顶掉已登记的 D1 Max


def test_三类分开_站点业务策略不在档案():
    w = D1MAX.to_wire()
    for k in ("follow_clear_m", "standoff_m", "speed_cap", "patrol_policy"):
        assert all(k not in w[s] for s in RP.SECTIONS)
    assert set(w["margin_policy"]) == {"base_margin", "route_margin", "route_margin_min"}
