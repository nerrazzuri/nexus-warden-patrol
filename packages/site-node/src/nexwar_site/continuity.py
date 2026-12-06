"""D64 / R8b:站点的机器人启动记录(外部持久记录),给「连续性待证」出证明。

背景(D51 残留 R8b):代理整个进程期间磁盘都写不进(连 ``running`` 都没落盘),下次启动读到的是
**再上一个**进程的 ``clean_stop``,中间那个进程见过的故障锁存丢了。本机自己证明不了。

站点做外部记录:

- 每一拍看每台机器人能力 ``fault_ack``:第一次见到的实例号**先落库**(带站点顺序号),并镜像它报的
  锁存(锁没锁、世代、内容)—— 本机写不进盘、但连得上站点的进程,锁存内容在站点留着;
- 机器人报 ``continuity: true``(``snapshot`` 机型从正常退出记录起来、锁成「连续性待证」)时,站点按
  记录核:本机说的上一个进程 ``prev`` 站点见过、站点最后看到它时没锁、``prev`` 之后到这一次之间
  **站点没见过别的实例** → 发 ``fault_continuity`` ``ok: true``;否则 ``ok: false`` + 原因(机器人改锁
  成「不连续」,要人确认)。每个实例只答一次(发出去才算答过)。

**证明不了的**(如实):一个进程既写不进本机磁盘、又从没连上过站点 —— 谁都不知道它跑过。站点
离线时机器人一直锁着(fail closed),人可以照常确认。"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

#: 每台机器人最多留这么多条启动记录(最旧的删;删掉的那些不再用来证明 —— 查不到 prev 就答不连续)
KEEP_PER_ROBOT = 200


class ContinuityLedger:
    def __init__(self, db: Any, dispatcher: Any, *, now_ms: Callable[[], int]) -> None:
        self.db = db
        self.d = dispatcher
        self._now = now_ms
        self._answered: set[tuple[str, str]] = set()
        self._mirror: dict[tuple[str, str], tuple[Any, ...]] = {}

    # ------------------------------------------------------------ 记录

    def record(self, rid: str, inst: str, latched: bool, gen: Any, items: str) -> None:
        """第一次见到的实例落库;锁存变了更新镜像。"""
        key = (rid, inst)
        m = (bool(latched), gen if isinstance(gen, int) and not isinstance(gen, bool) else None,
             str(items or "")[:500])
        if self._mirror.get(key) == m:
            return
        now = self._now()
        with self.db.tx() as c:
            row = c.execute("SELECT seq FROM robot_instances WHERE robot_id=? AND instance=?",
                            (rid, inst)).fetchone()
            if row is None:
                c.execute("INSERT INTO robot_instances(robot_id, instance, first_ms, last_ms,"
                          " latched, gen, items) VALUES(?,?,?,?,?,?,?)",
                          (rid, inst, now, now, int(m[0]), m[1], m[2]))
                c.execute("DELETE FROM robot_instances WHERE robot_id=? AND seq NOT IN (SELECT seq"
                          " FROM robot_instances WHERE robot_id=? ORDER BY seq DESC LIMIT ?)",
                          (rid, rid, KEEP_PER_ROBOT))
            else:
                c.execute("UPDATE robot_instances SET last_ms=?, latched=?, gen=?, items=?"
                          " WHERE robot_id=? AND instance=?", (now, int(m[0]), m[1], m[2], rid,
                                                               inst))
        self._mirror[key] = m

    def verdict(self, rid: str, inst: str, prev: Any) -> tuple[bool, str]:
        """``(连续, 原因)``。``inst`` 要已经落库。"""
        if not isinstance(prev, str) or not prev:
            return False, "机器人没报上一个进程"
        with self.db.tx() as c:
            p = c.execute("SELECT seq, latched FROM robot_instances"
                          " WHERE robot_id=? AND instance=?", (rid, prev)).fetchone()
            me = c.execute("SELECT seq FROM robot_instances WHERE robot_id=? AND instance=?",
                           (rid, inst)).fetchone()
            if p is None:
                return False, (f"站点没有上一个进程 {prev[:8]} 的启动记录"
                               "(站点换过库、或它没连上过站点)")
            if me is None:
                return False, "站点还没记下这一次启动"
            mid = c.execute("SELECT instance, latched FROM robot_instances WHERE robot_id=? AND"
                            " seq>? AND seq<? ORDER BY seq", (rid, p[0], me[0])).fetchall()
        if mid:
            locked = [r[0][:8] for r in mid if r[1]]
            return False, (f"上一个正常退出的进程 {prev[:8]} 之后站点还见过 {len(mid)} 个进程"
                           + (f"(其中 {', '.join(locked)} 锁着)" if locked else ""))
        if p[1]:
            return False, f"站点最后看到上一个进程 {prev[:8]} 时它是锁着的"
        return True, ""

    # ------------------------------------------------------------ 每拍

    async def tick(self) -> None:
        for rid, c in list(getattr(self.d, "clients", {}).items()):
            caps = getattr(c, "capabilities", None)
            fa = caps.tasks.get("fault_ack") if caps is not None else None
            if not isinstance(fa, dict):
                continue
            inst = fa.get("instance")
            if not isinstance(inst, str) or not inst:
                continue
            try:
                self.record(rid, inst, bool(fa.get("latched")), fa.get("gen"),
                            str(fa.get("items") or ""))
            except Exception:
                log.exception("%s 的启动记录写不进库:这一次不出连续性证明", rid)
                continue
            if fa.get("continuity") is not True or (rid, inst) in self._answered \
                    or "fault_continuity" not in caps.tasks:
                continue
            ok, why = self.verdict(rid, inst, fa.get("prev"))
            gen = fa.get("gen")
            try:
                await self.d.map_command(rid, "fault_continuity",
                                         {"instance": inst, "prev": str(fa.get("prev") or ""),
                                          "gen": gen if isinstance(gen, int) else -1,
                                          "ok": ok, "why": why[:200]},
                                         issued_by="site:continuity")
            except Exception as exc:                     # noqa: BLE001 - 下一拍再发
                log.warning("%s 的连续性证明没发出去:%s", rid, exc)
                continue
            self._answered.add((rid, inst))
            log.warning("%s 启动连续性:%s %s", rid, "连续" if ok else "不连续", why)
