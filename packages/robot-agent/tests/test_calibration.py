"""Phase 6:标定数据读取与适用域验证。标定不接进运行时(生产误差界仍是 Uncalibrated)。"""

import copy
import json
import math
import re
from pathlib import Path

import pytest

from nexwar_agent import calibration as C
from nexwar_agent.safety_margin import PARAMS


def _good():
    return {
        "version": 1, "id": "cal-1", "robot": "R1", "created": 1000.0, "expires": 5000.0,
        "datasets": {"calibration": ["d1", "d2"], "acceptance": ["a1"]},
        "acceptance": {"passed": True, "by": "QA", "report": "docs/x.md"},
        "margin": {k: {"value": 0.1, "source": "I01"} for k in PARAMS},
        "bounds": [
            {"domain": {"map": ["m@1"], "surface": ["tile"], "speed_mps": [0.0, 0.6]},
             "position_m": 0.2, "yaw_rad": 0.05, "source": "H1"},
            {"domain": {"map": ["m@1"], "speed_mps": [0.0, 0.4]},
             "position_m": 0.3, "yaw_rad": 0.06, "source": "H1"},
        ],
    }


NOW = {"map": "m@1", "surface": "tile", "speed_mps": 0.3}


def test_好的标定_读出来_取在域里最保守的那条(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(_good()))
    cal = C.load(p, robot="R1")
    row, why = cal.bound_for(NOW, 2000.0)
    assert why == "" and row.position_m == 0.3, "两条都在域里:取保守的"
    row, why = cal.bound_for({**NOW, "speed_mps": 0.5}, 2000.0)
    assert row.position_m == 0.2
    assert all(cal.margin.params[k].calibrated for k in PARAMS)


@pytest.mark.parametrize("now,frag", [
    ({"surface": "tile", "speed_mps": 0.3}, "没有「map」"),
    ({**NOW, "map": "m@2"}, "不在标定的适用域里"),
    ({**NOW, "speed_mps": 0.9}, "超出标定的适用域"),
    ({**NOW, "speed_mps": math.nan}, "没有「speed_mps」"),
    ({"map": "m@1", "speed_mps": 0.5}, "没有「surface」"),
])
def test_域外或工况缺键_没有误差界(now, frag):
    cal = C.parse(_good(), robot="R1")
    row, why = cal.bound_for(now, 2000.0)
    assert row is None and frag in why


def test_过期_墙钟不对_都不用():
    cal = C.parse(_good(), robot="R1")
    assert cal.bound_for(NOW, 5000.0)[0] is None
    assert "早于" in cal.bound_for(NOW, 500.0)[1]
    assert cal.bound_for(NOW, math.nan)[0] is None


def _bad(fn):
    d = copy.deepcopy(_good())
    fn(d)
    return d


@pytest.mark.parametrize("mut,frag", [
    (lambda d: d.update(version=2), "version"),
    (lambda d: d.update(robot="R2"), "不是"),
    (lambda d: d.update(expires=900.0), "expires"),
    (lambda d: d["datasets"].update(acceptance=[]), "独立验收数据集"),
    (lambda d: d["datasets"].update(acceptance=["d1"]), "隔离"),
    (lambda d: d["acceptance"].update(passed=False), "验收没通过"),
    (lambda d: d.pop("acceptance"), "验收没通过"),
    (lambda d: d["margin"].pop(PARAMS[0]), "缺"),
    (lambda d: d["margin"].update(bogus={"value": 1, "source": "x"}), "不认识的参数"),
    (lambda d: d["margin"][PARAMS[0]].update(value=math.inf), "值不对"),
    (lambda d: d["margin"]["swept_half_width_m"].update(value=0), "值不对"),
    (lambda d: d["margin"][PARAMS[0]].pop("source"), "source"),
    (lambda d: d.update(bounds=[]), "bounds"),
    (lambda d: d["bounds"][0].update(position_m=0), "有限正数"),
    (lambda d: d["bounds"][0].update(domain={}), "没有适用域"),
    (lambda d: d["bounds"][0]["domain"].pop("map"), "地图"),
    (lambda d: d["bounds"][0]["domain"].update(lighting=["day"]), "不认识的键"),
    (lambda d: d["bounds"][0]["domain"].update(speed_mps=[1.0, 0.5]), "下限"),
    (lambda d: d["bounds"][0]["domain"].update(surface=[]), "非空字符串列表"),
])
def test_坏标定文件_整份拒_不部分采用(mut, frag):
    with pytest.raises(C.CalibrationError, match=frag):
        C.parse(_bad(mut), robot="R1")


def test_读不了的文件_拒(tmp_path):
    with pytest.raises(C.CalibrationError):
        C.load(tmp_path / "nope.json", robot="R1")
    (tmp_path / "x.json").write_text("{")
    with pytest.raises(C.CalibrationError):
        C.load(tmp_path / "x.json", robot="R1")


class _A:
    sigma_xy, sigma_yaw = 0.1, 0.02


def test_误差界来源_在域里才给calibrated_否则退回未标定():
    cal = C.parse(_good(), robot="R1")
    st = {"now": dict(NOW), "wall": 2000.0}
    src = C.CalibratedBounds(cal, lambda: st["now"], lambda: st["wall"])
    b = src.bound(_A(), True)
    assert b.source == "calibrated" and b.applicable and b.position_m == 0.3
    b = src.bound(_A(), False)
    assert b.source == "provisional" and not b.applicable, "里程不可用:不给标定的界"
    st["now"] = {**NOW, "map": "x@1"}
    b = src.bound(_A(), True)
    assert b.source == "provisional" and not b.applicable and "适用域" in src.why
    st["now"], st["wall"] = dict(NOW), 9999.0
    assert src.bound(_A(), True).source == "provisional"

    def boom():
        raise RuntimeError
    assert C.CalibratedBounds(cal, boom, lambda: 2000.0).bound(_A(), True).source == "provisional"


def test_标定不接进生产运行时():
    src = Path(__file__).resolve().parents[1] / "src" / "nexwar_agent"
    for f in src.rglob("*.py"):
        if f.name == "calibration.py":
            continue
        t = f.read_text(encoding="utf-8")
        assert not re.search(r"\bCalibratedBounds\b|nexwar_agent\.calibration|from nexwar_agent "
                             r"import calibration", t), f"{f.name} 接了标定(要用户批准)"
