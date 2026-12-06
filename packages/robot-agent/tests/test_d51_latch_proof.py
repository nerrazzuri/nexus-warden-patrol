"""D51(开发第 5 阶段):故障锁存的启动证明、写盘各阶段失败、异常重启、断流重连、确认绑定。

**只是离线故障注入**:用替身让 ``open`` / ``write`` / ``fsync`` / ``os.replace``
抛 ENOSPC / EROFS / EIO,
用改回文件内容模拟「换名没落盘」。**不是硬件掉电验证**(掉电台架另批,见
``docs/开发线第5阶段-D51-SF4持久化收口-20261206.md``)。

| 反例 | 期望 | 测试 |
|---|---|---|
| R8:锁存写不进 → 重启读到旧的健康记录 | 旧记录是本进程 ``running`` → 锁着 | ``R8_*`` |
| R3:换名后、目录 fsync 前掉电 | ``running`` 已证明落盘 → 锁着;没证明 → 一直锁着 | ``R3_*`` |
| 写盘各阶段失败 × ENOSPC / EROFS / EIO | 没锁也锁上(STORE_WHY),许可撤销;解锁不生效 | ``写盘_*`` |
| 正常退出 | ``clean_stop``,下次启动没锁(可用性) | ``正常退出_*`` |
| 正常退出时写不进 | 文件留 ``running`` → 下次锁着 | ``R8_正常退出也写不进_*`` |
| 确认绑定 (instance, gen) | 旧实例 / 旧世代 / 退出中 都拒 | ``确认_*`` |
| S3:故障来源从不明恢复(``fresh`` 契约) | 启动、断流后恢复都锁存;``snapshot`` 不锁 | ``S3_*`` |
"""
from __future__ import annotations

import errno
import json
import os
import random

import pytest
from test_relocalize import _ack, _goto
from test_runtime_localizer import _候选不等时间  # noqa: F401 - autouse 夹具跟着用
from test_runtime_localizer import 台子 as 运行台子
from test_runtime_maps import _cmd

from nexwar_agent import fault_latch
from nexwar_agent import runtime as rt_mod
from nexwar_agent.bridges import hal_device
from nexwar_agent.fault_latch import FILE_NAME, STORE_WHY, FaultLatch


def _钟():
    return lambda: 1_000


@pytest.fixture
def 生产策略(monkeypatch):
    monkeypatch.setattr(fault_latch, "MISSING_POLICY", "latch")


def _读(p):
    return json.loads((p / FILE_NAME).read_text(encoding="utf-8"))


def _干净起(tmp_path):
    """上一个进程正常退出、没锁 → 这一个起来没锁。"""
    (tmp_path / FILE_NAME).write_text(json.dumps(
        {"version": 2, "latched": None, "gen": 7, "instance": "prev", "state": "clean_stop"}),
        encoding="utf-8")
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched is None and fl.armed
    return fl


# ------------------------------------------------------------ 写盘各阶段 × 错误种类

_ERRS = {"ENOSPC": errno.ENOSPC, "EROFS": errno.EROFS, "EIO": errno.EIO}


class _坏盘:
    """在指定阶段抛指定 errno;``armed`` 之后才开始坏(先让本进程起来)。"""

    def __init__(self, monkeypatch, stage: str, err: int):
        self.on = False
        real_open, real_fsync, real_replace, real_osopen = open, os.fsync, os.replace, os.open

        def boom():
            raise OSError(err, os.strerror(err))

        def 开(f, mode="r", *a, **k):
            if self.on and stage == "open" and "w" in mode:
                boom()
            fh = real_open(f, mode, *a, **k)
            if self.on and stage == "write" and "w" in mode:
                class _W:
                    def __enter__(s):
                        return s

                    def __exit__(s, *x):
                        fh.close()

                    def write(s, _):
                        boom()

                    def flush(s):
                        pass

                    def fileno(s):
                        return fh.fileno()
                return _W()
            return fh

        def 同步(fd):
            if self.on and stage == "fsync_file" and not os.path.isdir(f"/proc/self/fd/{fd}"):
                boom()
            if self.on and stage == "fsync_dir" and os.path.isdir(f"/proc/self/fd/{fd}"):
                boom()
            return real_fsync(fd)

        def 换名(a, b):
            if self.on and stage == "replace":
                boom()
            return real_replace(a, b)

        def 开目录(p, flags, *a):
            if self.on and stage == "open_dir":
                boom()
            return real_osopen(p, flags, *a)
        monkeypatch.setattr(fault_latch, "open", 开, raising=False)
        monkeypatch.setattr(fault_latch.os, "fsync", 同步)
        monkeypatch.setattr(fault_latch.os, "replace", 换名)
        monkeypatch.setattr(fault_latch.os, "open", 开目录)


_STAGES = ("open", "write", "fsync_file", "replace", "open_dir", "fsync_dir")


@pytest.mark.parametrize("stage", _STAGES)
@pytest.mark.parametrize("err", sorted(_ERRS))
def test_写盘_运行中各阶段失败_没锁也锁上_解锁不生效(tmp_path, monkeypatch, stage, err):
    fl = _干净起(tmp_path)
    bad = _坏盘(monkeypatch, stage, _ERRS[err])
    bad.on = True
    g0 = fl.gen
    fl.latch("7: 左前腿过流")
    assert fl.latched == "7: 左前腿过流" and fl.store_error and fl.gen > g0
    why = fl.ack(fl.gen, by="admin", instance=fl.instance)
    assert why.startswith("store_failed") and fl.latched, "持久化没成功的解锁不生效"
    assert fl.latched, "解锁失败后仍锁着"


@pytest.mark.parametrize("stage", _STAGES)
@pytest.mark.parametrize("err", sorted(_ERRS))
def test_写盘_启动时running落不了盘_本进程一直锁着(tmp_path, monkeypatch, stage, err):
    (tmp_path / FILE_NAME).write_text(json.dumps(
        {"version": 2, "latched": None, "gen": 7, "instance": "prev", "state": "clean_stop"}),
        encoding="utf-8")
    bad = _坏盘(monkeypatch, stage, _ERRS[err])
    bad.on = True
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert not fl.armed and fl.latched == STORE_WHY and fl.store_error
    assert fl.ack(fl.gen, by="admin", instance=fl.instance).startswith("store_failed")
    bad.on = False                                        # 存储恢复:确认那一笔落盘成功才解
    assert fl.ack(fl.gen, by="admin", instance=fl.instance) == "" and fl.latched is None
    assert _读(tmp_path)["state"] == "running" and _读(tmp_path)["instance"] == fl.instance


def test_写盘_只有解锁那一笔失败_锁存内容保持原样(tmp_path, monkeypatch):
    fl = _干净起(tmp_path)
    fl.latch("7: 左前腿过流")
    bad = _坏盘(monkeypatch, "replace", errno.ENOSPC)
    bad.on = True
    assert fl.ack(fl.gen, by="a", instance=fl.instance).startswith("store_failed")
    assert fl.latched == "7: 左前腿过流", "不把故障内容换成存储原因(人要看到原来锁的是什么)"


# ------------------------------------------------------------ R8 / R3:重启读到旧记录


def test_R8_锁存写不进_进程崩了_重启读到本进程running_锁着(tmp_path, monkeypatch):
    fl = _干净起(tmp_path)
    bad = _坏盘(monkeypatch, "replace", errno.ENOSPC)
    bad.on = True
    fl.latch("7: 左前腿过流")                       # 写不进,盘上还是「running、没锁」
    d = _读(tmp_path)
    assert d["latched"] is None and d["state"] == "running", "旧的健康记录"
    bad.on = False                                        # 崩了(不 close),重启时盘又好了
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == fault_latch.ABNORMAL_WHY and again.prev_state == "running"


def test_R8_正常退出也写不进_文件留running_下次锁着(tmp_path, monkeypatch):
    fl = _干净起(tmp_path)
    bad = _坏盘(monkeypatch, "replace", errno.EROFS)
    bad.on = True
    fl.latch("7: 左前腿过流")
    assert fl.close() is False
    bad.on = False
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == fault_latch.ABNORMAL_WHY


def test_R3_锁存的换名没落盘_盘上退回本进程running_重启锁着(tmp_path):
    fl = _干净起(tmp_path)
    before = (tmp_path / FILE_NAME).read_text(encoding="utf-8")     # 本进程 running、没锁
    fl.latch("7: 左前腿过流")
    (tmp_path / FILE_NAME).write_text(before, encoding="utf-8")     # 掉电:换名丢了
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == fault_latch.ABNORMAL_WHY


def test_R3_running那一笔的目录fsync失败_本进程不算起来_一直锁着(tmp_path, monkeypatch):
    (tmp_path / FILE_NAME).write_text(json.dumps(
        {"version": 2, "latched": None, "gen": 7, "instance": "prev", "state": "clean_stop"}),
        encoding="utf-8")
    bad = _坏盘(monkeypatch, "fsync_dir", errno.EIO)
    bad.on = True
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert not fl.armed and fl.latched == STORE_WHY, "证明不了 running 落了盘,就不许没锁地跑"


def test_R3_正常退出记录的换名没落盘_退回running_下次锁着(tmp_path):
    fl = _干净起(tmp_path)
    before = (tmp_path / FILE_NAME).read_text(encoding="utf-8")
    assert fl.close()
    (tmp_path / FILE_NAME).write_text(before, encoding="utf-8")
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == fault_latch.ABNORMAL_WHY, "宁可多要一次确认"


def test_异常重启_崩溃不close_下次锁着(tmp_path):
    _干净起(tmp_path)                                    # 不 close = 崩溃 / 被杀 / 掉电
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == fault_latch.ABNORMAL_WHY and again.prev_instance


def test_正常退出_没锁_下次起来没锁(tmp_path):
    fl = _干净起(tmp_path)
    assert fl.close()
    d = _读(tmp_path)
    assert d["state"] == "clean_stop" and d["instance"] == fl.instance and d["latched"] is None
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched is None and again.prev_state == "clean_stop"


def test_正常退出_锁着_下次照样锁着_内容不丢(tmp_path):
    fl = _干净起(tmp_path)
    fl.latch("7: 左前腿过流")
    assert fl.close()
    again = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert again.latched == "7: 左前腿过流" and again.gen == fl.gen


def test_文件不存在_生产策略_锁着(tmp_path, 生产策略):
    fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
    assert fl.latched == fault_latch.MISSING_WHY and fl.armed


# ------------------------------------------------------------ 确认绑定、世代唯一


def test_确认_旧实例号_拒(tmp_path):
    fl = _干净起(tmp_path)
    fl.latch("7: 左前腿过流")
    assert fl.ack(fl.gen, by="a", instance="someone-else").startswith("stale_instance")
    assert fl.latched


def test_确认_退出中_拒(tmp_path):
    fl = _干净起(tmp_path)
    fl.latch("7: 左前腿过流")
    fl.close()
    assert fl.ack(fl.gen, by="a", instance=fl.instance).startswith("closed")


def test_确认_实例号每次启动不同(tmp_path):
    seen = set()
    for _ in range(20):
        fl = FaultLatch(tmp_path / FILE_NAME, now_ms=_钟())
        seen.add(fl.instance)
        fl.close()
    assert len(seen) == 20 and all(len(i) == 32 for i in seen)


def test_世代_同一进程里只增不减_任何操作序列(tmp_path, monkeypatch):
    """同一进程里世代号严格单调(可证明不撞):随机的锁 / 同内容 / 新发生 / 确认 / 写盘失败序列。"""
    rnd = random.Random(51)
    fl = _干净起(tmp_path)
    bad = _坏盘(monkeypatch, "replace", errno.EIO)
    issued = []
    for _ in range(400):
        op = rnd.choice(("latch", "same", "again", "ack", "badon", "badoff"))
        g = fl.gen
        if op == "latch":
            fl.latch(f"c{rnd.randrange(5)}")
        elif op == "same" and fl.latched:
            fl.latch(fl.latched)
        elif op == "again" and fl.latched:
            fl.latch(fl.latched, new_occurrence=True)
        elif op == "ack":
            fl.ack(fl.gen, by="a", instance=fl.instance)
        elif op == "badon":
            bad.on = True
        elif op == "badoff":
            bad.on = False
        assert fl.gen >= g
        if fl.latched is not None:
            issued.append((fl.gen, fl.latched))
    # 同一世代只对应一个锁存内容
    by_gen: dict[int, set[str]] = {}
    for g, txt in issued:
        by_gen.setdefault(g, set()).add(txt)
    assert all(len(v) == 1 for v in by_gen.values())


# ------------------------------------------------------------ 端到端:运行时


@pytest.fixture
async def 台(tmp_path):
    t = await 运行台子().起(tmp_path)
    yield t
    await t.收()


def _契约(t, value):
    caps = t.dog.hal_capabilities()
    import dataclasses
    new = dataclasses.replace(caps, faults=value)
    t.dog.hal_capabilities = lambda: new


async def test_端到端_运行中写盘失败_当拍撤许可_不接新任务(台, monkeypatch):
    t = 台
    await t.连()
    await t.rt._on_cmd(_goto(5.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.rt.arbiter.permit is not None
    _坏盘(monkeypatch, "replace", errno.ENOSPC).on = True
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    assert t.rt.arbiter.permit is None and t.rt.fault_latch.store_error
    t.dog.clear_faults()
    await t.拍(5)
    g, inst = t.rt.fault_latch.gen, t.rt.fault_latch.instance
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": g, "by": "admin",
                                        "instance": inst}, "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and a["reason"].startswith("store_failed"), a
    fa = t.rt._extra_tasks()["fault_ack"]
    assert fa["latched"] and fa["store_error"]


async def test_端到端_确认不带实例号_拒(台):
    t = 台
    await t.连()
    t.dog.inject_fault("7", True, "左前腿过流")
    await t.拍(3)
    t.dog.clear_faults()
    await t.拍(3)
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": t.rt.fault_latch.gen,
                                        "by": "admin"}, "a1", t.c))
    await t.拍(1)
    a = _ack(t.ears)
    assert a["result"] == "rejected" and "instance" in a["reason"], a


async def test_端到端_正常关闭写clean_stop_崩溃重启锁着(台):
    t = 台
    await t.连()
    await t.拍(3)
    await t.rt.close()
    assert _读(t.tmp)["state"] == "clean_stop"
    t.rt = t.新代理()
    await t.rt.start()
    await t.拍(3)
    # D64 / R8b:正常关过也先锁成「连续性待证」(本机证明不了中间没有别的进程),站点证明后才解
    assert t.rt.fault_latch.latched == fault_latch.CONTINUITY_WHY
    # 不 close 直接换一个进程 = 崩溃
    t.rt = t.新代理()
    await t.rt.start()
    await t.拍(3)
    assert t.rt.fault_latch.latched == fault_latch.ABNORMAL_WHY
    await t.rt._on_cmd(_goto(3.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05 and "等人工确认" in t.rt.permits.why


async def test_S3_fresh契约_刚启动读到健康_锁存要人确认(台):
    t = 台
    _契约(t, "fresh")
    await t.连()
    await t.拍(5)
    fl = t.rt.fault_latch
    assert fl.latched == rt_mod.FAULT_START_WHY
    await t.rt._on_cmd(_goto(3.0, 0.0, "g1", t.c))
    await t.拍(15)
    assert t.dog.x < 0.05, "不把「启动后没看到」当成「没发生」"
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": fl.gen, "by": "admin",
                                        "instance": fl.instance}, "a1", t.c))
    await t.拍(2)
    assert _ack(t.ears)["result"] == "accepted" and fl.latched is None
    await t.拍(10)
    assert fl.latched is None, "确认后来源一直新鲜:不再锁"


async def test_S3_fresh契约_断流后恢复_再锁一次(台):
    t = 台
    _契约(t, "fresh")
    await t.连()
    await t.拍(5)
    fl = t.rt.fault_latch
    await t.rt._on_cmd(_cmd("fault_ack", {"confirm": True, "gen": fl.gen, "by": "admin",
                                        "instance": fl.instance}, "a1", t.c))
    await t.拍(3)
    assert fl.latched is None
    real = t.dog.faults

    async def 坏():
        raise RuntimeError("旁路断了")
    t.dog.faults = 坏
    await t.拍(int(hal_device.FAULT_STALE_MS / 100) + 5)
    assert t.rt._device_fault_state()[0] == "unknown"
    t.dog.faults = real
    await t.拍(5)
    assert fl.latched == rt_mod.FAULT_GAP_WHY


async def test_S3_snapshot契约_断流后恢复_不锁(台):
    t = 台
    await t.连()
    await t.拍(5)
    fl = t.rt.fault_latch
    assert fl.latched is None
    real = t.dog.faults

    async def 坏():
        raise RuntimeError("旁路断了")
    t.dog.faults = 坏
    await t.拍(int(hal_device.FAULT_STALE_MS / 100) + 5)
    t.dog.faults = real
    await t.拍(5)
    assert fl.latched is None, "snapshot:重连后读到的就是当前完整故障列表"


def test_守卫_D1Max适配器声明fresh_不是snapshot():
    """厂家没确认重推 / 快照语义(B3/B5)之前,D1 Max 不能声明 snapshot。"""
    from pathlib import Path

    import nexwar_adapter_d1max.hal as h
    src = Path(h.__file__).read_text(encoding="utf-8")
    assert 'faults="fresh"' in src and 'faults="snapshot"' not in src
