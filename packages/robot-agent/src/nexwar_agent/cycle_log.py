"""3D-P0 第 3 轮 P3D-C6:定位 / 控制周期记录(给 R05 v3b 的「影子开 / 关」对照用)。

默认关。``NEXWAR_CYCLE_LOG=<文件>`` 打开:每次定位更新(``loc``)、每拍代理控制(``ctl``)记一行
``{"loop", "t", "period_ms"}``(``t`` = 单调钟秒;``period_ms`` = 和上一次同一循环的间隔)。
只写本地文件(有上限::data:`MAX_LINES` 行后停写并记一行 ``truncated``),不改任何生产行为;
写不进就关掉自己。影子开 / 关两轮各录一份,交 RES 的 v3b 判读(``timing`` 输入)。
真实日志要在真机上录:本轮没有 → BLOCKED。

第 4 轮 F:循环**按来源分开命名**,不许拿代理自己的循环冒充定位后端 / 执行端的周期:

- ``loc_backend``:定位**后端**(Super-LIO)输出位姿的周期,``t`` = 后端报文头时间戳(后端自己的钟);
- ``exec``:执行端(运控)周期,``t`` = 运控回报的时间戳 —— 现有 HAL 没有这个回报,接口留着,
  没有数据就是 BLOCKED;
- ``agent_loc`` / ``agent_ctl``:代理自己的定位环 / 控制环(单调钟),只是代理侧的参考。

每行多一个 ``clock``:``source``(来源报文时间戳)/ ``agent_mono``(代理单调钟)。
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

ENV = "NEXWAR_CYCLE_LOG"
MAX_LINES = 2_000_000


class CycleLog:
    def __init__(self, path: str, *, clock: Any = time.monotonic, max_lines: int = MAX_LINES
                 ) -> None:
        self.path, self._clock, self.max_lines = path, clock, max_lines
        self._last: dict[str, float] = {}
        self._n = 0
        self._lk = threading.Lock()
        self._fh: Any = open(path, "a", encoding="utf-8", buffering=1 << 16)

    def tick(self, loop: str, t_src: float | None = None) -> None:
        fh = self._fh
        if fh is None:
            return
        t = self._clock() if t_src is None else float(t_src)
        with self._lk:
            last = self._last.get(loop)
            self._last[loop] = t
            if last is None:
                return
            try:
                if self._n >= self.max_lines:
                    fh.write(json.dumps({"loop": "_", "t": t, "truncated": True}) + "\n")
                    self.close()
                    return
                fh.write(json.dumps({"loop": loop, "t": round(t, 6),
                                     "period_ms": round((t - last) * 1000, 3),
                                     "clock": "agent_mono" if t_src is None else "source"})
                         + "\n")
                self._n += 1
            except (OSError, ValueError):
                self._fh = None

    def close(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass


_LOG: CycleLog | None = None
_INIT = False


def tick(loop: str, t_src: float | None = None) -> None:
    """全局钩子:没开就几乎零成本。``t_src`` = 来源报文自己的时间戳(秒);不给 = 代理单调钟。"""
    global _LOG, _INIT
    if not _INIT:
        _INIT = True
        p = os.environ.get(ENV)
        if p:
            try:
                _LOG = CycleLog(p)
            except OSError:
                _LOG = None
    if _LOG is not None:
        _LOG.tick(loop, t_src)


def reset_for_test() -> None:
    global _LOG, _INIT
    if _LOG is not None:
        _LOG.close()
    _LOG, _INIT = None, False
