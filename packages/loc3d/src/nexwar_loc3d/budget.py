"""统一截止(P3D-A1 / A3):单调钟**绝对**截止 + 本机启动号。

- 同一台机器上的进程共享 ``CLOCK_MONOTONIC``;不同启动之间不可比 → 请求带 ``boot_id``
  (``/proc/sys/kernel/random/boot_id``),worker 核对不一样就拒;
- 不用墙钟:对时 / 跳钟不改变截止;
- 每一步(取采集、每个源、每个航向档、每个候选的精配、收尾核验、发结果前)都查 :meth:`Budget.check`;
  子进程等待用 :meth:`Budget.left_s` 封顶 —— 没有「补时下限」,清理宽限也不延长结果有效期。
"""
from __future__ import annotations

import time
from pathlib import Path

_BOOT: str | None = None


def boot_id() -> str:
    global _BOOT
    if _BOOT is None:
        try:
            _BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            _BOOT = "unknown-boot"
    return _BOOT


def now_ns() -> int:
    return time.monotonic_ns()


class Late(Exception):
    """过了截止:整条作废(不留任何可用位姿 / 种子 / 结论)。"""

    def __init__(self, stage: str) -> None:
        super().__init__(stage)
        self.stage = stage


class Budget:
    def __init__(self, deadline_ns: int) -> None:
        self.deadline_ns = int(deadline_ns)
        self.start_ns = now_ns()
        self.stage = ""

    @classmethod
    def relative(cls, seconds: float) -> Budget:
        return cls(now_ns() + int(seconds * 1e9))

    def left_s(self) -> float:
        return (self.deadline_ns - now_ns()) / 1e9

    def expired(self) -> bool:
        return now_ns() >= self.deadline_ns

    def check(self, stage: str) -> None:
        self.stage = stage
        if self.expired():
            raise Late(stage)

    def elapsed_s(self) -> float:
        return (now_ns() - self.start_ns) / 1e9
