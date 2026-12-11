"""3D-P0 第 4 轮 F:生产 / 基线记录 + 实际写回监控(R05 v3b 的 ``prod`` / ``base`` 输入)。默认关。

``NEXWAR_PROD_LOG=<文件>`` 打开;``NEXWAR_PROD_LOG_RUN`` 标这一轮是 ``prod``(影子开)还是 ``base``
(影子关)。每行一条 JSON:

- ``kind = "sample"``:``{t, session, map_digest, pose, permit, permit_id}``
  (v3b 的生产记录形状),状态变了马上记、没变每 :data:`SAMPLE_S` 秒记一次;
- ``kind = "event"``:提交 / 撤销等生产事件;
- ``kind = "write"``:**实际写回监控** —— 生产里会改定位 / 许可状态的入口(定位器的重定位、核对
  通过 / 没过、重新核对、仲裁器的切会话 / 收许可 / 撤销)每次被调用时看一眼调用栈:来自影子
  (``nexwar_agent/shadow3d.py``、``nexwar_loc3d``)的就记 ``from_shadow: true``。导出工具据此给
  v3b 的 ``writes``(测到的,不是写死的空数组);没开监控 → 导出 ``writes = null``(UNKNOWN)。

只写本地文件(有行数上限),写不进就关掉自己;不改任何生产行为。真实数据要在真机上录:本轮没有
→ BLOCKED。
"""
from __future__ import annotations

import functools
import json
import os
import sys
import threading
import time
from typing import Any

ENV = "NEXWAR_PROD_LOG"
ENV_RUN = "NEXWAR_PROD_LOG_RUN"
SAMPLE_S = 1.0
MAX_LINES = 2_000_000
#: 调用栈里出现这些文件 = 影子发起的写
SHADOW_MARKS = (os.sep + "nexwar_agent" + os.sep + "shadow3d.py", os.sep + "nexwar_loc3d" + os.sep)
#: 被监控的生产写入口(对象上的方法名)
ANCHOR_WRITES = ("relocalize", "confirm_verified", "verify_failed", "renew_absolute",
                 "confirm_found", "moved_unobserved", "reset")
ARBITER_WRITES = ("switch", "accept", "revoke", "withdraw")


class ProdLog:
    def __init__(self, path: str, run: str = "prod", *, clock: Any = time.monotonic,
                 max_lines: int = MAX_LINES) -> None:
        self.path, self.run, self._clock, self.max_lines = path, run, clock, max_lines
        self._n = 0
        self._lk = threading.Lock()
        self._fh: Any = open(path, "a", encoding="utf-8", buffering=1 << 14)
        self._last: tuple[Any, ...] | None = None
        self._last_t = -1e18
        self.monitored: list[str] = []
        self._write({"kind": "start", "run": run, "monitor": "pending"})

    def _write(self, row: dict[str, Any]) -> None:
        fh = self._fh
        if fh is None:
            return
        with self._lk:
            try:
                if self._n >= self.max_lines:
                    fh.write(json.dumps({"kind": "truncated"}) + "\n")
                    self.close()
                    return
                row.setdefault("t", round(self._clock(), 6))
                row.setdefault("run", self.run)
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                self._n += 1
            except (OSError, ValueError):
                self._fh = None

    def event(self, what: str, **kw: Any) -> None:
        self._write({"kind": "event", "event": what, **kw})

    def sample(self, *, session: Any, map_digest: Any, pose: Any, permit: bool,
               permit_id: Any) -> None:
        key = (session, map_digest, bool(permit))
        now = self._clock()
        if key == self._last and now - self._last_t < SAMPLE_S:
            return
        self._last, self._last_t = key, now
        self._write({"kind": "sample", "session": session, "map_digest": map_digest,
                     "pose": None if pose is None else [round(float(v), 4) for v in pose],
                     "permit": bool(permit), "permit_id": permit_id})

    # ------------------------------------------------ 实际写回监控
    def watch(self, obj: Any, names: tuple[str, ...], tag: str) -> None:
        """把 ``obj`` 上这些方法包一层:每次调用记一行(带「是不是影子发起的」)。原方法照常调。"""
        if obj is None:
            return
        for n in names:
            fn = getattr(obj, n, None)
            if not callable(fn) or getattr(fn, "_prod_log_watched", False):
                continue

            def make(f: Any, name: str) -> Any:
                @functools.wraps(f)
                def w(*a: Any, **k: Any) -> Any:
                    self._write({"kind": "write", "target": f"{tag}.{name}",
                                 "from_shadow": from_shadow()})
                    return f(*a, **k)
                w._prod_log_watched = True  # type: ignore[attr-defined]
                return w
            try:
                setattr(obj, n, make(fn, n))
                self.monitored.append(f"{tag}.{n}")
            except (AttributeError, TypeError):
                continue
        self._write({"kind": "monitor", "monitored": list(self.monitored)})

    def close(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass


def from_shadow(depth: int = 40) -> bool:
    f = sys._getframe(2)
    for _ in range(depth):
        if f is None:
            return False
        fn = f.f_code.co_filename
        if any(m in fn for m in SHADOW_MARKS):
            return True
        f = f.f_back
    return False


def from_env(env: dict[str, str] | None = None) -> ProdLog | None:
    env = os.environ if env is None else env
    p = env.get(ENV)
    if not p:
        return None
    try:
        return ProdLog(p, env.get(ENV_RUN) or "prod")
    except OSError:
        return None
