"""D64 / R8b:站点的机器人启动记录与连续性证明(离线反例)。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexwar_site.continuity import ContinuityLedger
from nexwar_site.db import SiteDB


class _派:
    def __init__(self):
        self.clients: dict = {}
        self.sent: list = []
        self.fail = False

    async def map_command(self, rid, kind, payload, *, issued_by):
        if self.fail:
            raise RuntimeError("机器人不在线")
        self.sent.append((rid, kind, payload, issued_by))
        return {"ack": {"result": "accepted"}}

    def caps(self, rid, inst, *, prev=None, latched=False, gen=1, items="", cont=False):
        fa = {"instance": inst, "prev": prev, "latched": latched, "gen": gen, "items": items,
              "continuity": cont}
        self.clients[rid] = SimpleNamespace(capabilities=SimpleNamespace(
            tasks={"fault_ack": fa, "fault_continuity": {}}))


@pytest.fixture
def 台(tmp_path):
    db = SiteDB(tmp_path / "s.db")
    d = _派()
    t = {"ms": 1000}
    return db, d, ContinuityLedger(db, d, now_ms=lambda: t["ms"]), tmp_path


async def test_连续_上一个见过_没锁_中间没有别的_发ok(台):
    db, d, led, _ = 台
    d.caps("r1", "A")
    await led.tick()
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    await led.tick()
    assert d.sent == [("r1", "fault_continuity",
                       {"instance": "C", "prev": "A", "gen": 1, "ok": True, "why": ""},
                       "site:continuity")]
    await led.tick()
    assert len(d.sent) == 1, "每个实例只答一次"


async def test_R8b_中间进程写不进盘但连上过站点_锁存在站点账上_不连续(台):
    """A 正常退出;B 整个进程写不进本机盘、见过致命故障(内存里锁着)、连得上站点;C 读到 A 的
    clean_stop。站点账上 A 之后有 B(锁着)→ C 收到「不连续」。"""
    db, d, led, _ = 台
    d.caps("r1", "A")
    await led.tick()
    d.caps("r1", "B", prev="A", latched=True, gen=9, items="7: 左前腿过流")
    await led.tick()
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    await led.tick()
    p = d.sent[-1][2]
    assert p["ok"] is False and "1 个进程" in p["why"] and "B" in p["why"] and "锁着" in p["why"]


async def test_上一个站点没见过_不连续(台):
    db, d, led, _ = 台
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    await led.tick()
    p = d.sent[-1][2]
    assert p["ok"] is False and "没有上一个进程" in p["why"]


async def test_上一个最后看到时锁着_不连续(台):
    db, d, led, _ = 台
    d.caps("r1", "A", latched=True, gen=3, items="7: 过流")
    await led.tick()
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    await led.tick()
    assert d.sent[-1][2]["ok"] is False and "锁着" in d.sent[-1][2]["why"]


async def test_没报上一个_不连续(台):
    db, d, led, _ = 台
    d.caps("r1", "C", prev=None, latched=True, cont=True)
    await led.tick()
    assert d.sent[-1][2]["ok"] is False


async def test_发不出去_下一拍再发(台):
    db, d, led, _ = 台
    d.caps("r1", "A")
    await led.tick()
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    d.fail = True
    await led.tick()
    assert d.sent == []
    d.fail = False
    await led.tick()
    assert d.sent and d.sent[-1][2]["ok"] is True


async def test_不待证的机器人_只记账不发(台):
    db, d, led, _ = 台
    d.caps("r1", "A", latched=True, items="x")
    await led.tick()
    assert d.sent == []
    rows = db._conn.execute("SELECT instance, latched, items FROM robot_instances").fetchall()
    assert [tuple(r) for r in rows] == [("A", 1, "x")]


async def test_站点重启_账在库里_照样能证明(台):
    db, d, led, tmp = 台
    d.caps("r1", "A")
    await led.tick()
    led2 = ContinuityLedger(SiteDB(tmp / "s.db"), d, now_ms=lambda: 2000)
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    await led2.tick()
    assert d.sent[-1][2]["ok"] is True


async def test_别的机器人的实例不算中间进程(台):
    db, d, led, _ = 台
    d.caps("r1", "A")
    await led.tick()
    d.caps("r2", "X")
    await led.tick()
    d.caps("r1", "C", prev="A", latched=True, cont=True)
    await led.tick()
    assert [s for s in d.sent if s[0] == "r1"][-1][2]["ok"] is True


async def test_锁存变了_镜像跟着更新(台):
    db, d, led, _ = 台
    d.caps("r1", "A")
    await led.tick()
    d.caps("r1", "A", latched=True, gen=2, items="7: 过流")
    await led.tick()
    r = db._conn.execute("SELECT latched, gen, items FROM robot_instances").fetchone()
    assert tuple(r) == (1, 2, "7: 过流")
