"""SF4 开发阶段 4:站点的故障确认入口 ``POST /api/robots/{id}/fault-ack``。

真 HTTP、真代理、仿真狗。管理员才能确认;世代号站点核一遍、机器人再核一遍;故障还在机器人拒;
审计记下谁确认了哪一世代、什么故障。"""

from __future__ import annotations

import pytest
from test_site_api import PW, _等, 站


@pytest.fixture
def 站点(tmp_path):
    s = 站(tmp_path)
    s.accounts.add("gina", PW, role="guard")
    yield s
    s.close()


def _登(s, name):
    return s.req("POST", "/api/login", {"name": name, "password": PW})[1]["token"]


def _锁存(s):
    return _等(lambda: (s.disp.clients["A"].capabilities is not None
                       and (s.disp.clients["A"].capabilities.tasks.get("fault_ack") or {})
                       .get("latched") and s.disp.clients["A"].capabilities.tasks["fault_ack"]))


def test_故障确认_保安不行_世代不对拒_故障还在机器人拒_消了管理员确认_审计(站点):
    s = 站点
    alice, gina = _登(s, "alice"), _登(s, "gina")
    s.dog.inject_fault("7", True, "左前腿过流")
    fa = _锁存(s)
    gen = fa["gen"]
    assert "左前腿过流" in fa["items"] and fa["source"] == "snapshot"
    inst = fa["instance"]
    body = {"confirm": True, "gen": gen, "instance": inst}
    assert s.req("POST", "/api/robots/A/fault-ack", body, token=gina)[0] == 403
    assert s.req("POST", "/api/robots/A/fault-ack", {"confirm": True}, token=alice)[0] == 400
    code, d = s.req("POST", "/api/robots/A/fault-ack",
                    {"confirm": True, "gen": gen + 1, "instance": inst}, token=alice)
    assert code == 409 and "刷新" in str(d), d
    # D51:不带实例号 400;实例号对不上(机器人重启过,界面是旧的)409
    code, d = s.req("POST", "/api/robots/A/fault-ack", {"confirm": True, "gen": gen},
                    token=alice)
    assert code == 400 and "instance" in str(d), d
    code, d = s.req("POST", "/api/robots/A/fault-ack",
                    {"confirm": True, "gen": gen, "instance": "old-boot"}, token=alice)
    assert code == 409 and "重启" in str(d), d
    # D52:机器人能力说此刻不能确认(故障还在)→ 站点直接 409,原因带 blockers
    assert fa["ack_ready"] is False and "fault_present" in fa["blockers"]
    code, d = s.req("POST", "/api/robots/A/fault-ack", body, token=alice)
    assert code == 409 and "fault_present" in str(d), d
    # 站点看到的能力是旧的(说能确认)也没用:机器人收到时再核一遍,拒(回执原样回)
    s.disp.clients["A"].capabilities.tasks["fault_ack"] = dict(fa, ack_ready=True, blockers=[])
    code, d = s.req("POST", "/api/robots/A/fault-ack", body, token=alice)
    assert code == 200 and d["ack"]["result"] == "rejected" \
        and d["ack"]["reason"].startswith("fault_present"), ("故障还在,机器人拒(回执原样回)", d)
    s.dog.clear_faults()
    _等(lambda: s.agent._device_fault_state() == ("", ""))   # 机器人读到干净的一拍
    _等(lambda: s.disp.clients["A"].capabilities.tasks["fault_ack"].get("ack_ready"))
    code, d = s.req("POST", "/api/robots/A/fault-ack", body, token=alice)
    assert code == 200 and d["ack"]["result"] == "accepted" and d["ack"]["data"]["cleared"], \
        d["ack"].get("reason")
    assert s.agent.fault_latch.latched is None
    assert s.agent.fault_latch.last_ack["by"] == "alice"
    # 机器人拒了的那次站点也回 200(回执原样回),所以 200 的有两条:都审计、都带世代
    oks = _等(lambda: [a for a in s.req("GET", "/api/audit", token=alice)[1]["audit"]
                       if a["actor"] == "alice" and "fault-ack" in a["action"]
                       and a["status"] == 200][:2] or None)
    assert len(oks) == 2 and all(a["detail"]["gen"] == gen and a["detail"]["instance"] == inst
                                 for a in oks), oks
    det = oks[0]["detail"]
    assert det["gen"] == gen and det["latched"] and "左前腿过流" in det["items"], det
    assert det["category"] == "fault", det
    _等(lambda: s.disp.clients["A"].capabilities.tasks["fault_ack"]["latched"] is False)


def test_故障确认_机器人不支持_409(站点):
    s = 站点
    alice = _登(s, "alice")
    _等(lambda: s.disp.clients["A"].capabilities is not None)
    s.disp.clients["A"].capabilities.tasks.pop("fault_ack", None)
    code, d = s.req("POST", "/api/robots/A/fault-ack", {"confirm": True, "gen": 0}, token=alice)
    assert code == 409 and "不支持" in str(d), d
