"""3D-P0 第 2 轮(Owner 12-11 整改方向)—— 代理一侧的**缺陷复现**,先不修。

写成「整改后应当成立」的断言,现在 ``xfail(strict=True)``:现在失败 = 复现成立。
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
            "seed": {"x": 1.0, "y": 2.0, "yaw_deg": 90.0, "authoritative": False}}
    return {"schema": LOC3D_SCHEMA, "req_id": "r", "status": "done", "void": "",
            "forms": {"L": form}, "identity": {"status": "VALID"}}


@pytest.mark.xfail(strict=True, reason="R2-3e:客户端不看新鲜度 / 搜索状态,"
                   "过了截止的结果仍当接受 + 位姿")
@pytest.mark.parametrize("fresh,search", [("STALE", "VALID"), ("VALID", "TIMEOUT")])
def test_R2_3e_过期或超时的结果_客户端不得给出接受和位姿(fresh, search):
    p = Loc3DProvider(["true"])
    r = p.parse(_reply(fresh, search))
    assert r.decision != "accept" and r.pose is None, (r.decision, r.pose)


@pytest.mark.xfail(strict=True, reason="R2-4a:换图 / 换会话只在下一次 offer 时按值比较;"
                   "代理换图不通知影子")
def test_R2_4a_换图路径_通知影子作废():
    src = inspect.getsource(RT.AgentRuntime._switch_map) if hasattr(RT, "AgentRuntime") else \
        "".join(inspect.getsource(c._switch_map) for c in vars(RT).values()
                if inspect.isclass(c) and hasattr(c, "_switch_map"))
    assert "shadow3d" in src


@pytest.mark.xfail(strict=True, reason="R2-4b:作废按 (map_ref, loc_session) 值相等判断,"
                   "没有只增代次;"
                   "A→B→A 且中间没有新查询时,旧结果照样进对照")
def test_R2_4b_影子有只增的身份代次():
    sh = inspect.getsource(shadow3d.Shadow3D)
    assert "identity_gen" in sh or "on_identity_change" in sh


@pytest.mark.xfail(strict=True, reason="R2-2c:运行时把没核过的二维候选当局部先验;"
                   "最近可信位姿 + 之后可信里程没有接上")
def test_R2_2c_运行时局部先验来自可信位姿():
    src = "".join(inspect.getsource(c._shadow_build) for c in vars(RT).values()
                  if inspect.isclass(c) and hasattr(c, "_shadow_build"))
    assert "last_trusted=" in src
