"""SF4 致命故障锁存,落盘(开发阶段 4 指令)。

见过致命故障就锁上;故障消了也要人确认(``fault_ack``)才解。锁存写在 ``store_dir/fault_latch.json``,
所以「故障在重启期间消失」不能靠重启进程绕过人工确认。

**一律 fail closed**:

- 文件**不存在**(首次装、被删)→ 按锁着处理,要人确认一次(装机流程里点一次确认);
- 文件**坏了**(读不出、不是 JSON、字段不对)→ 锁着;
- **写不进去**:锁的时候写失败 → 内存里照样锁着(不签许可),并记下存储出错;解锁的时候写失败 →
  不解(确认被拒)。

**世代号** ``gen``:每次锁上新内容就加一。人确认时要带上他看到的世代号;对不上(确认的那一刻又
来了新故障、或者别人已经确认过)就拒,防止确认竞态把没看过的新故障一起放掉。

**先落盘再改内存**,写法同 ``homes.py``:临时文件、fsync、换名、fsync 目录。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILE_NAME = "fault_latch.json"
VERSION = 1
#: 文件不存在时怎么办:``latch`` = 锁着(生产,fail closed)。测试夹具改成 ``clean``,另有守卫测试
#: 核对源码里的值没被改掉(同磁盘隔离那套)。
MISSING_POLICY = "latch"
MISSING_WHY = "故障锁存文件不存在(首次安装或被删),确认一次当前没有致命故障后才签运动许可"


class FaultLatch:
    """落盘的致命故障锁存。``latched`` 为 None = 没锁。"""

    def __init__(self, path: Path, *, now_ms: Any) -> None:
        self.path = Path(path)
        self._now = now_ms
        self.latched: str | None = None
        self.gen = 0
        #: 最近一次落盘出错的原因(空 = 好);能力里报,站点看得到
        self.store_error = ""
        self.last_ack: dict[str, Any] | None = None
        self._load()

    # ------------------------------------------------------------ 读

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if MISSING_POLICY == "latch":
                self._lock_after_bad_load(MISSING_WHY)
            return
        except OSError as exc:
            self._lock_after_bad_load(f"故障锁存文件读不出({type(exc).__name__}: {exc})")
            return
        try:
            d = json.loads(raw)
            if not isinstance(d, dict) or d.get("version") != VERSION:
                raise ValueError("版本不对")
            latched, gen = d.get("latched"), d.get("gen")
            if latched is not None and not (isinstance(latched, str) and latched):
                raise ValueError("latched 要么 null 要么非空字符串")
            if isinstance(gen, bool) or not isinstance(gen, int) or gen < 0:
                raise ValueError("gen 要是非负整数")
            ack = d.get("last_ack")
            if ack is not None and not isinstance(ack, dict):
                raise ValueError("last_ack 要是对象")
        except ValueError as exc:
            self._lock_after_bad_load(f"故障锁存文件损坏({exc})")
            return
        self.latched, self.gen, self.last_ack = latched, gen, ack
        if latched is not None:
            log.warning("启动时故障锁存仍在(世代 %d):%s", gen, latched)

    def _lock_after_bad_load(self, why: str) -> None:
        log.warning("%s:按锁着处理", why)
        self.gen += 1
        self.latched = why
        self._write()                     # 写不进去也锁着(store_error 记下)

    # ------------------------------------------------------------ 写

    def _write(self) -> bool:
        d = {"version": VERSION, "latched": self.latched, "gen": self.gen,
             "updated_ms": self._now(), "last_ack": self.last_ack}
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            self.store_error = f"{type(exc).__name__}: {exc}"
            log.error("故障锁存落盘失败:%s", self.store_error)
            return False
        self.store_error = ""
        return True

    def latch(self, why: str) -> None:
        """锁上(内容变了才加世代、落盘)。落盘失败内存里照样锁着。"""
        if self.latched == why:
            return
        self.gen += 1
        self.latched = why
        log.warning("致命故障锁存(世代 %d):%s(消了也要人确认 fault_ack 才再签运动许可)",
                    self.gen, why)
        self._write()

    def ack(self, gen: int, *, by: str) -> str:
        """人确认,解锁。成功回空串;拒绝回原因(``stale_gen`` / ``store_failed``)。
        调用方先核过「此刻故障状态健康」。没锁也收(幂等)。"""
        if self.latched is None:
            return ""
        if gen != self.gen:
            return (f"stale_gen: 你确认的是世代 {gen},当前是 {self.gen}"
                    "(期间锁存变了),刷新后重看再确认")
        was, old_ack = self.latched, self.last_ack
        self.latched = None
        self.last_ack = {"at_ms": self._now(), "gen": gen, "by": by, "items": was}
        if not self._write():
            self.latched, self.last_ack = was, old_ack     # 落不了盘就不解
            return f"store_failed: 解除锁存写不进磁盘,不解({self.store_error})"
        log.warning("人确认致命故障已处理,解除锁存(世代 %d,%s):%s", gen, by, was)
        return ""
