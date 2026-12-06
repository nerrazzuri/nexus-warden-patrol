"""D54 三维定位**影子**接口(开发第 5 阶段,隔离原型分支 ``d54-3d-shadow-proto``)。

研究线的三维候选(U3 等)要在**同一批录包、同一地图版本**下进完整链路做离线对照,但**不改变任何
生产判定**。这里只做「旁听 + 记录」:

- 生产独立核对(:mod:`nexwar_agent.prior_verify`)每核完一次,运行时把**这一次的快照**(候选位姿、
  地图、会话、源端身份、生产结论)交给 :meth:`Shadow3D.offer`。快照是冻结的、复制过的值,影子拿不到
  定位源、仲裁器、许可、任务的任何引用;
- 影子在后台按 :class:`ShadowProvider` 算一次(研究结果文件、接口桩;真实 U3 等研究交接),结果和
  生产结论一起写一行 JSONL,**不回写任何东西**;
- 默认关(:data:`ENV_ON` 不是 ``1`` 就不装);有界队列(满了丢最旧的、记数)、每次有超时、可取消、
  换图时丢掉旧图的待算项、出错只记日志 —— 影子坏了生产照常。

**不是**生产三维定位:不写位姿、不提交候选、不碰锚预算、控制权、任务、许可、命令。U3 阈值不进这里
(提供者自己的结论原样记下,标「研究」)。回滚 = 不设环境变量(或删掉这个模块和运行时里那 3 行)。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

#: 开关:环境变量为 ``1`` 才装(默认关)
ENV_ON = "NEXWAR_SHADOW3D"
#: 提供者:``file:<结果 JSONL 路径>`` 或 ``stub``(只记生产这一侧)
ENV_PROVIDER = "NEXWAR_SHADOW3D_PROVIDER"
#: 记录目录(默认运行目录下 ``shadow3d/``)
ENV_DIR = "NEXWAR_SHADOW3D_DIR"
#: 队列上限(满了丢最旧的)
QUEUE_MAX = 4
#: 每次算的上限(秒)
EVAL_TIMEOUT_S = 30.0
#: 一个记录文件最大(字节),满了换下一个;最多留这么多个
LOG_MAX_BYTES = 20 * 1024 * 1024
LOG_KEEP = 5
#: 地图清单里算哈希的文件(按名;不在就记缺)
MANIFEST_FILES = ("superlio_map.pcd", "floor.pgm", "floor.yaml", "frames.json", "build.json")


@dataclass(frozen=True)
class ShadowQuery:
    """一次生产核对的冻结快照。全是值(元组、字符串、数),没有任何对象引用。"""
    qid: str
    wall_ms: int
    mono_s: float
    map_ref: tuple[str, str] | None
    map_dir: str
    loc_session: int | None
    src_epoch: str | None
    src_seq: int | None
    candidate: tuple[float, float, float]
    candidate_gen: int
    #: 生产这一侧
    prod_verify_ok: bool
    prod_verify_why: str
    prod_ambiguous: bool
    prod_detail_json: str              # 生产 Verification.detail 的 JSON(复制,不是引用)
    prod_committed: bool               # 最终生产判定:这次核对之后候选提交了没有
    prod_verify_s: float
    icp_quality: float | None          # 定位器报的 MapFit(3D 打分)


@dataclass(frozen=True)
class ShadowCandidate:
    x: float
    y: float
    yaw: float
    score: float
    source: str = ""                   # 哪个候选源(T1 / T3 / T5 ...)


@dataclass
class ShadowResult:
    """提供者的结论(研究口径,不进生产判定)。字段缺就是没算 / 没有。"""
    provider: str
    proxy: bool                        # True = 研究结果文件 / 接口桩(不是真实在线 U3)
    decision: str                      # accept / reject / ambiguous / no_result
    pose: tuple[float, float, float] | None = None
    topk: list[ShadowCandidate] = field(default_factory=list)
    clusters: int | None = None
    coverage: dict[str, Any] = field(default_factory=dict)   # 每个搜索源:覆盖、超时、失败
    registration: dict[str, Any] = field(default_factory=dict)  # 精配分数、内点率、歧义比
    rivals: list[ShadowCandidate] = field(default_factory=list)
    degeneracy: dict[str, Any] = field(default_factory=dict)
    note: str = ""


class ShadowProvider(Protocol):
    name: str

    async def evaluate(self, q: ShadowQuery) -> ShadowResult: ...


class StubProvider:
    """只记生产这一侧(没有研究结果时也能看链路通不通)。"""
    name = "stub"

    async def evaluate(self, q: ShadowQuery) -> ShadowResult:
        return ShadowResult(provider=self.name, proxy=True, decision="no_result",
                            note="接口桩:没有三维结果")


class FileProvider:
    """研究结果文件(JSONL,每行一个查询:``map_ref``、``stamp_s`` 或 ``src_seq``、结论字段)。

    按地图 + 墙钟时间(``wall_ms``,±``tol_s``)找最近的一行;找不到 = ``no_result``。**代理**:
    研究线离线算好的结论,不是在线算的。"""

    def __init__(self, path: str | Path, *, tol_s: float = 1.0) -> None:
        self.name = f"file:{Path(path).name}"
        self.tol_s = tol_s
        self.rows: list[dict[str, Any]] = []
        for ln in Path(path).read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict):
                self.rows.append(d)

    async def evaluate(self, q: ShadowQuery) -> ShadowResult:
        best, gap = None, None
        for d in self.rows:
            if q.map_ref is not None and list(d.get("map_ref") or []) != list(q.map_ref):
                continue
            st = d.get("wall_ms")
            if not isinstance(st, (int, float)):
                continue
            g = abs(st - q.wall_ms) / 1000
            if g <= self.tol_s and (gap is None or g < gap):
                best, gap = d, g
        if best is None:
            return ShadowResult(provider=self.name, proxy=True, decision="no_result",
                                note="研究结果里没有这一刻")

        def cands(key: str) -> list[ShadowCandidate]:
            out = []
            for c in best.get(key) or []:
                try:
                    out.append(ShadowCandidate(
                        float(c["x"]), float(c["y"]), float(c["yaw"]),
                        float(c.get("score", 0.0)), str(c.get("source", ""))))
                except (KeyError, TypeError, ValueError):
                    continue
            return out
        pose = best.get("pose")
        return ShadowResult(
            provider=self.name, proxy=True, decision=str(best.get("decision", "no_result")),
            pose=tuple(float(v) for v in pose) if isinstance(pose, list) and len(pose) == 3
            else None,
            topk=cands("topk"), clusters=best.get("clusters"),
            coverage=dict(best.get("coverage") or {}),
            registration=dict(best.get("registration") or {}), rivals=cands("rivals"),
            degeneracy=dict(best.get("degeneracy") or {}), note=f"对上的研究行差 {gap:.2f} s")


def provider_from_env(env: dict[str, str] | None = None) -> ShadowProvider:
    env = os.environ if env is None else env
    spec = env.get(ENV_PROVIDER, "stub")
    if spec.startswith("file:"):
        return FileProvider(spec[5:])
    return StubProvider()


class _Log:
    """有界的 JSONL:满了换文件,最多留 :data:`LOG_KEEP` 个。写不进只记日志。"""

    def __init__(self, d: Path) -> None:
        self.dir = d
        self.n = 0

    def _path(self, i: int) -> Path:
        return self.dir / f"shadow3d.{i}.jsonl"

    def write(self, row: dict[str, Any]) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            p = self._path(0)
            if p.exists() and p.stat().st_size >= LOG_MAX_BYTES:
                for i in range(LOG_KEEP - 1, 0, -1):
                    a = self._path(i - 1)
                    if a.exists():
                        a.replace(self._path(i))
            with open(self._path(0), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            self.n += 1
        except OSError:
            log.exception("影子记录写不进(不影响生产)")


def map_manifest(map_dir: str) -> dict[str, Any]:
    """地图清单:目录 + 各文件的 sha256(整文件)和大小。不在的文件记 ``missing``。"""
    out: dict[str, Any] = {"dir": map_dir, "files": {}}
    if not map_dir:
        return out
    for name in MANIFEST_FILES:
        p = Path(map_dir) / name
        try:
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out["files"][name] = {"sha256": h.hexdigest(), "bytes": p.stat().st_size}
        except OSError:
            out["files"][name] = "missing"
    return out


class Shadow3D:
    """影子:旁听生产核对、后台算、写记录。**没有任何回写接口。**"""

    def __init__(self, provider: ShadowProvider, log_dir: Path, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.provider = provider
        self.log = _Log(Path(log_dir))
        self._clock = clock
        self._q: deque[ShadowQuery] = deque()
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._closed = False
        self._map_ref: tuple[str, str] | None = None
        self._manifests: dict[str, dict[str, Any]] = {}
        #: 计数(诊断):收到、丢掉(满了 / 换图)、超时、出错、写了
        self.stats = {"offered": 0, "dropped_full": 0, "dropped_map": 0, "timeout": 0,
                      "error": 0, "written": 0}

    def offer(self, q: ShadowQuery) -> None:
        """不等、不抛:放进队列就回。"""
        try:
            if self._closed:
                return
            self.stats["offered"] += 1
            if q.map_ref != self._map_ref:
                # 换图:旧图的待算项作废(不拿新图去算旧查询)
                self.stats["dropped_map"] += len(self._q)
                self._q.clear()
                self._map_ref = q.map_ref
            if len(self._q) >= QUEUE_MAX:
                self._q.popleft()
                self.stats["dropped_full"] += 1
            self._q.append(q)
            if self._task is None or self._task.done():
                self._task = asyncio.get_running_loop().create_task(self._run())
            self._wake.set()
        except Exception:
            log.exception("影子 offer 出错(不影响生产)")

    async def _run(self) -> None:
        while not self._closed:
            if not self._q:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), 5.0)
                except asyncio.TimeoutError:
                    return
                continue
            q = self._q.popleft()
            await self._one(q)

    async def _one(self, q: ShadowQuery) -> None:
        t0, c0 = self._clock(), time.process_time()
        try:
            res = await asyncio.wait_for(self.provider.evaluate(q), EVAL_TIMEOUT_S)
            err = ""
        except asyncio.TimeoutError:
            self.stats["timeout"] += 1
            res, err = None, f"超时({EVAL_TIMEOUT_S:g} s)"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 影子出错只记
            self.stats["error"] += 1
            res, err = None, f"{type(exc).__name__}: {exc}"
        cost = {"wall_s": round(self._clock() - t0, 4),
                "cpu_s": round(time.process_time() - c0, 4)}
        if q.map_dir not in self._manifests:
            try:
                self._manifests[q.map_dir] = await asyncio.to_thread(map_manifest, q.map_dir)
            except Exception:  # noqa: BLE001
                self._manifests[q.map_dir] = {"dir": q.map_dir, "error": "算不了"}
        row = {"query": asdict(q), "manifest": self._manifests[q.map_dir],
               "shadow": asdict(res) if res is not None else None, "shadow_error": err,
               "cost": cost, "agree": _agree(q, res)}
        await asyncio.to_thread(self.log.write, row)
        self.stats["written"] += 1

    async def close(self) -> None:
        self._closed = True
        self._q.clear()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


def _agree(q: ShadowQuery, r: ShadowResult | None) -> str:
    """生产与影子是否一致(**只是记录分歧**,不说哪边对:没有独立真值)。"""
    if r is None or r.decision == "no_result":
        return "n/a"
    shadow_yes = r.decision == "accept"
    if shadow_yes == q.prod_committed:
        if shadow_yes and r.pose is not None:
            import math
            d = math.hypot(r.pose[0] - q.candidate[0], r.pose[1] - q.candidate[1])
            return "both_accept" if d <= 1.0 else f"both_accept_far_{d:.1f}m"
        return "both_reject" if not shadow_yes else "both_accept"
    return "shadow_only_accept" if shadow_yes else "prod_only_accept"


def from_env(run_dir: Path, env: dict[str, str] | None = None) -> Shadow3D | None:
    """按环境变量装;默认关(回 None)。"""
    env = os.environ if env is None else env
    if env.get(ENV_ON) != "1":
        return None
    d = Path(env.get(ENV_DIR) or (Path(run_dir) / "shadow3d"))
    return Shadow3D(provider_from_env(env), d)
