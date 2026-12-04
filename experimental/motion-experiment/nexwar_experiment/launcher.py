"""受控运动实验启动器(Phase 6;**只给开发机和仿真用**)。

评审:「批准现在编写实验启动器……批准开发不等于批准实际启动机器人进行自主运动实验」。所以:

- 只认 ``--hal sim``;别的一律拒,退出码 :data:`EXIT_REFUSED`。**没有**「真机」开关、环境变量或配置
  能放开 —— 真机启动要先过用户批准,再改这里的判据并过评审。
- 测试单(JSON)先校验:编号、阶梯级别、现场负责人(角色/工号,不写姓名)、上限(不过
  :data:`permit.HARD_CEILING`)、监督时长、目的。坏的测试单不起。
- 起代理(``nexwar_agent.main.build``)之后、``start`` 之前装实验许可(:func:`permit.install`)。
- 急停、独立停车保护、累计距离按仿真机器人现取;拿不到一律当不正常(实验许可就不签)。
- 实验结束(到时长、到距离、监督过期、Ctrl-C)→ 停代理、写记录(``runs/experiments/<编号>/``):
  测试单、开始/结束时刻、结束原因、累计距离、仲裁拒绝次数。

用法::

    PYTHONPATH=…:experimental/motion-experiment \\
      python -m nexwar_experiment.launcher --card card.json -- --transport memory:// --hal sim …
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from nexwar_experiment.permit import ExperimentLimits, Supervision, install

#: 测试单不对、要求真机:不起。
EXIT_REFUSED = 2
#: 允许的阶梯级别(Phase 6 现场阶梯;仿真只到受控自主实验那一级的仿真演练)。
LADDER = ("sim-L5",)
#: 监督时长上限(秒):测试单写多了也按这个(跟硬上限的持续时间一样)。
MAX_SUPERVISION_S = 900.0
#: 实验记录放哪(相对仓库根)。
RUNS_DIR = Path("runs") / "experiments"


class Refused(Exception):
    """不起(原因给人看)。"""


@dataclass(frozen=True)
class TestCard:
    id: str
    ladder: str
    supervisor: str
    purpose: str
    limits: ExperimentLimits
    supervision_s: float

    @classmethod
    def parse(cls, d: Any) -> TestCard:
        if not isinstance(d, dict) or d.get("version") != 1:
            raise Refused("测试单:不认识的格式(version 要是 1)")
        for k in ("id", "ladder", "supervisor", "purpose"):
            if not isinstance(d.get(k), str) or not d[k].strip():
                raise Refused(f"测试单:{k} 要非空字符串")
        if not all(c.isalnum() or c in "-_." for c in d["id"]) or d["id"].startswith("."):
            raise Refused("测试单:id 只能用字母、数字、-_.")
        if d["ladder"] not in LADDER:
            raise Refused(f"测试单:阶梯级别 {d['ladder']!r} 不在 {LADDER} 里(真机级别未批准)")
        if d.get("target") != "sim":
            raise Refused("测试单:target 要是 sim(真机启动未批准)")
        lim = d.get("limits")
        if not isinstance(lim, dict):
            raise Refused("测试单:缺 limits")
        try:
            limits = ExperimentLimits(**{k: lim[k] for k in (
                "max_speed_mps", "max_yaw_rate_rps", "max_distance_m", "max_duration_s")})
        except KeyError as e:
            raise Refused(f"测试单:limits 缺 {e.args[0]}") from None
        except (TypeError, ValueError) as e:
            raise Refused(f"测试单:{e}") from None
        sv = d.get("supervision_s")
        if not (isinstance(sv, (int, float)) and not isinstance(sv, bool)
                and math.isfinite(sv) and 0 < sv <= MAX_SUPERVISION_S):
            raise Refused(f"测试单:supervision_s 要在 (0, {MAX_SUPERVISION_S:g}] 秒")
        return cls(id=d["id"], ladder=d["ladder"], supervisor=d["supervisor"].strip(),
                   purpose=d["purpose"].strip(), limits=limits, supervision_s=float(sv))


def require_sim(args: argparse.Namespace, hal: Any = None) -> None:
    """只认仿真:参数是 ``--hal sim``,装出来的 HAL 也确实是仿真机器人。"""
    if getattr(args, "hal", None) != "sim":
        raise Refused(f"只认 --hal sim(给的是 {getattr(args, 'hal', None)!r}):真机启动未批准")
    if hal is not None and not type(hal).__module__.startswith("nexwar_adapter_sim"):
        raise Refused(f"装出来的 HAL 不是仿真机器人({type(hal).__module__}):不起")


class Odometer:
    """按仿真机器人的位置累计走过的路(拿不到位置 → ``inf``,实验许可按到上限处理)。"""

    def __init__(self, hal: Any) -> None:
        self.hal = hal
        self.total = 0.0
        self._last: tuple[float, float] | None = None

    def __call__(self) -> float:
        x, y = getattr(self.hal, "x", None), getattr(self.hal, "y", None)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (x, y)):
            return math.inf
        if self._last is not None:
            self.total += math.hypot(x - self._last[0], y - self._last[1])
        self._last = (float(x), float(y))
        return self.total


def sim_estop_ok(hal: Any) -> Callable[[], str]:
    def ok() -> str:
        e = getattr(hal, "_estop", None)
        if not isinstance(e, bool):
            return "读不到仿真急停状态"
        return "急停按着" if e else ""
    return ok


def sim_stop_guard_ok(hal: Any) -> Callable[[], str]:
    """仿真机器人自己按命令有效期停(``stop_latency_s``);读不到就当不在。"""
    def ok() -> str:
        lat = getattr(hal, "_stop_latency_s", None)
        if not isinstance(lat, (int, float)) or not math.isfinite(lat) or lat < 0:
            return "读不到仿真的停车保护"
        return ""
    return ok


def arm(rt: Any, hal: Any, card: TestCard, monotonic: Callable[[], float]) -> Odometer:
    """在**还没 start** 的运行时上装实验许可。"""
    odo = Odometer(hal)
    sup = Supervision(card.supervisor, monotonic() + card.supervision_s, note=card.id)
    install(rt, card.limits, sup, estop_ok=sim_estop_ok(hal), stop_guard_ok=sim_stop_guard_ok(hal),
            distance_m=odo, monotonic=monotonic)
    return odo


def write_record(root: Path, card: TestCard, rec: dict[str, Any]) -> Path:
    out = root / RUNS_DIR / card.id
    out.mkdir(parents=True, exist_ok=True)
    body = {"card": {**asdict(card), "limits": asdict(card.limits)}, **rec}
    p = out / "record.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return p


def main(argv: Sequence[str] | None = None, *, root: Path | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in argv:
        i = argv.index("--")
        mine, agent_argv = argv[:i], argv[i + 1:]
    else:
        mine, agent_argv = argv, []
    p = argparse.ArgumentParser(prog="nexwar_experiment.launcher",
                                description="受控运动实验启动器(只认仿真)")
    p.add_argument("--card", type=Path, required=True, help="测试单 JSON")
    ns = p.parse_args(mine)
    from nexwar_agent import main as agent_main
    try:
        try:
            card = TestCard.parse(json.loads(ns.card.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            raise Refused(f"测试单读不了:{e}") from None
        if "--hal" not in agent_argv or agent_argv[agent_argv.index("--hal") + 1:][:1] != ["sim"]:
            raise Refused("代理参数要明写 --hal sim(真机启动未批准)")
        try:
            args = agent_main.parse_args(agent_argv)
        except SystemExit:
            raise Refused("代理参数不对(见上面 argparse 的提示)") from None
        require_sim(args)
        assembled = agent_main.build(args)
        require_sim(args, assembled.hal)
    except Refused as e:
        print(f"实验启动器:不起 —— {e}", file=sys.stderr, flush=True)
        return EXIT_REFUSED
    mono = time.monotonic
    try:
        odo = arm(assembled.runtime, assembled.hal, card, mono)
    except Exception as e:  # noqa: BLE001 - 装不上就不起,代理收干净
        assembled.stop()
        print(f"实验启动器:实验许可装不上,不起 —— {e}", file=sys.stderr, flush=True)
        return EXIT_REFUSED
    t0, wall0 = mono(), time.time()
    stop: list[str] = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append("SIGTERM"))
    why = ""
    try:
        assembled.start()
        print(f"实验 {card.id} 起来了(仿真):上限 {card.limits}", flush=True)
        while not stop:
            time.sleep(0.5)
            why = assembled.runtime.arbiter.experiment_why()
            if why:
                break
    except KeyboardInterrupt:
        stop.append("Ctrl-C")
    finally:
        assembled.stop()
        rec = {"started_wall": wall0, "duration_s": mono() - t0,
               "ended_because": why or (stop[0] if stop else "未知"),
               "distance_m": odo.total,
               "rejected": int(getattr(assembled.runtime.arbiter, "rejected", 0))}
        out = write_record(root or Path.cwd(), card, rec)
        print(f"实验 {card.id} 结束:{rec['ended_because']};记录 {out}", flush=True)
    return 0


if __name__ == "__main__":    # pragma: no cover - 入口
    sys.exit(main())
