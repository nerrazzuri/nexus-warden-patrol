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

DEV-42 反例审查补的两条:

- 文件不存在 / 坏了重新锁时,世代号**不从 1 数**:取一个 2^31 以上的随机起点。不然丢文件以前
  (或者重启以前)发出、还没送到的确认带着小世代号,正好撞上「文件不存在」那次锁存,没人看过就解了;
- 同一条故障**消了又来**(新的一次发生)也加世代(:meth:`latch` 的 ``new_occurrence``):操作员看到的是
  上一次,中间又发生过一次,他的确认不该把这一次也放掉。

D51(第 5 阶段)补的**启动证明**(反例 R3 / R8):

- 文件第 2 版多两样:``instance``(写它的那个进程的实例号,每次启动随机 128 位)和 ``state``
  (``running`` = 那个进程在跑;``clean_stop`` = 它正常退出时写的最后一笔,带着它内存里的锁存);
- 启动时只有读到 **上一个进程的 ``clean_stop`` 且没锁** 才算没锁;读到 ``running``(崩溃、掉电、
  被杀、或者正常退出时写不进去)→ 证明不了上一个进程期间的锁存都落了盘 → 锁着,要人确认
  (:data:`ABNORMAL_WHY`)。第 1 版文件(没有这个记录)同样处理;
- 启动后**先**把 ``running`` + 本进程实例号落盘(:meth:`_arm`)。这一笔写不进去 → 锁着
  (:data:`STORE_WHY`):这个进程里后面的锁存也落不了盘,下一次启动就证明不了;
- 运行中**任何一笔**落盘失败都锁上(原来没锁的话,内容 :data:`STORE_WHY`),许可当拍撤销;解锁要
  一笔成功的落盘,所以确认本身就证明存储好了;
- 解锁、锁存都绑定 ``(instance, gen)``:同一进程里 ``gen`` 只增不减(可证明不撞);跨进程靠实例号
  不同(128 位随机,是概率保证,不是绝对),而且重启本身就会让旧确认对不上世代(重启 = 锁存)。

这套证明依赖 fsync 的语义(fsync 返回成功 = 已经落到介质)。存储设备谎报 fsync、写成功之后介质
坏掉,**软件证明不了**,是硬件残留(掉电台架另批)。
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FILE_NAME = "fault_latch.json"
VERSION = 2
#: 文件不存在时怎么办:``latch`` = 锁着(生产,fail closed)。测试夹具改成 ``clean``,另有守卫测试
#: 核对源码里的值没被改掉(同磁盘隔离那套)。
MISSING_POLICY = "latch"
MISSING_WHY = "故障锁存文件不存在(首次安装或被删),确认一次当前没有致命故障后才签运动许可"
#: 文件不存在 / 坏了重新锁时世代号的随机起点(见模块说明)
BAD_LOAD_GEN_BASE = 1 << 31
ABNORMAL_WHY = ("上次代理没有留下正常退出记录(崩溃、掉电、被杀,或者退出时写不进磁盘):"
                "证明不了期间的故障锁存都落了盘,确认一次当前没有致命故障后才签运动许可")
OLD_FORMAT_WHY = "故障锁存文件是旧格式(没有正常退出记录),确认一次当前没有致命故障后才签运动许可"
STORE_WHY = "故障锁存写不进磁盘:重启后可能丢失锁存,存储恢复并经人确认后才签运动许可"
STATES = ("running", "clean_stop")
#: D64 / R8b:读到的是正常退出记录,但本机证明不了「那之后没有别的进程跑过、锁过又没写进盘」
#: (整个进程期间存储都坏的那一种)。``snapshot`` 机型起来先锁成这个,等站点按它的启动账证明连续
#: (:meth:`FaultLatch.prove_continuity`),或人确认一次。站点离线 = 一直锁着(fail closed)。
CONTINUITY_WHY = ("上次正常退出之后有没有别的代理进程跑过(锁过故障又没写进磁盘),本机证明不了:"
                  "等站点按启动记录证明连续,或人确认一次后才签运动许可")
#: 上一个进程退出时还在「连续性待证」(没人证明过就退了)
PREV_UNPROVEN_WHY = ("上一次启动的连续性到退出都没证明过(站点没证明、也没人确认):"
                     "确认一次后才签运动许可")
#: 站点的启动记录说不连续(中间有别的进程、站点没有上次的记录……)
DISCONTINUITY_WHY = "站点的启动记录跟本机对不上(上次正常退出之后还有别的进程跑过,或站点没有记录)"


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
        #: 本进程的实例号(每次启动随机,128 位);确认要带上
        self.instance = secrets.token_hex(16)
        #: 文件里记的上一个进程(诊断用)
        self.prev_instance = ""
        self.prev_state = ""
        #: 本进程的 ``running`` 记录落了盘没有(没有 = 锁着,见模块说明)
        self.armed = False
        self._closed = False
        self._load()
        self._arm()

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
            if isinstance(d, dict) and d.get("version") == 1:
                old = True                # 字段照下面同样校验;能读的话锁存内容照用
            elif not isinstance(d, dict) or d.get("version") != VERSION:
                raise ValueError("版本不对")
            else:
                old = False
                inst, st = d.get("instance"), d.get("state")
                if not (isinstance(inst, str) and inst) or st not in STATES:
                    raise ValueError("instance / state 不对")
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
        if latched == CONTINUITY_WHY:
            # D64:上一个进程的连续性到它退出都没证明 —— 站点只证明「本进程起来时」的那一笔,
            # 链上更早的这一环证明不了了,要人确认
            self.latch(PREV_UNPROVEN_WHY if d.get("state") == "clean_stop" else ABNORMAL_WHY)
            return
        if latched is not None:
            log.warning("启动时故障锁存仍在(世代 %d):%s", gen, latched)
            return
        if old:
            self.latch(OLD_FORMAT_WHY)
            return
        self.prev_instance, self.prev_state = d["instance"], d["state"]
        if d["state"] != "clean_stop":
            log.warning("上一个代理进程 %s 没有正常退出记录(state=%s)", d["instance"], d["state"])
            self.latch(ABNORMAL_WHY)

    def _lock_after_bad_load(self, why: str) -> None:
        log.warning("%s:按锁着处理", why)
        # 世代不从 1 数(见模块说明):丢文件前后的确认撞不上
        self.gen = max(self.gen + 1, BAD_LOAD_GEN_BASE + secrets.randbelow(BAD_LOAD_GEN_BASE))
        self.latched = why
        self._write()                     # 写不进去也锁着(store_error 记下)

    # ------------------------------------------------------------ 写

    def _arm(self) -> None:
        """本进程起来:先把 ``running`` 落盘。写不进去就锁着(:data:`STORE_WHY`)。"""
        self.armed = self._write()

    def _write(self, state: str = "running") -> bool:
        """整份落盘。失败 → 记下原因,**原来没锁就锁上**(:data:`STORE_WHY`,只在内存里 ——
        反正写不进去),返回 False。"""
        d = {"version": VERSION, "latched": self.latched, "gen": self.gen,
             "instance": self.instance, "state": state,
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
            if self.latched is None:
                self.gen += 1
                self.latched = STORE_WHY
            return False
        self.store_error = ""
        return True

    def close(self) -> bool:
        """正常退出的最后一笔:``clean_stop`` + 内存里的锁存。写不进去 → 文件留在 ``running``,
        下次启动按异常退出锁着(fail closed)。只写一次。"""
        if self._closed:
            return True
        self._closed = True
        return self._write("clean_stop")

    def latch(self, why: str, *, new_occurrence: bool = False) -> None:
        """锁上(内容变了、或者是新的一次发生才加世代、落盘)。落盘失败内存里照样锁着。"""
        if self.latched == why and not new_occurrence:
            return
        self.gen += 1
        self.latched = why
        log.warning("致命故障锁存(世代 %d):%s(消了也要人确认 fault_ack 才再签运动许可)",
                    self.gen, why)
        self._write()

    def prove_continuity(self, prev: str, gen: int, *, by: str = "site_continuity") -> str:
        """D64:站点按启动记录证明「上一次正常退出的就是 ``prev``、之后没有别的进程」→ 解开
        :data:`CONTINUITY_WHY`(只解这一种;别的锁存照旧要人确认)。成功回空串,否则回原因。
        跟人确认一样:解锁要落盘,落不了不解。"""
        if self._closed:
            return "closed: 代理在退出"
        if self.latched != CONTINUITY_WHY:
            return "not_pending: 现在锁着的不是「连续性待证」(要人确认)"
        if self.prev_state != "clean_stop" or not prev or prev != self.prev_instance:
            return "prev_mismatch: 站点证明的不是本机记录里的上一个进程"
        if gen != self.gen:
            return f"stale_gen: 证明的是世代 {gen},当前是 {self.gen}"
        was, old_ack = self.latched, self.last_ack
        self.latched = None
        self.last_ack = {"at_ms": self._now(), "gen": gen, "by": by, "items": was}
        if not self._write():
            self.latched, self.last_ack = was, old_ack
            return f"store_failed: 解除锁存写不进磁盘,不解({self.store_error})"
        log.warning("站点证明启动连续(上一个进程 %s),解除「连续性待证」", prev)
        return ""

    def ack(self, gen: int, *, by: str, instance: str | None = None) -> str:
        """人确认,解锁。成功回空串;拒绝回原因(``stale_instance`` / ``stale_gen`` /
        ``store_failed`` / ``closed``)。调用方先核过「此刻故障状态健康」。没锁也收(幂等)。

        ``instance`` 是确认人看到的那份能力里的实例号(``None`` = 老调用方,不核;运行时要求带上)。"""
        if self._closed:
            return "closed: 代理在退出,不收确认"
        if self.latched is None:
            return ""
        if instance is not None and instance != self.instance:
            return ("stale_instance: 你确认的是代理上一次启动时的锁存(机器人重启过),"
                    "刷新后重看再确认")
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
