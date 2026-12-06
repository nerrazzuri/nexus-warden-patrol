"""D67 逐条运动指令追踪(默认关,``NEXWAR_CMDTRACE=1`` 才开)。

每一条进统一运动出口(``_guard_velocity``)的速度命令,和每一次停车,得到一个 ``cmd_id``,记下因果链:

    任务号 / 目标号(路线)/ 许可代次(定位会话、许可序号)
      → 原始控制器输出(导航桥 :func:`note` 记的:Nav2 那条、收到时刻、来源 ctl/beh)
      → 守卫 / 限速(导航桥记的:各项上限、守卫判定;守卫拦了 → 这一拍零速)
      → 仲裁(受力锁、仲裁器、遥控故障闸、全狗限速:放行 / 拒 / 压)
      → SDK 发送(HAL 回的应用值 / 拒绝原因)
      → 能拿到的实际反馈(里程实测速度,**按时间关联**,不是执行证明)

规矩:

- **SDK 回执不等于物理执行**:``sdk`` 只记 HAL 回的应用值;``physical`` 只有里程反馈关联上才写,
  写的是「这段时间实测速度是多少」,不是「这条命令被执行了」;
- 我方没发非零速度、里程却在动 → 记 ``foreign_motion``(来源未知:厂家 App / 遥控器 / 外力 ——
  12-03 POC 有过两段厂家 App 移动,我方栈看不到);
- 停车(``hal.stop``)单独一条,带停车世代;
- 只记数字、原因码、截断的原因文字;**不记**遥控租约(只记有没有)、视频、人员、凭据;
- 不阻塞、不抛:内存环形缓冲有界;落盘走有界队列 + 写线程,满了丢、计数;写错计数不抛;
- 证据只在本机目录,**不外发**(要外发单独脱敏、审批)。
"""

from __future__ import annotations

import collections
import contextvars
import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ENV = "NEXWAR_CMDTRACE"
DEFAULT_DIR = Path("/var/lib/nexwar/cmdtrace")
#: 实测速度超过这么多算「在动」(m/s、rad/s)
MOVE_MPS, MOVE_RADPS = 0.08, 0.15
#: 我方最近这么久内没发过放行的非零速度、里程却在动 → 外来运动
FOREIGN_WINDOW_S = 1.0
#: 反馈关联:最近一条放行的非零命令之后这么久内的实测速度算它的
FEEDBACK_WINDOW_S = 0.6

#: 当前这一拍生产方(导航桥)记下的上游环节。同一个协程里 ``_send → set_velocity → gate`` 一路
#: 共享;gate 取走后清空。
_NOTES: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "nexwar_cmd_notes", default=None)
#: 有没有开着的追踪器(关着时 :func:`note` 什么都不做)
_ACTIVE = False


def enabled(env: dict[str, str] | None = None) -> bool:
    return (env if env is not None else os.environ).get(ENV, "") == "1"


def note(stage: str, **kv: Any) -> None:
    """生产方记一个上游环节(原始控制器、守卫、限速)。追踪器关着时什么都不做;不许抛。"""
    if not _ACTIVE:
        return
    try:
        d = _NOTES.get()
        if d is None:
            d = {}
            _NOTES.set(d)
        d[stage] = {k: _plain(v) for k, v in kv.items()}
    except Exception:                                   # noqa: BLE001 — 追踪不许挡控制
        pass


def take_notes() -> dict[str, Any]:
    d = _NOTES.get()
    if d:
        _NOTES.set(None)
        return d
    return {}


def _plain(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, str):
        return v[:160]
    if isinstance(v, float):
        return round(v, 4) if v == v and abs(v) != float("inf") else str(v)
    if isinstance(v, (tuple, list)):
        return [_plain(x) for x in v][:16]
    if isinstance(v, dict):
        return {str(k)[:40]: _plain(x) for k, x in list(v.items())[:16]}
    return str(v)[:160]


class CmdTrace:
    def __init__(self, directory: Path | None, *, ring: int = 4000, queue_max: int = 1024,
                 max_file_bytes: int = 4 * 2**20, max_files: int = 8,
                 mono: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 start: bool = True) -> None:
        self.dir = Path(directory) if directory is not None else None
        self.ring: collections.deque = collections.deque(maxlen=ring)
        self._mono, self._wall = mono, wall
        self._seq = 0
        self._q: queue.Queue = queue.Queue(maxsize=queue_max)
        self.max_file_bytes, self.max_files = max_file_bytes, max_files
        self._fh: Any = None
        self._fbytes = 0
        self._fseq = 0
        self.stats = {"records": 0, "dropped_full": 0, "write_errors": 0, "written": 0,
                      "foreign": 0, "feedback": 0}
        self._last_go: dict[str, Any] | None = None     # 最近一条放行的非零命令
        self._foreign_open = False
        self._thread: threading.Thread | None = None
        if start and self.dir is not None:
            self._thread = threading.Thread(target=self._run, name="cmdtrace", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------ 记录(控制线程:只进缓冲)

    def _new(self, kind: str, **kv: Any) -> dict[str, Any]:
        self._seq += 1
        r = {"cmd_id": self._seq, "kind": kind, "t_mono": round(self._mono(), 4),
             "t_wall": round(self._wall(), 3), **kv}
        return r

    def _emit(self, r: dict[str, Any]) -> None:
        self.stats["records"] += 1
        self.ring.append(r)
        if self.dir is None:
            return
        try:
            self._q.put_nowait(r)
        except queue.Full:
            self.stats["dropped_full"] += 1

    def begin(self, cmd: Any, ctx: dict[str, Any]) -> dict[str, Any]:
        """一条速度命令进出口:原始命令 + 上下文(任务、许可) + 生产方记的上游环节。"""
        r = self._new("velocity", origin=getattr(cmd, "origin", None) or "unknown",
                      seq=getattr(cmd, "seq", None), session=getattr(cmd, "session", None),
                      lease=getattr(cmd, "lease", None) is not None,
                      obs_age_ms=getattr(cmd, "obs_age_ms", None),
                      raw=[_plain(cmd.vx), _plain(cmd.vy), _plain(cmd.wz)],
                      ctx={k: _plain(v) for k, v in ctx.items()},
                      upstream=take_notes(), stages=[], sdk=None, physical=None)
        r["_t0"] = self._mono()
        return r

    @staticmethod
    def stage(r: dict[str, Any] | None, name: str, action: str, why: str = "",
              out: Any = None) -> None:
        if r is None:
            return
        s = {"stage": name, "action": action}
        if why:
            s["why"] = why[:160]
        if out is not None:
            s["out"] = _plain(out)
        r["stages"].append(s)

    def end(self, r: dict[str, Any] | None, sent: Any, result: Any) -> None:
        if r is None:
            return
        try:
            r["latency_ms"] = round((self._mono() - r.pop("_t0", self._mono())) * 1000, 2)
            if sent is not None:
                r["sent"] = [_plain(sent.vx), _plain(sent.vy), _plain(sent.wz)]
            if result is not None:
                r["sdk"] = {"applied_vx": _plain(getattr(result, "applied_vx", None)),
                            "applied_wz": _plain(getattr(result, "applied_wz", None)),
                            "clamped": getattr(result, "clamped", None),
                            "rejected": getattr(result, "rejected", None),
                            "reason": _plain(getattr(result, "reason", "") or "")}
            go = (result is not None and not getattr(result, "rejected", True) and sent is not None
                  and (abs(sent.vx) > 1e-6 or abs(sent.vy) > 1e-6 or abs(sent.wz) > 1e-6))
            r["go"] = bool(go)
            if go:
                self._last_go = r
            self._emit(r)
        except Exception:                                # noqa: BLE001
            self.stats["write_errors"] += 1

    def stop(self, why: str, ctx: dict[str, Any], *, ok: bool, err: str = "") -> None:
        r = self._new("stop", why=why[:160], ctx={k: _plain(v) for k, v in ctx.items()},
                      sdk={"ok": ok, "err": err[:160]}, upstream=take_notes())
        self._emit(r)

    def feedback(self, vx: float, wz: float, stamp_ms: int | None) -> None:
        """里程实测速度。最近一条放行的非零命令还在窗口里 → 关联到它(``physical``);我方没在发、
        却在动 → ``foreign_motion``(开始记一条,停了再记一条结束)。"""
        now = self._mono()
        moving = abs(vx) > MOVE_MPS or abs(wz) > MOVE_RADPS
        g = self._last_go
        recent = g is not None and now - g["t_mono"] <= FOREIGN_WINDOW_S
        if g is not None and now - g["t_mono"] <= FEEDBACK_WINDOW_S:
            obs = g.get("physical") or {"n": 0, "max_vx": 0.0, "max_wz": 0.0,
                                        "basis": "里程实测速度按时间关联,不是执行证明"}
            obs["n"] += 1
            obs["max_vx"] = round(max(obs["max_vx"], abs(vx)), 3)
            obs["max_wz"] = round(max(obs["max_wz"], abs(wz)), 3)
            obs["last_lag_ms"] = round((now - g["t_mono"]) * 1000, 1)
            g["physical"] = obs
            self.stats["feedback"] += 1
        if moving and not recent and not self._foreign_open:
            self._foreign_open = True
            self.stats["foreign"] += 1
            self._emit(self._new("foreign_motion", phase="start", vx=_plain(vx), wz=_plain(wz),
                                 odom_stamp_ms=stamp_ms,
                                 source="unknown(厂家 App / 遥控器 / 外力;我方没发非零速度)"))
        elif self._foreign_open and (not moving or recent):
            self._foreign_open = False
            self._emit(self._new("foreign_motion", phase="end", vx=_plain(vx), wz=_plain(wz),
                                 odom_stamp_ms=stamp_ms))

    # ------------------------------------------------------------ 查(测试、取证)

    def chain(self, cmd_id: int) -> dict[str, Any] | None:
        for r in self.ring:
            if r["cmd_id"] == cmd_id:
                return r
        return None

    # ------------------------------------------------------------ 写线程

    def _run(self) -> None:
        while True:
            r = self._q.get()
            if r is None:
                return
            try:
                self._write(r)
            except Exception:                            # noqa: BLE001 — 写线程不许死
                self.stats["write_errors"] += 1

    def _write(self, r: dict[str, Any]) -> None:
        b = (json.dumps(r, ensure_ascii=False) + "\n").encode()
        try:
            if self._fh is None or self._fbytes + len(b) > self.max_file_bytes:
                self._rotate()
            self._fh.write(b)
            self._fh.flush()
            self._fbytes += len(b)
            self.stats["written"] += 1
        except OSError:
            self.stats["write_errors"] += 1
            fh, self._fh = self._fh, None
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass

    def _rotate(self) -> None:
        if self._fh is not None:
            self._fh.close()
        assert self.dir is not None
        self.dir.mkdir(parents=True, exist_ok=True)
        self._fseq += 1
        self._fh = open(self.dir / f"trace-{int(self._wall())}-{self._fseq:04d}.jsonl", "wb")
        self._fbytes = 0
        try:
            files = sorted(p for p in self.dir.iterdir() if p.name.startswith("trace-"))
            for p in files[:-self.max_files]:
                p.unlink(missing_ok=True)
        except OSError:
            pass

    def close(self, timeout_s: float = 1.0) -> None:
        global _ACTIVE
        _ACTIVE = False
        if self._thread is not None:
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass
            self._thread.join(timeout_s)
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


def activate(t: CmdTrace | None) -> CmdTrace | None:
    global _ACTIVE
    _ACTIVE = t is not None
    return t


def from_env(env: dict[str, str] | None = None) -> CmdTrace | None:
    e = env if env is not None else os.environ
    if not enabled(e):
        return None
    return activate(CmdTrace(Path(e.get("NEXWAR_CMDTRACE_DIR", str(DEFAULT_DIR)))))
