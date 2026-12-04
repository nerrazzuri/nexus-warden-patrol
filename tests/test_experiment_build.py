"""受控运动实验许可(独立构建,定位实施 Phase 5):实验限制本身,以及**生产包里没有它、
生产代码绕不过去**。"""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / "experimental" / "motion-experiment"
if str(EXP) not in sys.path:
    sys.path.insert(0, str(EXP))

from nexwar_experiment import (  # noqa: E402
    HARD_CEILING,
    ExperimentArbiter,
    ExperimentIssuer,
    ExperimentLimits,
    Supervision,
)

from nexwar_agent import motion_permit as mp  # noqa: E402
from nexwar_agent import safety_margin  # noqa: E402
from nexwar_agent.engine import release  # noqa: E402
from nexwar_contract.hal import VelocityCommand  # noqa: E402

M = ("m", "1")


class 钟:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class 假定位:
    def __init__(self, sigma=0.1):
        self.session, self.map_ref, self.latched = 1, M, ""
        self.sigma_xy, self.sigma_yaw = sigma, 0.02

    def why_not(self, odom_ok):
        return ""


def _走(vx=0.2, wz=0.0, origin="nav"):
    return VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=vx, vy=0.0, wz=wz, origin=origin,
                           session=1, obs_age_ms=100 if origin == "relative" else None)


def _台(**kw):
    c = 钟()
    st = {"estop": "", "guard": "", "d": 0.0}
    lim = ExperimentLimits(0.3, 0.4, 10.0, 60.0)
    arb = ExperimentArbiter(c, lim, Supervision("现场负责人(工号)", c.t + 120.0),
                            estop_ok=lambda: st["estop"], stop_guard_ok=lambda: st["guard"],
                            distance_m=lambda: st["d"])
    arb.switch(1)
    a = 假定位(**kw)
    st["space"] = True
    iss = ExperimentIssuer(a, arb, c, space=lambda: safety_margin.Space(
        1.0, 2.0, 2.0, c.t, 0.25, "测试") if st["space"] else None)
    return c, st, arb, iss


# ------------------------------------------------------------ 实验限制


def test_上限要有限正数_不过硬上限():
    for bad in (math.inf, math.nan, 0.0, -1.0):
        with pytest.raises(ValueError):
            ExperimentLimits(bad, 0.4, 10.0, 60.0)
    with pytest.raises(ValueError):
        ExperimentLimits(HARD_CEILING.max_speed_mps + 0.1, 0.4, 10.0, 60.0)
    with pytest.raises(ValueError):
        ExperimentLimits(0.3, 0.4, HARD_CEILING.max_distance_m + 1, 60.0)
    with pytest.raises(ValueError):
        Supervision("  ", 1.0)


def test_未标定的误差界也签_但按实验上限_超了拒():
    c, st, arb, iss = _台()
    assert iss.tick(True) == ""
    p = arb.permit
    assert p is not None and p.max_speed_mps == 0.3 and p.max_yaw_rate_rps == 0.4
    assert arb.check(_走(), M) == ("", "")
    assert arb.check(_走(vx=0.35), M)[0] == "permit_speed"
    assert arb.check(_走(wz=0.5), M)[0] == "permit_turn"


def test_误差界不知道_不签():
    c, st, arb, iss = _台(sigma=math.nan)
    assert "不知道" in iss.tick(True) and arb.permit is None


@pytest.mark.parametrize("what,why", [("estop", "急停"), ("guard", "独立停车保护"),
                                      ("d", "累计走了"), ("t", "时长"), ("sup", "监督过期")])
def test_急停_停车保护_距离_时长_监督_任一不满足_拒而且不再签(what, why):
    c, st, arb, iss = _台()
    assert iss.tick(True) == ""
    if what == "estop":
        st["estop"] = "急停回路断开"
    elif what == "guard":
        st["guard"] = "vel_gate 没心跳"
    elif what == "d":
        st["d"] = 10.0
    elif what == "t":
        c.t += 60.0
    else:
        c.t += 120.0
    if what not in ("t", "sup"):                       # 时间到了生产许可本身也先过期了(照样拒)
        code, w = arb.check(_走(), M)
        assert code and why in w, (code, w)
    assert why in iss.tick(True) and arb.permit is None
    assert arb.check(_走(), M)[0]
    assert arb.check(_走(vx=0.0), M) == ("", ""), "停车永远放行"


def test_生产仲裁的每一条照查_旧会话的命令照样拒():
    c, st, arb, iss = _台()
    iss.tick(True)
    old = VelocityCommand(seq=1, ttl_ms=300, frame="base", vx=0.2, vy=0.0, wz=0.0, session=0)
    assert arb.check(old, M)[0] == "permit_session"
    assert arb.check(_走(origin="teleop"), M)[0] == "permit_lease"


# ------------------------------------------------------------ 跟生产隔离


def test_生产默认_误差界未标定_余量参数全未标定():
    assert isinstance(mp.PRODUCTION_BOUNDS, mp.Uncalibrated)
    assert safety_margin.PRODUCTION_MARGIN.missing() == list(safety_margin.PARAMS)
    assert "没标定" in safety_margin.PRODUCTION_MARGIN.caps(mp.ErrorBound("calibrated", 0.1, 0.01,
                                                                         True)).why


def test_实验许可不在打包清单里():
    assert not any(e.startswith("experimental") for e in release._PACK_INCLUDE)


def test_生产代码不引用实验许可():
    pat = re.compile(r"^\s*(import|from)\s+nexwar_experiment\b", re.M)
    bad = [p for d in ("packages", "src") for p in (ROOT / d).rglob("*.py")
           if pat.search(p.read_text("utf-8", errors="ignore"))]
    assert not bad, bad


def test_打包时夹带实验许可_拒(tmp_path):
    src = tmp_path / "repo"
    (src / "src").mkdir(parents=True)
    (src / "pyproject.toml").write_text("[project]\nname='x'\nversion='1'\n")
    for d in ("config", "deploy"):
        (src / d).mkdir()
    pkg = src / "packages" / "robot-agent" / "src" / "nexwar_agent"
    pkg.mkdir(parents=True)
    (pkg / "ok.py").write_text("x = 1\n")
    release._copy_tree_into(src, tmp_path / "s1")              # 干净的照打
    (pkg / "sneak.py").write_text("from nexwar_experiment import install\n")
    with pytest.raises(release.ReleaseError, match="引用了受控运动实验许可"):
        release._copy_tree_into(src, tmp_path / "s2")
    (pkg / "sneak.py").unlink()
    (src / "packages" / "nexwar_experiment").mkdir()
    (src / "packages" / "nexwar_experiment" / "__init__.py").write_text("")
    with pytest.raises(release.ReleaseError, match="不许有受控运动实验许可"):
        release._copy_tree_into(src, tmp_path / "s3")


def test_P5_I1_实验许可也要有新鲜的近场空间证据():
    c, st, arb, iss = _台()
    assert iss.tick(True) == ""
    st["space"] = False
    assert "空间证据" in iss.tick(True) and arb.permit is None



# ------------------------------------------------------------ Phase 6:实验启动器(只认仿真)

def _card(**kw):
    d = {"version": 1, "id": "exp-1", "ladder": "sim-L5", "supervisor": "现场负责人(工号)",
         "purpose": "仿真演练", "target": "sim", "supervision_s": 60.0,
         "limits": {"max_speed_mps": 0.3, "max_yaw_rate_rps": 0.4, "max_distance_m": 5.0,
                    "max_duration_s": 30.0}}
    d.update(kw)
    return d


@pytest.mark.parametrize("kw,frag", [
    ({"target": "real"}, "真机启动未批准"),
    ({"ladder": "L5"}, "真机级别未批准"),
    ({"version": 2}, "version"),
    ({"id": "../x"}, "id"),
    ({"supervisor": " "}, "supervisor"),
    ({"supervision_s": 0}, "supervision_s"),
    ({"supervision_s": 10_000}, "supervision_s"),
    ({"limits": {"max_speed_mps": 0.3}}, "limits 缺"),
    ({"limits": {"max_speed_mps": 9.0, "max_yaw_rate_rps": 0.4, "max_distance_m": 5.0,
                 "max_duration_s": 30.0}}, "硬上限"),
])
def test_启动器_坏测试单或要真机_不起(kw, frag):
    from nexwar_experiment.launcher import Refused, TestCard
    with pytest.raises(Refused, match=frag):
        TestCard.parse(_card(**kw))


def test_启动器_只认仿真_参数和装出来的HAL都要是仿真(tmp_path):
    import json as _json

    from nexwar_experiment import launcher as L
    card = tmp_path / "c.json"
    card.write_text(_json.dumps(_card()))
    rc = L.main(["--card", str(card), "--", "--transport", "memory://", "--hal", "d1max"],
                root=tmp_path)
    assert rc == L.EXIT_REFUSED
    assert not (tmp_path / "runs").exists(), "拒了就什么都没起、没记录"
    with pytest.raises(L.Refused, match="不是仿真机器人"):
        L.require_sim(type("A", (), {"hal": "sim"})(), object())
    card.write_text(_json.dumps(_card(target="real")))
    assert L.main(["--card", str(card), "--", "--transport", "memory://", "--hal", "sim"],
                  root=tmp_path) == L.EXIT_REFUSED


def test_启动器_没有真机开关():
    src = (EXP / "nexwar_experiment" / "launcher.py").read_text(encoding="utf-8")
    assert not re.search(r"os\.environ|getenv|--real|--force|allow_real", src), \
        "启动器不许有放开真机的开关"


def test_启动器_仿真里装上实验许可_空间证据和导航回执照接():
    from nexwar_experiment import launcher as L

    from nexwar_adapter_sim.robot import SimRobot

    def ack(s, m):
        return ""

    class 运行时:
        def __init__(self):
            self.arbiter = mp.MotionArbiter(lambda: 0.0)
            self.permits = mp.PermitIssuer(lambda: None, self.arbiter, lambda: 0.0,
                                           space=lambda: "空间", degraded_mps=0.2)
            self.permits.nav_ack = ack

        def _anchor_now(self):
            return None

    rt, dog = 运行时(), SimRobot(now_ms=lambda: 0)
    rt.arbiter.moving = True
    with pytest.raises(RuntimeError, match="起来之前装"):
        L.arm(rt, dog, L.TestCard.parse(_card()), lambda: 0.0)
    rt = 运行时()
    rt.arbiter.switch(3)                                  # 仿真里程定位源构造时就切了会话:照接
    odo = L.arm(rt, dog, L.TestCard.parse(_card()), lambda: 0.0)
    assert rt.arbiter.session == 3
    assert isinstance(rt.arbiter, ExperimentArbiter) and isinstance(rt.permits, ExperimentIssuer)
    assert rt.permits.space() == "空间" and rt.permits.degraded_mps == 0.2
    assert rt.permits.nav_ack is ack
    assert rt.arbiter.experiment_why() == ""
    dog._estop = True
    assert "急停" in rt.arbiter.experiment_why()
    dog._estop = False
    dog.x = math.nan
    assert odo() == math.inf
    assert "累计走了" in rt.arbiter.experiment_why()


def test_启动器_记录写到实验目录(tmp_path):
    from nexwar_experiment import launcher as L
    card = L.TestCard.parse(_card())
    p = L.write_record(tmp_path, card, {"ended_because": "到时长", "distance_m": 1.0})
    import json as _json
    body = _json.loads(p.read_text(encoding="utf-8"))
    assert p.parent == tmp_path / "runs" / "experiments" / "exp-1"
    assert body["card"]["limits"]["max_speed_mps"] == 0.3 and body["ended_because"] == "到时长"
