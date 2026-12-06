"""D60 最小巡逻黑匣子(默认关,``NEXWAR_BLACKBOX=1`` 才开)。

记什么(**只读白名单字段**,不碰视频、人员、凭据、日志原文):

- 定位门控:许可不签的原因、仲裁器会话、撤销原因、在不在动;当前许可(种类、会话、序号、限速);
- 地图版本;指令计数(仲裁器拒绝数、停车世代 已要 / 已发);
- 故障锁存(锁没锁、世代);时间源(墙钟、单调钟、站点钟差);资源(负载、进程内存、盘余量)。

怎么记:

- :meth:`BlackBox.offer` 只往**有界队列**里塞一份快照,满了就丢、记丢了几条,**永远不阻塞、不抛**;
- 后台线程写:平时每 ``period_s`` 记一行到滚动文件(``bb-<n>.jsonl``,按大小滚动,最多 N 个);
- 内存里留最近 ``pre_s`` 秒的全速快照;触发(新锁存、撤销原因变了)时把这段**连同之后 ``post_s``
  秒**写进一个事件文件(``event-<序号>.jsonl``,最多 M 个,旧的删);
- 盘紧(剩余 < ``min_free``)→ 只写事件;更紧(< ``min_free / 4``)→ 什么都不写,只计数;
- 写出错(盘满、只读)→ 计数、不抛;退出时 :meth:`close` 最多等 ``close_timeout_s``,线程是守护线程。

上限:``max_files × max_file_bytes + max_events × max_event_bytes``。
"""

from __future__ import annotations

import collections
import json
import logging
import os
import queue
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ENV = "NEXWAR_BLACKBOX"
DEFAULT_DIR = Path("/var/lib/nexwar/blackbox")


def enabled(env: dict[str, str] | None = None) -> bool:
    return (env if env is not None else os.environ).get(ENV, "") == "1"


# ------------------------------------------------------------ 快照(白名单)


def _g(o: Any, *path: str) -> Any:
    for p in path:
        if o is None:
            return None
        o = getattr(o, p, None)
    return o


def _plain(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return round(v, 4) if v == v and abs(v) != float("inf") else str(v)
    if isinstance(v, (tuple, list)):
        return [_plain(x) for x in v]
    return str(v)


def _resources(store: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        out["load1"] = round(os.getloadavg()[0], 2)
    except OSError:
        pass
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            out["rss_mb"] = round(int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20, 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        out["disk_free_mb"] = shutil.disk_usage(store).free // 2**20
    except OSError:
        pass
    return out


def snapshot(rt: Any, *, wall: Callable[[], float] = time.time,
             mono: Callable[[], float] = time.monotonic,
             store: Path | None = None) -> dict[str, Any]:
    """从运行时读白名单字段。读不到的就是 None;这里不许抛。"""
    permit = None
    try:
        p = _g(rt, "arbiter", "_permit")
        if p is not None:
            permit = {"kind": p.kind, "session": p.session, "seq": p.seq,
                      "map_ref": _plain(p.map_ref), "max_speed_mps": _plain(p.max_speed_mps)}
    except Exception:                                   # noqa: BLE001 — 黑匣子不许带走这一拍
        permit = "unreadable"
    latch = _g(rt, "fault_latch")
    snap = {
        "t_wall": _plain(wall()), "t_mono": _plain(mono()),
        "clock_skew_s": _plain(_g(rt, "clock_skew_s")),
        "map": _plain(_g(rt, "loaded_map")),
        "loc": {"permit_why": _plain(_g(rt, "permits", "why")),
                "session": _plain(_g(rt, "arbiter", "session")),
                "revoked_why": _plain(_g(rt, "arbiter", "revoked_why")),
                "moving": _plain(_g(rt, "arbiter", "moving"))},
        "permit": permit,
        "cmd": {"rejected": _plain(_g(rt, "arbiter", "rejected")),
                "stop_gen": _plain(_g(rt, "arbiter", "stop_gen")),
                "stop_sent_gen": _plain(_g(rt, "arbiter", "stop_sent_gen")),
                "stop_pending": _plain(_g(rt, "arbiter", "stop_pending"))},
        "fault": {"latched": _g(latch, "latched") is not None if latch is not None else None,
                  "gen": _plain(_g(latch, "gen"))},
    }
    if store is not None:
        snap["res"] = _resources(store)
    return snap


def trigger_key(s: dict[str, Any]) -> tuple:
    """什么变了算「出事」:锁存世代(新锁存)、撤销原因。"""
    return (bool(s.get("fault", {}).get("latched")), s.get("fault", {}).get("gen"),
            s.get("loc", {}).get("revoked_why") or "")


# ------------------------------------------------------------ 记录器


class BlackBox:
    def __init__(self, directory: Path, *, period_s: float = 1.0, pre_s: float = 30.0,
                 post_s: float = 30.0, max_file_bytes: int = 2 * 2**20, max_files: int = 8,
                 max_events: int = 8, max_event_bytes: int = 4 * 2**20,
                 min_free: int = 512 * 2**20, queue_max: int = 256, close_timeout_s: float = 1.0,
                 disk_free: Callable[[Path], int] | None = None, start: bool = True) -> None:
        self.dir = Path(directory)
        self.period_s, self.pre_s, self.post_s = period_s, pre_s, post_s
        self.max_file_bytes, self.max_files = max_file_bytes, max_files
        self.max_events, self.max_event_bytes = max_events, max_event_bytes
        self.min_free = min_free
        self.close_timeout_s = close_timeout_s
        self._free = disk_free or (lambda p: shutil.disk_usage(p).free)
        self._q: queue.Queue = queue.Queue(maxsize=queue_max)
        self.stats = {"offered": 0, "dropped_full": 0, "written": 0, "skipped_disk": 0,
                      "write_errors": 0, "events": 0}
        self.mode = "normal"                       # normal / events_only / off
        self._ring: collections.deque = collections.deque()
        self._last_key: tuple | None = None
        self._last_periodic = -float("inf")
        self._event_until = -float("inf")
        self._event_fh: Any = None
        self._event_bytes = 0
        self._event_seq = 0
        self._fh: Any = None
        self._file_bytes = 0
        self._file_seq = 0
        self._thread: threading.Thread | None = None
        if start:
            self._thread = threading.Thread(target=self._run, name="blackbox", daemon=True)
            self._thread.start()

    # ---- 控制线程这边:只塞队列

    def offer(self, snap: dict[str, Any]) -> bool:
        self.stats["offered"] += 1
        try:
            self._q.put_nowait(snap)
            return True
        except queue.Full:
            self.stats["dropped_full"] += 1
            return False

    def close(self) -> None:
        try:
            self._q.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None:
            self._thread.join(self.close_timeout_s)
        self._close_files()

    # ---- 写线程

    def _run(self) -> None:
        while True:
            s = self._q.get()
            if s is None:
                return
            try:
                self.handle(s)
            except Exception:                           # 写线程不许死
                self.stats["write_errors"] += 1
                log.exception("黑匣子这一条没处理好")

    def handle(self, s: dict[str, Any]) -> None:
        """处理一份快照(写线程里调;测试可以直接调)。"""
        t = float(s.get("t_mono") or 0.0)
        self._ring.append((t, s))
        while self._ring and t - self._ring[0][0] > self.pre_s:
            self._ring.popleft()
        self._update_mode()
        key = trigger_key(s)
        fired = self._last_key is not None and key != self._last_key and (key[0] or key[2])
        self._last_key = key
        if fired and self.mode != "off":
            self._start_event(s)
        elif self._event_fh is not None:
            if t <= self._event_until:
                self._event_write(s)
            else:
                self._end_event()
        if self.mode == "normal" and t - self._last_periodic >= self.period_s:
            self._last_periodic = t
            self._periodic_write(s)
        elif self.mode != "normal":
            self.stats["skipped_disk"] += 1

    def _update_mode(self) -> None:
        try:
            free = self._free(self.dir if self.dir.exists() else self.dir.parent)
        except OSError:
            free = 0
        self.mode = ("normal" if free >= self.min_free
                     else "events_only" if free >= self.min_free // 4 else "off")
        if self.mode == "off" and self._event_fh is not None:
            self._end_event()

    def _line(self, s: dict[str, Any]) -> bytes:
        return (json.dumps({**s, "bb": {"mode": self.mode, **self.stats}}, ensure_ascii=False)
                + "\n").encode()

    def _periodic_write(self, s: dict[str, Any]) -> None:
        b = self._line(s)
        try:
            if self._fh is None or self._file_bytes + len(b) > self.max_file_bytes:
                self._rotate()
            self._fh.write(b)
            self._fh.flush()
            self._file_bytes += len(b)
            self.stats["written"] += 1
        except OSError:
            self.stats["write_errors"] += 1
            self._close_files()

    def _rotate(self) -> None:
        if self._fh is not None:
            self._fh.close()
        self.dir.mkdir(parents=True, exist_ok=True)
        self._file_seq += 1
        self._fh = open(self.dir / f"bb-{self._file_seq:06d}.jsonl", "wb")
        self._file_bytes = 0
        _prune(self.dir, "bb-", self.max_files)

    def _start_event(self, s: dict[str, Any]) -> None:
        self._end_event()
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._event_seq += 1
            name = f"event-{int(time.time())}-{self._event_seq:04d}.jsonl"
            self._event_fh = open(self.dir / name, "wb")
            self._event_bytes = 0
            _prune(self.dir, "event-", self.max_events)
            self.stats["events"] += 1
            for _, r in list(self._ring):                    # 出事前的那一段(已含本条)
                self._event_write(r)
            self._event_until = float(s.get("t_mono") or 0.0) + self.post_s
        except OSError:
            self.stats["write_errors"] += 1
            self._event_fh = None

    def _event_write(self, s: dict[str, Any]) -> None:
        if self._event_fh is None:
            return
        b = self._line(s)
        if self._event_bytes + len(b) > self.max_event_bytes:
            self._end_event()
            return
        try:
            self._event_fh.write(b)
            self._event_bytes += len(b)
        except OSError:
            self.stats["write_errors"] += 1
            self._end_event()

    def _end_event(self) -> None:
        fh, self._event_fh = self._event_fh, None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                self.stats["write_errors"] += 1

    def _close_files(self) -> None:
        self._end_event()
        fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass


def _prune(d: Path, prefix: str, keep: int) -> None:
    try:
        files = sorted(p for p in d.iterdir() if p.name.startswith(prefix))
        for p in files[:-keep] if keep > 0 else files:
            p.unlink(missing_ok=True)
    except OSError:
        pass


class RuntimeTap:
    """接运行时用:每拍 :meth:`tick`,读快照 + 塞队列;任何异常都吞掉(黑匣子不挡控制)。"""

    def __init__(self, box: BlackBox, store: Path) -> None:
        self.box, self.store = box, store
        self.errors = 0
        self._res_at = -float("inf")
        self._res: dict[str, Any] = {}

    def tick(self, rt: Any) -> None:
        try:
            s = snapshot(rt)
            now = time.monotonic()
            if now - self._res_at >= 5.0:              # 资源每 5 s 读一次就够
                self._res_at, self._res = now, _resources(self.store)
            s["res"] = self._res
            self.box.offer(s)
        except Exception:                               # noqa: BLE001 — 黑匣子不许带走这一拍
            self.errors += 1


def from_env(env: dict[str, str] | None = None) -> RuntimeTap | None:
    e = env if env is not None else os.environ
    if not enabled(e):
        return None
    d = Path(e.get("NEXWAR_BLACKBOX_DIR", str(DEFAULT_DIR)))
    return RuntimeTap(BlackBox(d), d)
