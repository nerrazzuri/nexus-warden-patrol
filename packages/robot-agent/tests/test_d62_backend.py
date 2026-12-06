"""D62:方案 2 原型接在 Nav2 后端上的反例(开关 ``D62_OPTION2`` 打开)。

对应 D55 22 条旧 XFAIL 里的 5 条安全契约(新语义):① 没握手 / 握手不对 → 不执行、说清原因;
④⑬ 取消以后要**实测停稳**才签新授权;⑨ 脱困动作的速度也要授权 + 扫掠;⑲ 换路以后旧代次的速度丢。
"""
from __future__ import annotations

import math

import pytest
from test_nav2_backend import _台, 假转接

from nexwar_agent import motion_auth as MA
from nexwar_agent import option2 as O2
from nexwar_agent.bridges import nav2_nav as N
from nexwar_patrol.protocol.nav_types import Pose


class 回执转接(假转接):
    """每收一拍 tick 就像真转接节点一样回执:TF = 按它收到的 map_odom ∘ odom 算的 map→base_link。"""

    def __init__(self, *a, digest=None, tf_bias=0.0, **kw):
        super().__init__(*a, **kw)
        self.ack = None
        self.acking = True
        self.digest = digest
        self.tf_bias = tf_bias
        self._dig = ""

    def send(self, m):
        r = super().send(m)
        if m["type"] == "plan":                         # 父类只给自己回规划(子类要自己回)
            gx, gy, gyaw = m["goal"]
            sx, sy, _ = m["start"]
            n = max(1, int(math.dist((sx, sy), (gx, gy)) / 0.025))
            self.plan_results[m["req_id"]] = {
                "type": "plan_result", "req_id": m["req_id"], "ok": True,
                "poses": [[sx + (gx - sx) * i / n, sy + (gy - sy) * i / n, gyaw]
                          for i in range(n + 1)]}
        if m["type"] == "map":
            self._dig = self.digest or MA.map_identity(m["dir"]).digest
        if m["type"] == "tick" and self.acking and m.get("map_odom") is not None:
            mx, my, myaw = m["map_odom"]
            ox, oy, oyaw = m["odom"]
            c, s = math.cos(myaw), math.sin(myaw)
            tf = [mx + c * ox - s * oy + self.tf_bias, my + s * ox + c * oy, myaw + oyaw]
            self.ack = {"type": "exec_ack", "epoch": "e1", "map_digest": self._dig,
                        "session": m.get("loc_session"), "tf": tf, "tf_ms": m["t_ms"]}
        return r


@pytest.fixture
def 方案2(monkeypatch):
    monkeypatch.setattr(N, "D62_OPTION2", True)


async def _开(tmp_path, link):
    t = _台(tmp_path, link)
    t.nav.loc_session = 1
    await t.start(1.5, 4.0)
    return t


async def _速度(t, link, vx, wz=0.0, *, gid=None, src="ctl", n=5):
    g = t.nav._nav2_goal if gid is None else gid
    for _ in range(n):
        link.now += 0.1
        link.cmd = (link.now, 1, vx, 0.0, wz, g, src, 10_000)
        await t.一拍()


async def test_开关关着_没有方案2的对象():
    assert N.D62_OPTION2 is False or N.Nav2NavBackend._o2 is None


async def test_有握手_签授权_Nav2的速度照走(方案2, tmp_path):
    link = 回执转接()
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    await t.跑(0.3)
    g = t.nav._o2.auth.grant
    assert g is not None and g.goal_id == str(t.nav._nav2_goal)
    assert g.route_digest == t.nav._route_ident.digest
    assert link.kinds("goal")[-1]["controller"] == N.D62_CONTROLLER
    x0 = t.r.x
    await _速度(t, link, 0.4, n=20)
    assert t.r.x > x0 + 0.2


async def test_契约1_没握手_不执行_说清原因(方案2, tmp_path):
    link = 回执转接()
    link.acking = False
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    x0 = t.r.x
    await _速度(t, link, 0.4, n=20)
    assert abs(t.r.x - x0) < 1e-3
    why = [d["why"] for k, d in t.events if k == "d62_refused"]
    assert why and "授权" in why[0]


@pytest.mark.parametrize("kw", [{"digest": "0" * 64}, {"tf_bias": 0.3}])
async def test_契约1_握手不对_地图不是同一份_或_TF不是代理发的_不执行(方案2, tmp_path, kw):
    link = 回执转接(**kw)
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    x0 = t.r.x
    await _速度(t, link, 0.4, n=20)
    assert abs(t.r.x - x0) < 1e-3
    assert t.nav._o2.auth.grant is None


async def test_握手断了_授权过期_停(方案2, tmp_path):
    link = 回执转接()
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    await _速度(t, link, 0.4, n=5)
    link.acking = False
    t.nav._o2.ack_tf_stamp -= 1.0                       # 最后一份回执已经旧了
    x0 = t.r.x
    await _速度(t, link, 0.4, n=10)
    # 有效期内(授权 0.4 s、TF 0.35 s)可能还走几拍;过了一律停
    assert abs(t.r.x - x0) < 0.4 * (O2.GRANT_TTL_S + O2.TF_MAX_AGE_S) + 0.05
    assert t.nav._last_vx == 0.0
    assert any(k == "d62_refused" for k, _ in t.events)


async def test_契约19_换路以后_旧代次的速度丢(方案2, tmp_path):
    link = 回执转接()
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    await _速度(t, link, 0.3, n=3)
    old = t.nav._nav2_goal
    t.nav._resend_goal()                                # 换一条查过的路 = 新目标号、新授权
    assert t.nav._nav2_goal != old and t.nav._o2.auth.cancelling is None
    x0 = t.r.x
    await _速度(t, link, 0.4, gid=old, n=10)            # 旧目标晚到的速度
    assert abs(t.r.x - x0) < 0.05


async def test_契约4_13_取消以后_实测停稳才签新授权(方案2, tmp_path):
    link = 回执转接()
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    await _速度(t, link, 0.4, n=10)
    o2 = t.nav._o2
    t.nav._cancel_nav2()
    assert o2.auth.cancelling is not None and o2.auth.grant is None
    assert isinstance(o2.grant(99, "t", "R"), MA.Verdict), "取消回执 / 零指令不算停稳"
    t.nav._vel = [0.3, 0.0, 0.0]                        # 里程还在动
    t.nav._feed()
    assert o2.auth.cancelling is not None
    t.nav._vel, t.nav._v_meas = [0.0, 0.0, 0.0], 0.0     # 里程实测停稳
    t.nav._feed()
    assert o2.auth.cancelling is None
    assert isinstance(o2.grant(99, "t", "R"), MA.Grant)


async def test_契约9_脱困动作的速度_目标要对_授权有效_扫掠过了才执行(方案2, tmp_path):
    link = 回执转接()
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    await t.跑(0.3)
    gid = t.nav._nav2_goal
    await _速度(t, link, -0.15, gid=gid - 1, src="beh", n=3)       # 别的目标的脱困
    assert t.nav._last_vx >= -1e-9
    await _速度(t, link, -0.15, gid=gid, src="beh", n=3)
    assert t.nav._last_vx < -0.1, "授权有效、后面是空的:执行"
    t.nav._o2.cancel()                                             # 撤了授权
    await _速度(t, link, -0.15, gid=gid, src="beh", n=3)
    assert t.nav._last_vx >= -1e-9


async def test_代理自己发的每一拍也过扫掠_没位姿不发(方案2, tmp_path):
    link = 回执转接()
    t = await _开(tmp_path, link)
    t.nav._o2_here = None
    await t.nav._send(0.3, 0.0, 0.1)
    assert t.nav._last_vx == 0.0 and t.nav._o2.counts.get("no_pose") == 1


# ---------------------------------------------------------------- 独立执行裁判


def _judge():
    import importlib.util
    from pathlib import Path
    p = Path(__file__).resolve().parents[3] / "tools" / "d62_exec_judge.py"
    spec = importlib.util.spec_from_file_location("d62_exec_judge", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


async def test_执行日志_裁判重判_合法跑法零违规_脱困也记(方案2, tmp_path, monkeypatch):
    import json
    log = tmp_path / "exec.jsonl"
    monkeypatch.setattr(N, "D62_LOG", str(log))
    link = 回执转接()
    t = await _开(tmp_path, link)
    await t.nav.goto(Pose.from_xy_yaw(6.0, 4.0, 0.0))
    await _速度(t, link, 0.4, n=10)
    old = t.nav._nav2_goal
    t.nav._resend_goal()
    await _速度(t, link, 0.4, gid=old, n=5)               # 旧目标晚到的:不执行、不记
    await _速度(t, link, 0.4, n=5)
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    assert rows and {r["src"] for r in rows} <= {"ctl", "beh", "agent"}
    res = _judge().judge(rows)
    assert res["ok"], res


def test_裁判_造的违规都认得出来():
    j = _judge()
    ok = {"t": 1.0, "vx": 0.3, "wz": 0.0, "src": "ctl", "cmd_goal": 5, "nav_goal": 5,
          "session": 1, "map_digest": "M", "route_digest": "R",
          "ack": {"session": 1, "map": "M", "epoch": "e"}, "ack_tf_stamp": 0.9,
          "grant": {"gen": 1, "goal": "5", "route": "R", "session": 1, "map": "M", "epoch": "e",
                    "kind": "follow_path", "expires": 1.2}, "cancelling": None}
    assert j.judge_row(ok) == []
    cases = {
        "no_grant": {"grant": None},
        "wrong_goal": {"cmd_goal": 4},
        "expired": {"t": 1.3, "ack_tf_stamp": 1.2},
        "cancelling": {"cancelling": 1},
        "stale_session": {"session": 2, "ack": {"session": 2, "map": "M", "epoch": "e"}},
        "bad_ack": {"ack": {"session": 1, "map": "M", "epoch": "其他进程"}},
        "tf_old": {"ack_tf_stamp": 0.5},
        "wrong_route": {"route_digest": "R2"},
        "kind": {"vx": -0.2},
    }
    for want, kw in cases.items():
        assert want in j.judge_row({**ok, **kw}), want
    assert j.judge([{**ok, "src": "agent"}])["agent_own"] == 1
