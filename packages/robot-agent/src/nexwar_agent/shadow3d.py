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
    #: D63:整个定位尝试的哪一步(``find`` 自动找位置 / ``reloc`` 请定位器重定位 / ``commit_wait``
    #: 候选等着提交(MapFit、初始化、在核……)/ ``verify`` 最终独立核对)和这一步的生产结论
    stage: str = "verify"
    outcome: str = ""
    attempt_id: str = ""
    #: 对齐身份:录包号、这一步用的点云在**传感器 / 录包时间**里的时刻(纳秒)、对齐误差;
    #: 没有 = 不可对齐(提供者不算,对照里不计)
    bag_id: str | None = None
    capture_sensor_ns: int | None = None
    align_err_s: float | None = None
    map_digest: str | None = None
    #: 3D-P0 D05:四级生命周期(``known`` / ``tracking`` / ``local`` / ``global``)、局部先验
    #: (x, y, 航向度)和半径;采集来源(``bag`` 录包 / ``live`` 在线)
    level: str = "global"
    prior_deg: tuple[float, float, float] | None = None
    local_radius_m: float | None = None
    capture_source: str = "bag"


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
    #: D63:作废原因(``unaligned`` / ``moving`` / ``motion_unknown`` / ``map_mismatch`` /
    #: ``timeout`` / ``superseded`` …;空 = 没作废)和提供者原样回的结果(研究 schema)
    void: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    #: 3D-P0 D03:``loc3d/2`` 的分项证据(按形式 S / L 分开);没有就是空
    evidence: dict[str, Any] = field(default_factory=dict)


class ShadowProvider(Protocol):
    name: str

    async def evaluate(self, q: ShadowQuery) -> ShadowResult: ...


#: D63:判定那一刻到读到里程(报文头时间)隔得超过这个 = 对不准,不送
ALIGN_MAX_S = 0.25
_DIGESTS: dict[tuple[str, tuple[Any, ...]], str] = {}


def map_digest(map_dir: str) -> str:
    """地图清单摘要(跟 ``tools/u3_worker.manifest_digest`` 同一算法,测试核对):各文件
    (名, sha256, 字节)按名排序 → JSON → sha256;不在的记 missing。按文件 (大小, 修改时间) 缓存。"""
    key_parts = []
    for name in sorted(MANIFEST_FILES):
        try:
            st = (Path(map_dir) / name).stat()
            key_parts.append((name, st.st_size, st.st_mtime_ns))
        except OSError:
            key_parts.append((name, None, None))
    key = (map_dir, tuple(key_parts))
    if key not in _DIGESTS:
        rows = []
        for name in sorted(MANIFEST_FILES):
            pth = Path(map_dir) / name
            try:
                h = hashlib.sha256(pth.read_bytes()).hexdigest()
                rows.append([name, h, pth.stat().st_size])
            except OSError:
                rows.append([name, "missing", 0])
        _DIGESTS[key] = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
    return _DIGESTS[key]


#: D63 的阶段
STAGES = ("find", "reloc", "commit_wait", "verify")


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


class U3Provider:
    """D63 真 U3:独立进程(``tools/u3_worker.py``,研究冻结代码),一行请求一行结果。

    - 一次只算一个(:attr:`queue_max` = 1:最多 1 个在算 + 1 个最新待处理,更旧的丢);
    - 每次软截止 ``deadline_s``(进程在阶段边界自己停)+ 硬超时 ``hard_timeout_s``(杀进程组,下次重起);
    - 取消(换图、关影子)= 杀进程组;子进程 ``nice``、地址空间上限 ``mem_mb``;回的一行最多
      ``max_out`` 字节;
    - **没有对齐身份**(录包号、采集时刻、地图摘要)的不送 —— 直接 ``no_result``(``unaligned``)。
    结果只进影子记录,不回写任何东西。"""

    name = "u3-frozen"
    queue_max = 1

    def __init__(self, cmd: list[str], *, local_s: float = 1.0, deadline_s: float = 45.0,
                 hard_timeout_s: float = 60.0, mem_mb: int = 4096, nice: int = 10,
                 max_out: int = 1 << 20, env: dict[str, str] | None = None) -> None:
        self.cmd = list(cmd)
        self.local_s, self.deadline_s, self.hard_timeout_s = local_s, deadline_s, hard_timeout_s
        self.mem_mb, self.nice, self.max_out = mem_mb, nice, max_out
        # 线程数一定要限:不限的话 scipy 自带的 OpenBLAS 按核数(24)开线程,在地址空间上限下
        # 分配失败**不报错、直接挂住**(D63 实测:60 s 硬超时、CPU 几乎 0)
        self.env = {**(os.environ if env is None else env), **THREAD_ENV}
        self._proc: Any = None
        self._n = 0
        self.stats = {"started": 0, "killed": 0, "sent": 0, "unaligned": 0, "stale_reply": 0}

    def _limits(self) -> None:                       # 子进程里跑(fork 之后、exec 之前)
        import resource
        os.nice(self.nice)
        b = self.mem_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (b, b))

    async def _ensure(self) -> Any:
        p = self._proc
        if p is not None and p.returncode is None:
            return p
        self._proc = await asyncio.create_subprocess_exec(
            *self.cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True, preexec_fn=self._limits,
            env=self.env, limit=self.max_out)
        self.stats["started"] += 1
        return self._proc

    def kill(self) -> None:
        p, self._proc = self._proc, None
        if p is not None and p.returncode is None:
            import signal
            try:
                os.killpg(p.pid, signal.SIGKILL)
                self.stats["killed"] += 1
            except ProcessLookupError:
                pass

    async def evaluate(self, q: ShadowQuery) -> ShadowResult:
        if not q.bag_id or q.capture_sensor_ns is None or not q.map_digest or not q.map_dir:
            self.stats["unaligned"] += 1
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="unaligned",
                                note="没有录包号 / 采集时刻 / 地图摘要:不能精确关联,不算")
        self._n += 1
        rid = f"{q.qid}#{self._n}"
        req = {"req_id": rid, "attempt_id": q.attempt_id, "query_id": q.qid, "bag": q.bag_id,
               "t_ns": int(q.capture_sensor_ns), "t_kind": "odom_header",
               "local_s": self.local_s, "map_dir": q.map_dir,
               "map_digest": q.map_digest, "deadline_s": self.deadline_s}
        try:
            p = await self._ensure()
            p.stdin.write((json.dumps(req) + "\n").encode())
            await p.stdin.drain()
            self.stats["sent"] += 1
            while True:
                line = await asyncio.wait_for(p.stdout.readline(), self.hard_timeout_s)
                if not line:
                    raise RuntimeError("U3 进程退出了")
                d = json.loads(line)
                if d.get("req_id") == rid:
                    break
                self.stats["stale_reply"] += 1            # 上一次被取消的迟到结果:丢
        except asyncio.TimeoutError:
            self.kill()
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="timeout", note=f"硬超时 {self.hard_timeout_s:g} s,杀进程组")
        except asyncio.CancelledError:
            self.kill()
            raise
        except Exception as exc:  # noqa: BLE001 - 进程坏了:杀掉,下次重起
            self.kill()
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="error", note=f"{type(exc).__name__}: {exc}"[:200])
        import math as _m
        pose = d.get("pose")
        tops = []
        for src, rows in (d.get("topk") or {}).items():
            for r in rows:
                try:
                    tops.append(ShadowCandidate(float(r[0]), float(r[1]), _m.radians(float(r[2])),
                                                float(r[3] or 0.0), src))
                except (TypeError, ValueError, IndexError):
                    continue
        riv = []
        for r in d.get("rivals") or []:
            try:
                riv.append(ShadowCandidate(float(r[1]), float(r[2]), _m.radians(float(r[3])),
                                           float(r[0]), "U3"))
            except (TypeError, ValueError, IndexError):
                continue
        return ShadowResult(
            provider=self.name, proxy=False, decision=str(d.get("decision", "no_result")),
            pose=(float(pose[0]), float(pose[1]), _m.radians(float(pose[2])))
            if isinstance(pose, list) and len(pose) == 3 else None,
            topk=tops, coverage=dict(d.get("coverage") or {}),
            registration=dict(d.get("registration") or {}), rivals=riv,
            degeneracy=dict(d.get("degeneracy") or {}), note=str(d.get("reason", ""))[:300],
            void=str(d.get("void", "")), raw=d)

    async def close(self) -> None:
        p = self._proc
        self.kill()
        if p is not None:
            # 收尸:不留僵尸进程,也不让事件循环关掉以后才回收管道
            try:
                await asyncio.wait_for(p.wait(), 2.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                pass


#: 3D-P0:三维核验 worker 的协议版本(与 ``nexwar_loc3d.protocol.SCHEMA`` 同一个;有测试核对)
LOC3D_SCHEMA = "loc3d/2"


class Loc3DProvider(U3Provider):
    """3D-P0 工程化 worker(``nexwar_loc3d.worker``,``loc3d/2``)。
    进程管理(一个在算 + 一个最新待处理、
    软截止 + 硬超时、取消 = 杀进程组、nice、地址空间、线程数)沿用 :class:`U3Provider`。

    不同的地方:请求带生命周期级别和局部先验;结果按版本核对 —— ``schema`` 不对、请求号不对、
    顶层出现 ``decision``(新协议不该有)一律作废,不进对照;分项证据原样放进 ``evidence``。
    ``decision`` 只取研究门(L 优先,没有就 S)给 :func:`_agree` 记分歧用,**不是**生产可信度。"""

    name = "loc3d"

    def __init__(self, cmd: list[str], *, forms: tuple[str, ...] = ("S", "L"),
                 **kw: Any) -> None:
        super().__init__(cmd, **kw)
        self.forms = tuple(forms)
        self.stats.update(bad_schema=0, not_needed=0)

    def request(self, q: ShadowQuery, rid: str) -> dict[str, Any]:
        cap: dict[str, Any] = {"source": q.capture_source, "t_ns": int(q.capture_sensor_ns or 0),
                               "t_kind": "odom_header"}
        if q.capture_source == "bag":
            cap["bag"] = q.bag_id
        req: dict[str, Any] = {
            "schema": LOC3D_SCHEMA, "req_id": rid, "attempt_id": q.attempt_id,
            "query_id": q.qid, "stage": q.stage, "map_dir": q.map_dir,
            "map_digest": q.map_digest, "map_ref": list(q.map_ref) if q.map_ref else None,
            "loc_session": q.loc_session, "backend_epoch": q.src_epoch, "src_seq": q.src_seq,
            "capture": cap, "local_s": self.local_s, "forms": list(self.forms),
            "deadline_s": self.deadline_s, "level": q.level}
        if q.level == "local" and q.prior_deg is not None:
            req["prior"] = [float(v) for v in q.prior_deg]
            if q.local_radius_m is not None:
                req["local_radius_m"] = float(q.local_radius_m)
        elif q.level == "local":
            req["level"] = "global"                      # 没有先验就不能装局部
        return req

    async def evaluate(self, q: ShadowQuery) -> ShadowResult:
        if q.level in ("known", "tracking"):
            self.stats["not_needed"] += 1
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="not_needed", note=f"{q.level}:不问三维")
        aligned = bool(q.capture_sensor_ns is not None and q.map_digest and q.map_dir
                       and (q.capture_source == "live" or q.bag_id))
        if not aligned:
            self.stats["unaligned"] += 1
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="unaligned",
                                note="没有采集时刻 / 来源 / 地图摘要:不能精确关联,不算")
        self._n += 1
        rid = f"{q.qid}#{self._n}"
        try:
            p = await self._ensure()
            p.stdin.write((json.dumps(self.request(q, rid)) + "\n").encode())
            await p.stdin.drain()
            self.stats["sent"] += 1
            while True:
                line = await asyncio.wait_for(p.stdout.readline(), self.hard_timeout_s)
                if not line:
                    raise RuntimeError("三维 worker 退出了")
                d = json.loads(line)
                if isinstance(d, dict) and d.get("req_id") == rid:
                    break
                self.stats["stale_reply"] += 1            # 被取消那次的迟到结果:丢
        except asyncio.TimeoutError:
            self.kill()
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="timeout", note=f"硬超时 {self.hard_timeout_s:g} s,杀进程组")
        except asyncio.CancelledError:
            self.kill()
            raise
        except Exception as exc:  # noqa: BLE001 - 进程坏了:杀掉,下次重起
            self.kill()
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="error", note=f"{type(exc).__name__}: {exc}"[:200])
        return self.parse(d)

    def parse(self, d: Any) -> ShadowResult:
        if not isinstance(d, dict) or d.get("schema") != LOC3D_SCHEMA or "decision" in d:
            self.stats["bad_schema"] += 1
            sch = d.get("schema") if isinstance(d, dict) else "?"
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="unsupported_schema", note=f"结果协议不对({sch}):不当证据")
        if d.get("status") != "done":
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void=str(d.get("void") or "void"),
                                note=str(d.get("reason", ""))[:300], raw=d)
        forms = d.get("forms") or {}
        main = forms.get("L") if (forms.get("L") or {}).get("research_gate") else forms.get("S")
        main = main or {}
        gate = main.get("research_gate") or {}
        pos, hd = main.get("position") or {}, main.get("heading") or {}
        pose = None
        if pos.get("status") == "VALID" and hd.get("status") == "VALID":
            import math as _m
            pose = (float(pos["x"]), float(pos["y"]), _m.radians(float(hd["yaw_deg"])))
        return ShadowResult(
            provider=self.name, proxy=False,
            decision=str(gate.get("decision") or "no_result"), pose=pose,
            registration={"research_gate": gate},
            degeneracy=dict(main.get("direction_degeneracy") or {}),
            note="研究门结论只用来记分歧;分项证据见 evidence", raw={"worker": d.get("worker"),
                                                                "timing": d.get("timing")},
            evidence={"identity": d.get("identity"), "forms": forms, "level": d.get("level")})


#: U3 计算进程的线程上限(见 :class:`U3Provider`)
THREAD_ENV = {"OPENBLAS_NUM_THREADS": "2", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "2"}
#: U3 计算进程:解释器(研究线的环境)和脚本
ENV_U3_PY = "NEXWAR_SHADOW3D_U3_PY"
ENV_U3_WORKER = "NEXWAR_SHADOW3D_U3_WORKER"
#: 3D-P0 worker:解释器(要装 nexwar_loc3d + scipy + small_gicp)和附加参数
#: (如 ``--bbs-cli ... --live``)
ENV_LOC3D_PY = "NEXWAR_SHADOW3D_LOC3D_PY"
ENV_LOC3D_ARGS = "NEXWAR_SHADOW3D_LOC3D_ARGS"


def provider_from_env(env: dict[str, str] | None = None) -> ShadowProvider:
    env = os.environ if env is None else env
    spec = env.get(ENV_PROVIDER, "stub")
    if spec.startswith("file:"):
        return FileProvider(spec[5:])
    if spec == "loc3d":
        import sys as _sys
        py = env.get(ENV_LOC3D_PY, _sys.executable)
        cmd = [py, "-m", "nexwar_loc3d.worker"]
        if env.get(ENV_LOC3D_ARGS):
            cmd += env[ENV_LOC3D_ARGS].split()
        return Loc3DProvider(cmd)
    if spec == "u3":
        py = env.get(ENV_U3_PY, "/media/liang/E/navbench-wt/venv-p0/bin/python")
        w = env.get(ENV_U3_WORKER) or str(Path(__file__).resolve().parents[4] / "tools"
                                          / "u3_worker.py")
        return U3Provider([py, w])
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
        #: D63:最近一次的地图 + 会话(结果回来时不一样了 = 换图 / 换会话:结果作废,不进对照)
        self._latest: tuple[Any, Any] = (None, None)
        self._qmax = int(getattr(provider, "queue_max", QUEUE_MAX))
        self._manifests: dict[str, dict[str, Any]] = {}
        #: 计数(诊断):收到、丢掉(满了 / 换图)、超时、出错、写了
        self.stats = {"offered": 0, "dropped_full": 0, "dropped_map": 0, "timeout": 0,
                      "error": 0, "written": 0, "superseded": 0, "revoked": 0,
                      "skipped_busy": 0}
        #: 3D-P0 D06:正在算的那一条;换图 / 换会话时撤销(杀进程组),结果按撤销原因作废
        self._inflight: ShadowQuery | None = None
        self._revoked = ""
        #: 3D-P0 D06:有任务在跑(或在换图 / 切版本)时不问三维(不跟运动 / 控制抢 CPU)
        self.busy: Callable[[], bool] | None = None

    def offer(self, q: ShadowQuery) -> None:
        """不等、不抛:放进队列就回。"""
        try:
            if self._closed:
                return
            self.stats["offered"] += 1
            self._latest = (q.map_ref, q.loc_session)
            cur = self._inflight
            if cur is not None and not self._revoked \
                    and (q.map_ref, q.loc_session) != (cur.map_ref, cur.loc_session):
                # 换图 / 重启换会话:撤销正在算的那条(杀进程组,下次重起;旧结果不会进对照)
                self._revoked = "revoked_map" if q.map_ref != cur.map_ref else "revoked_session"
                self.stats["revoked"] += 1
                kill = getattr(self.provider, "kill", None)
                if kill is not None:
                    kill()
            if q.map_ref != self._map_ref:
                # 换图:旧图的待算项作废(不拿新图去算旧查询)
                self.stats["dropped_map"] += len(self._q)
                self._q.clear()
                self._map_ref = q.map_ref
            if len(self._q) >= self._qmax:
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
            busy = False
            try:
                busy = bool(self.busy()) if self.busy is not None else False
            except Exception:  # noqa: BLE001 - 探不了忙闲:当作忙(宁可不算)
                busy = True
            if busy:
                self.stats["skipped_busy"] += 1
                await self._write(q, None, "", {"wall_s": 0.0, "cpu_s": 0.0}, "task_active")
                continue
            self._inflight, self._revoked = q, ""
            try:
                await self._one(q)
            finally:
                self._inflight, self._revoked = None, ""

    async def _one(self, q: ShadowQuery) -> None:
        t0, c0 = self._clock(), time.process_time()
        try:
            tmo = float(getattr(self.provider, "hard_timeout_s", EVAL_TIMEOUT_S - 5.0)) + 5.0
            res = await asyncio.wait_for(self.provider.evaluate(q), tmo)
            err = ""
        except asyncio.TimeoutError:
            self.stats["timeout"] += 1
            res, err = None, f"超时({tmo:g} s)"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 影子出错只记
            self.stats["error"] += 1
            res, err = None, f"{type(exc).__name__}: {exc}"
        cost = {"wall_s": round(self._clock() - t0, 4),
                "cpu_s": round(time.process_time() - c0, 4)}
        if res is not None and not isinstance(res, ShadowResult):
            self.stats["error"] += 1
            res, err = None, f"提供者回的不是结果:{type(res).__name__}"
        discard = ""
        if self._revoked:
            discard = self._revoked                    # 撤销的:不管回了什么都不进对照
        elif res is not None and res.void:
            discard = res.void
        elif (q.map_ref, q.loc_session) != self._latest:
            discard = "superseded"                     # 算的时候换了图 / 换了会话:迟到,不进对照
            self.stats["superseded"] += 1
        await self._write(q, res, err, cost, discard)

    async def _write(self, q: ShadowQuery, res: ShadowResult | None, err: str,
                     cost: dict[str, float], discard: str) -> None:
        if q.map_dir not in self._manifests:
            try:
                self._manifests[q.map_dir] = await asyncio.to_thread(map_manifest, q.map_dir)
            except Exception:  # noqa: BLE001
                self._manifests[q.map_dir] = {"dir": q.map_dir, "error": "算不了"}
        row = {"query": asdict(q), "manifest": self._manifests[q.map_dir],
               "shadow": asdict(res) if res is not None else None, "shadow_error": err,
               "cost": cost, "discard": discard,
               "agree": "n/a" if discard else _agree(q, res)}
        await asyncio.to_thread(self.log.write, row)
        self.stats["written"] += 1

    async def close(self) -> None:
        self._closed = True
        self._q.clear()
        c = getattr(self.provider, "close", None)
        if c is not None:
            try:
                await c()
            except Exception:
                log.exception("影子提供者关不掉(不影响生产)")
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
        if shadow_yes and r.pose is not None and q.candidate is not None:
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
