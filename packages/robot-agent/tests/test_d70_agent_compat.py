"""D70:成套升级与回滚 —— 代理这一头。

| 情况 | 期望 |
|---|---|
| 锁存文件是更新的格式(回滚到老代理读新文件)/ 坏的 | 当坏文件:锁着(fail closed),原因可诊断 |
| 代理报的兼容级别 | 4(安全联锁),能力里有 ``fault_ack`` / ``fault_continuity`` |
| 新代理配老定位器(协议 1)/ 老代理配新定位器 | 握手明确拒,说协议版本 |
| 定位器报文带不认识的字段 | 这一行明确拒(字段错误),不静默吞 |
| 新代理配老站点(老站点不发 ``fault_ack``):D1 Max 每次启动锁着 | 一直不签运动许可(fail closed) |
"""
from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
from test_relocalize import _ack, _goto
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子

from nexwar_agent import runtime as rt_mod
from nexwar_agent.fault_latch import FILE_NAME, FaultLatch
from nexwar_contract import locbridge as LB
from nexwar_contract.compat import AGENT_LEVEL, INTERLOCK_LEVEL
from nexwar_contract.errors import ContractError


@pytest.mark.parametrize("body", [
    {"version": 3, "latched": None, "gen": 1, "instance": "Z", "state": "clean_stop"},
    "{not json",
])
def test_锁存文件是更新格式或坏的_按坏文件锁住(tmp_path, body):
    (tmp_path / FILE_NAME).write_text(body if isinstance(body, str) else json.dumps(body))
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=lambda: 1)
    assert fl.latched is not None and "故障锁存文件" in fl.latched


async def test_代理报4级_带联锁能力(tmp_path):
    t = await 运行台子().起(tmp_path)
    try:
        caps = t.rt._extra_tasks()
        assert AGENT_LEVEL == INTERLOCK_LEVEL == caps["compat"]["level"] == 4
        assert "fault_ack" in caps and "fault_continuity" in caps
    finally:
        await t.收()


def test_定位器协议号_D53之后是2():
    assert LB.PROTO == 2


def test_定位器报文带不认识的字段_这一行明确拒():
    line = LB.encode(LB.Heartbeat(seq=1)).rstrip(b"\n")
    d = json.loads(line)
    d["future_field"] = 1
    with pytest.raises(ContractError, match="字段错误"):
        LB.parse(json.dumps(d).encode())


async def test_老定位器协议1_握手明确拒_说协议版本(tmp_path):
    t = await 运行台子().起(tmp_path)
    try:
        r, w = await asyncio.open_unix_connection(str(t.d / "loc.sock"))
        w.write(json.dumps({"t": "hello", "proto": 1, "name": "old", "version": "x"}).encode()
                + b"\n")
        await w.drain()
        got = LB.parse(await asyncio.wait_for(r.readline(), 2.0))
        assert isinstance(got, LB.Error) and "协议版本 2" in got.reason and "报的是 1" in got.reason
        w.close()
    finally:
        await t.收()


async def test_新代理配老站点_D1Max每次启动锁着_没人确认就一直不走(tmp_path):
    t = await 运行台子().起(tmp_path)
    try:
        caps = t.dog.hal_capabilities()
        new = dataclasses.replace(caps, faults="fresh")
        t.dog.hal_capabilities = lambda: new
        await t.连()
        await t.拍(5)
        assert t.rt.fault_latch.latched == rt_mod.FAULT_START_WHY
        await t.rt._on_cmd(_goto(2.0, 0.0, "g1", t.c))          # 老站点照样派单,不会发 fault_ack
        await t.拍(10)
        a = _ack(t.ears)
        moved = (await t.dog.odometry()).x
        assert a["result"] != "accepted" or moved == pytest.approx(0.0, abs=0.05), a
    finally:
        await t.收()
