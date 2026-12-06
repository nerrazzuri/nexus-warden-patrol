"""D60 最小黑匣子:默认关、不阻塞、有界、滚动、盘紧降级、写错不抛、
出事前后窗口、退出、隐私白名单。"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nexwar_agent import blackbox as B


def _snap(t, *, latched=False, gen=1, revoked=""):
    return {"t_mono": t, "t_wall": 1000 + t, "map": ["m", "1"],
            "loc": {"permit_why": "", "session": 3, "revoked_why": revoked, "moving": False},
            "fault": {"latched": latched, "gen": gen}}


def _box(tmp_path, **kw):
    kw.setdefault("start", False)
    kw.setdefault("disk_free", lambda p: 10 * 2**30)
    return B.BlackBox(tmp_path / "bb", **kw)


def _lines(p: Path):
    return [json.loads(x) for x in p.read_text().splitlines()]


# ------------------------------------------------------------ 开关


def test_默认关_要显式开():
    assert B.from_env({}) is None
    assert B.from_env({"NEXWAR_BLACKBOX": "0"}) is None
    assert not B.enabled({"NEXWAR_BLACKBOX": "true"})


def test_开了_目录可配(tmp_path):
    tap = B.from_env({"NEXWAR_BLACKBOX": "1", "NEXWAR_BLACKBOX_DIR": str(tmp_path / "x")})
    try:
        assert tap is not None and tap.box.dir == tmp_path / "x"
    finally:
        tap.box.close()


# ------------------------------------------------------------ 平时:按周期记、滚动、有界


def test_周期记录_按大小滚动_文件数有上限(tmp_path):
    bx = _box(tmp_path, period_s=1.0, max_file_bytes=1500, max_files=3)
    for i in range(200):
        bx.handle(_snap(i * 0.5))                       # 2 Hz 进,1 Hz 记
    bx.close()
    files = sorted((tmp_path / "bb").glob("bb-*.jsonl"))
    assert len(files) == 3, "旧文件删掉"
    assert all(f.stat().st_size <= 1500 for f in files)
    assert bx.stats["written"] == 100
    ts = [r["t_mono"] for f in files for r in _lines(f)]
    assert ts == sorted(ts) and ts[-1] == pytest.approx(99.0)


# ------------------------------------------------------------ 出事:前后窗口


def test_新锁存_写事件文件_带出事前和之后的窗口(tmp_path):
    bx = _box(tmp_path, period_s=100.0, pre_s=2.0, post_s=1.0)
    t = 0.0
    for _ in range(50):                                  # 0..4.9 s 正常
        bx.handle(_snap(t))
        t = round(t + 0.1, 3)
    for _ in range(30):                                  # 5.0 s 起锁存
        bx.handle(_snap(t, latched=True, gen=2))
        t = round(t + 0.1, 3)
    bx.close()
    ev = list((tmp_path / "bb").glob("event-*.jsonl"))
    assert len(ev) == 1 and bx.stats["events"] == 1
    rows = _lines(ev[0])
    ts = [r["t_mono"] for r in rows]
    assert ts[0] == pytest.approx(3.0) and ts[-1] == pytest.approx(6.0), "前 2 s、后 1 s"
    assert any(not r["fault"]["latched"] for r in rows) and rows[-1]["fault"]["latched"]


def test_撤销原因变了_也算出事_同一状态不重复触发(tmp_path):
    bx = _box(tmp_path, period_s=100.0, pre_s=1.0, post_s=0.5)
    for i in range(10):
        bx.handle(_snap(i * 0.1))
    for i in range(10, 40):
        bx.handle(_snap(i * 0.1, revoked="FATAL"))
    bx.close()
    assert bx.stats["events"] == 1


def test_事件文件数和大小有上限(tmp_path):
    bx = _box(tmp_path, period_s=100.0, pre_s=1.0, post_s=0.2, max_events=2, max_event_bytes=2000)
    t = 0.0
    for k in range(5):
        for _ in range(5):
            bx.handle(_snap(t, gen=k))
            t += 0.1
        for _ in range(20):
            bx.handle(_snap(t, latched=True, gen=k + 100))
            t += 0.1
    bx.close()
    ev = list((tmp_path / "bb").glob("event-*.jsonl"))
    assert bx.stats["events"] == 5 and len(ev) == 2
    assert all(f.stat().st_size <= 2000 for f in ev)


# ------------------------------------------------------------ 盘紧、写错


def test_盘紧_只写事件_更紧_什么都不写(tmp_path):
    free = {"v": 10 * 2**30}
    bx = _box(tmp_path, period_s=0.0, min_free=1000, disk_free=lambda p: free["v"])
    bx.handle(_snap(0.0))
    assert bx.mode == "normal" and bx.stats["written"] == 1
    free["v"] = 500
    bx.handle(_snap(1.0))
    bx.handle(_snap(2.0, latched=True, gen=2))
    assert bx.mode == "events_only" and bx.stats["written"] == 1 and bx.stats["events"] == 1
    free["v"] = 100
    bx.handle(_snap(3.0, latched=True, gen=3))
    bx.handle(_snap(4.0, latched=False, gen=3))
    bx.handle(_snap(5.0, latched=True, gen=4))
    assert bx.mode == "off" and bx.stats["events"] == 1
    assert bx.stats["skipped_disk"] >= 4
    bx.close()


def test_盘满写不进_计数不抛_之后恢复(tmp_path, monkeypatch):
    bx = _box(tmp_path, period_s=0.0)
    bx.handle(_snap(0.0))

    class Full:
        def write(self, b):
            raise OSError(28, "No space left on device")

        def flush(self):
            pass

        def close(self):
            pass

    bx._fh = Full()
    bx._file_bytes = 0
    bx.handle(_snap(1.0))
    assert bx.stats["write_errors"] == 1 and bx._fh is None
    bx.handle(_snap(2.0))
    assert bx.stats["written"] == 2, "下一条换新文件接着写"
    bx.close()


def test_目录建不了_不抛(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    bx = B.BlackBox(f / "bb", start=False, disk_free=lambda p: 10 * 2**30, period_s=0.0)
    bx.handle(_snap(0.0))
    bx.handle(_snap(1.0, latched=True, gen=2))
    assert bx.stats["write_errors"] >= 1
    bx.close()


# ------------------------------------------------------------ 不阻塞:慢写、队列满


def test_写得慢_队列满就丢_offer永远不等(tmp_path, monkeypatch):
    gate = threading.Event()
    bx = B.BlackBox(tmp_path / "bb", queue_max=4, disk_free=lambda p: 10 * 2**30,
                    close_timeout_s=0.2)
    real = bx.handle
    monkeypatch.setattr(bx, "handle", lambda s: (gate.wait(5), real(s)))
    t0 = time.perf_counter()
    for i in range(200):
        bx.offer(_snap(i * 0.01))
    took = time.perf_counter() - t0
    assert took < 0.1, took
    assert bx.stats["dropped_full"] >= 190
    gate.set()
    bx.close()


def test_退出_写线程卡死也只等close_timeout(tmp_path, monkeypatch):
    bx = B.BlackBox(tmp_path / "bb", disk_free=lambda p: 10 * 2**30, close_timeout_s=0.2)
    monkeypatch.setattr(bx, "handle", lambda s: time.sleep(5))
    bx.offer(_snap(0.0))
    time.sleep(0.05)
    t0 = time.perf_counter()
    bx.close()
    assert time.perf_counter() - t0 < 1.0
    assert bx._thread.daemon


def test_退出_正常时写完再关(tmp_path):
    bx = B.BlackBox(tmp_path / "bb", disk_free=lambda p: 10 * 2**30, period_s=0.0)
    for i in range(20):
        bx.offer(_snap(float(i)))
    bx.close()
    rows = [r for f in (tmp_path / "bb").glob("bb-*.jsonl") for r in _lines(f)]
    assert len(rows) == 20 and not bx._thread.is_alive()


# ------------------------------------------------------------ 快照:白名单、读不到不抛


def _rt(**extra):
    permit = SimpleNamespace(kind="nav", session=3, seq=7, map_ref=("m", "1"), max_speed_mps=0.5)
    return SimpleNamespace(
        loaded_map=("m", "1"), clock_skew_s=0.12,
        permits=SimpleNamespace(why=""),
        arbiter=SimpleNamespace(_permit=permit, session=3, revoked_why="", moving=True, rejected=2,
                                stop_gen=1, stop_sent_gen=1, stop_pending=""),
        fault_latch=SimpleNamespace(latched=None, gen=4), **extra)


def test_快照_白名单字段(tmp_path):
    s = B.snapshot(_rt(), wall=lambda: 5.0, mono=lambda: 1.0, store=tmp_path)
    assert s["map"] == ["m", "1"] and s["permit"]["seq"] == 7 and s["loc"]["moving"] is True
    assert s["fault"] == {"latched": False, "gen": 4} and s["cmd"]["rejected"] == 2
    assert s["clock_skew_s"] == pytest.approx(0.12) and "disk_free_mb" in s["res"]
    json.dumps(s)


def test_隐私_凭据_人员_视频_不进黑匣子(tmp_path):
    rt = _rt(token="SECRET-TOKEN-FAKE", password="FAKE-PW",
             person_view=SimpleNamespace(faces=["x"]),
             video=SimpleNamespace(url="rtsp://user:FAKE@cam"))
    bx = _box(tmp_path, period_s=0.0)
    tap = B.RuntimeTap(bx, tmp_path)
    bx.offer = bx.handle                                  # 同步写,方便查
    tap.tick(rt)
    bx.close()
    text = "".join(f.read_text() for f in (tmp_path / "bb").glob("*.jsonl"))
    assert text
    for bad in ("SECRET", "FAKE", "rtsp", "faces", "person", "video", "token", "password"):
        assert bad not in text, bad


def test_运行时缺字段_快照照出_tick不抛(tmp_path):
    s = B.snapshot(SimpleNamespace())
    assert s["map"] is None and s["permit"] is None and s["fault"]["latched"] is None

    class Bad:
        @property
        def arbiter(self):
            raise RuntimeError("boom")

    bx = _box(tmp_path)
    tap = B.RuntimeTap(bx, tmp_path)
    tap.tick(Bad())
    assert tap.errors == 1


def test_运行时接线_默认关时不建():
    src = (Path(B.__file__).parent / "runtime.py").read_text(encoding="utf-8")
    assert "blackbox.from_env()" in src and "self._blackbox.tick(self)" in src
