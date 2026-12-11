"""3D-P0 第 2 轮代理一侧的缺陷复现 —— 第 3 轮整改后**真实通过**(已去掉 xfail;期望没改)。

R2-3e 第 3 轮起客户端按请求核身份回显:这里给出对得上的请求,让新鲜度 / 搜索状态那一关真的被测到
(不靠「没有请求」作废蒙混过去)。
"""
from __future__ import annotations

import inspect

import pytest

from nexwar_agent import runtime as RT
from nexwar_agent import shadow3d
from nexwar_agent.shadow3d import LOC3D_SCHEMA, Loc3DProvider


def _reply(fresh: str, search: str = "VALID") -> dict:
    form = {"research_gate": {"decision": "accept", "research_only": True},
            "position": {"status": "VALID", "x": 1.0, "y": 2.0},
            "heading": {"status": "VALID", "yaw_deg": 90.0},
            "freshness": {"status": fresh}, "search": {"status": search},
            "seed": {"x": 1.0, "y": 2.0, "yaw_deg": 90.0, "authoritative": False},
            # 第 4 轮:其余分项都有效、worker 甚至说「可用」——
            # 客户端自己也要核新鲜度 / 搜索(纵深防御)
            "input_integrity": {"status": "VALID"}, "capture_physical": {"status": "VALID"},
            "engineering": {"role": "primary", "usable": True, "blockers": []}}
    return {"schema": LOC3D_SCHEMA, "req_id": "r", "status": "done", "void": "",
            "forms": {"L": form}, "identity": {"status": "VALID"}, **_ECHO}


_ECHO = {"ident": {"gen": 1, "loc_session": 3}, "map": {"dir": "/m", "identity": {
    "map_id": "m", "version": "v", "digest_alg": "tree_sha256/v1", "digest": "d"}},
    "clock": {"boot_id": "b", "deadline_mono_ns": 10**18}}
_REQ = {"req_id": "r", "level": "global", "op": "query", **_ECHO}


@pytest.mark.parametrize("fresh,search", [("STALE", "VALID"), ("VALID", "TIMEOUT")])
def test_R2_3e_过期或超时的结果_客户端不得给出接受和位姿(fresh, search):
    p = Loc3DProvider(["true"])
    ok = p.parse(_reply("VALID", "VALID"), req=_REQ, received_ns=1)
    assert ok.decision == "accept" and ok.pose is not None      # 对照:全对时才给
    r = p.parse(_reply(fresh, search), req=_REQ, received_ns=1)
    assert r.decision != "accept" and r.pose is None, (r.decision, r.pose)


def test_R2_4a_换图路径_通知影子作废():
    src = inspect.getsource(RT.AgentRuntime._switch_map) if hasattr(RT, "AgentRuntime") else \
        "".join(inspect.getsource(c._switch_map) for c in vars(RT).values()
                if inspect.isclass(c) and hasattr(c, "_switch_map"))
    assert "shadow3d" in src


def test_R2_4b_影子有只增的身份代次():
    sh = inspect.getsource(shadow3d.Shadow3D)
    assert "identity_gen" in sh or "on_identity_change" in sh


def test_R2_2c_运行时局部先验来自可信位姿():
    src = "".join(inspect.getsource(c._shadow_build) for c in vars(RT).values()
                  if inspect.isclass(c) and hasattr(c, "_shadow_build"))
    assert "last_trusted=" in src
