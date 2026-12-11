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
import math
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
#: 第 3 轮:在算期间查忙闲 / 身份探针的间隔(秒)
WATCH_S = 0.2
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
    #: 3D-P0 第 3 轮:身份代次(快照那一刻;之后换图 / 会话作废 / 后端代次变了就不一样 → 结果永久作废)
    gen: int = 0
    #: D81 地图身份(map_id, version, digest_alg, digest);没有 = 旧图没迁移,工程模式不算
    map_identity: tuple[str, str, str, str] | None = None
    #: 局部窗口(x, y, 航向度, 位置半径, 航向半宽度)和它的来历(JSON:核过的可信位姿 + 预测)
    window: tuple[float, float, float, float, float] | None = None
    window_trust_json: str = ""
    #: known / tracking 的轻量核验位姿(x, y, 航向度)
    check_pose_deg: tuple[float, float, float] | None = None
    #: 没核过的二维候选(只当提示,不开窗口)
    hint_deg: tuple[float, float, float] | None = None
    #: 整次定位尝试的绝对截止(单调钟纳秒);局部 → 全局升级用同一个,不延长
    attempt_deadline_ns: int | None = None
    #: 第 4 轮 B2:这次查询干什么(``recovery_local`` / ``recovery_global`` / ``disambiguation`` /
    #: ``consistency`` / ``tracking_check``);全局消歧之后对生产候选做一致性检查的位姿(x, y, 航向度)
    purpose: str = ""
    consistency_deg: tuple[float, float, float] | None = None
    #: 第 4 轮 G:地图标定对本机机型适不适用(``VALID`` / ``UNKNOWN`` / ``INVALID``;空 = 没判)
    calibration: str = ""
    #: 第 4 轮 C2:交给影子的时刻(单调钟 ns;排队时间从这里算进截止)
    offer_mono_ns: int | None = None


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
    #: 3D-P0 D03:``loc3d`` 的分项证据(按形式 S / L 分开);没有就是空
    evidence: dict[str, Any] = field(default_factory=dict)
    #: 第 3 轮:局部没找到 → ``global``(明确条件,见 worker 的 ``escalate``);超时 / 不完整不升级
    escalate: str | None = None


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
STAGES = ("find", "reloc", "commit_wait", "verify", "track")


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
        cpus = getattr(self, "cpus", None)
        if cpus:
            os.sched_setaffinity(0, cpus)            # 第 3 轮:可配置的 CPU 约束(整棵子进程树继承)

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
LOC3D_SCHEMA = "loc3d/3"
#: 每次查询的预算(秒;单次查询截止 = min(整次尝试截止, 现在 + 这个))
QUERY_BUDGET_S = 45.0
#: 第 4 轮 C1:整次定位尝试的总预算(秒;影子参数,未标定)—— 尝试建立时定下绝对截止,排队、采集、
#: 局部、升级全局、核验、收结果全部算在里面
ATTEMPT_BUDGET_S = 90.0
ENV_ATTEMPT_S = "NEXWAR_SHADOW3D_ATTEMPT_S"
#: 第 4 轮 G:本机机型(``d1max`` / ``d1ultra``);不给 = 判不了标定适不适用
ENV_ROBOT_MODEL = "NEXWAR_ROBOT_MODEL"


def attempt_budget_s(env: dict[str, str] | None = None) -> float:
    env = os.environ if env is None else env
    try:
        v = float(env.get(ENV_ATTEMPT_S) or ATTEMPT_BUDGET_S)
    except ValueError:
        v = ATTEMPT_BUDGET_S
    return v if math.isfinite(v) and v > 0 else ATTEMPT_BUDGET_S
#: 到截止还没回:再等这么久只为**清理**(杀进程、读掉迟到行),结果照样作废
CLEANUP_GRACE_S = 1.0
_BOOT: str | None = None


def host_boot_id() -> str:
    global _BOOT
    if _BOOT is None:
        try:
            _BOOT = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            _BOOT = "unknown-boot"
    return _BOOT


def proc_tree_usage(pid: int | None) -> dict[str, Any]:
    """worker 整棵进程树(自己 + 所有后代,如常驻 bbs_cli2)的 CPU 秒和常驻内存(读 /proc)。"""
    if not pid:
        return {"pids": 0, "cpu_s": 0.0, "rss_mb": 0.0}
    tck = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    kids: dict[int, list[int]] = {}
    stat: dict[int, list[str]] = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            raw = (d / "stat").read_text()
        except OSError:
            continue
        f = raw[raw.rfind(")") + 2:].split()
        stat[int(d.name)] = f
        kids.setdefault(int(f[1]), []).append(int(d.name))
    todo, seen = [pid], []
    while todo:
        x = todo.pop()
        if x in stat and x not in seen:
            seen.append(x)
            todo += kids.get(x, [])
    cpu = sum((int(stat[x][11]) + int(stat[x][12])) / tck for x in seen)
    rss = sum(int(stat[x][21]) * page for x in seen) / 2**20
    return {"pids": len(seen), "cpu_s": round(cpu, 3), "rss_mb": round(rss, 1)}


class Loc3DProvider(U3Provider):
    """3D-P0 工程化 worker(``nexwar_loc3d.worker``,``loc3d/3`` 工程模式)。
    进程管理(一个在算 + 一个最新待处理、取消 = 杀进程组、nice、地址空间、线程数、CPU 约束)
    沿用 :class:`U3Provider`。

    第 3 轮:
    - 每次请求带**单调钟绝对截止**(``min(整次尝试截止, 现在 + 单次预算)``)+ 本机启动号;等结果
      以截止封顶,过了截止只为清理再等 :data:`CLEANUP_GRACE_S`(结果照样作废);
    - 请求带 D81 地图身份(没有 = 旧图没迁移 → ``legacy_map_no_manifest``,不算)和身份代次;
      换图后先发 ``warm``(预热不挂在请求截止上);
    - 结果逐项核:协议、请求号、身份回显(代次 / 会话 / 后端代次 / 尝试号)、地图身份回显、截止回显、
      收到时刻没过截止、新鲜度不是 STALE、搜索搜完(超时 / 不完整 / 没跑 = ``no_result``,不是
      「没找到」)、位置 / 航向有效、有种子 —— 任何一项不过就不给位姿;
    - ``decision`` 只取研究门给 :func:`_agree` 记分歧用,**不是**生产可信度。"""

    name = "loc3d"

    def __init__(self, cmd: list[str], *, forms: tuple[str, ...] = ("S", "L"),
                 query_budget_s: float = QUERY_BUDGET_S, cpus: set[int] | None = None,
                 mono_ns: Callable[[], int] = time.monotonic_ns, **kw: Any) -> None:
        super().__init__(cmd, **kw)
        self.forms = tuple(forms)
        self.query_budget_s = float(query_budget_s)
        self.cpus = set(cpus) if cpus else None
        self._mono_ns = mono_ns
        self._warm_key: tuple[str, str] | None = None
        self.stats.update(bad_schema=0, not_needed=0, late=0, ident_mismatch=0,
                          warm_sent=0, legacy_map=0)

    def pid(self) -> int | None:
        p = self._proc
        return p.pid if p is not None and p.returncode is None else None

    def deadline_for(self, q: ShadowQuery) -> int:
        """单次截止 = min(整次尝试截止, **交给影子那一刻** + 单次预算)。
        第 4 轮 C2:排队时间算进去。"""
        base = q.offer_mono_ns if q.offer_mono_ns is not None else self._mono_ns()
        d = int(base) + int(self.query_budget_s * 1e9)
        if q.attempt_deadline_ns is not None:
            d = min(d, int(q.attempt_deadline_ns))
        return d

    def _ident(self, q: ShadowQuery) -> dict[str, Any]:
        return {"agent_boot": f"{host_boot_id()}:{os.getpid()}", "gen": int(q.gen),
                "loc_session": q.loc_session, "backend_epoch": q.src_epoch,
                "map_ref": list(q.map_ref) if q.map_ref else None, "src_seq": q.src_seq,
                "attempt_id": q.attempt_id, "query_id": q.qid, "stage": q.stage}

    def _map(self, q: ShadowQuery) -> dict[str, Any]:
        assert q.map_identity is not None
        mi = q.map_identity
        return {"dir": q.map_dir, "identity": {"map_id": mi[0], "version": mi[1],
                                               "digest_alg": mi[2], "digest": mi[3]}}

    def warm_request(self, q: ShadowQuery, rid: str) -> dict[str, Any]:
        return {"schema": LOC3D_SCHEMA, "mode": "engineered", "op": "warm", "req_id": rid,
                "map": self._map(q), "ident": self._ident(q),
                "clock": {"boot_id": host_boot_id(),
                          "deadline_mono_ns": self._mono_ns() + int(600e9)}}

    def request(self, q: ShadowQuery, rid: str, deadline_ns: int | None = None
                ) -> dict[str, Any]:
        cap: dict[str, Any] = {"source": q.capture_source, "t_ns": int(q.capture_sensor_ns or 0),
                               "t_kind": "odom_header"}
        if q.capture_source == "bag":
            cap["bag"] = q.bag_id
        req: dict[str, Any] = {
            "schema": LOC3D_SCHEMA, "mode": "engineered", "op": "query", "req_id": rid,
            "map": self._map(q), "ident": self._ident(q),
            "clock": {"boot_id": host_boot_id(),
                      "deadline_mono_ns": int(deadline_ns if deadline_ns is not None
                                              else self.deadline_for(q))},
            "capture": cap, "local_s": self.local_s, "forms": list(self.forms),
            "level": q.level}
        if q.level in ("known", "tracking", "consistency"):
            req["op"] = "check"
            req["pose"] = [float(v) for v in (q.check_pose_deg or (0.0, 0.0, 0.0))]
        elif q.level == "local":
            assert q.window is not None
            x, y, yw, r, yh = q.window
            tr = json.loads(q.window_trust_json) if q.window_trust_json else {}
            req["window"] = {"x": x, "y": y, "yaw_deg": yw, "radius_m": r, "yaw_half_deg": yh,
                             "trust": tr}
        if q.hint_deg is not None:
            req["prod2d_hint"] = [[float(v) for v in q.hint_deg]]
        return req

    def _noresult(self, void: str, note: str, **kw: Any) -> ShadowResult:
        return ShadowResult(provider=self.name, proxy=False, decision="no_result", void=void,
                            note=note[:300], **kw)

    async def _send_warm(self, q: ShadowQuery) -> None:
        assert q.map_identity is not None
        key = (q.map_identity[2], q.map_identity[3])
        if key == self._warm_key and self._proc is not None and self._proc.returncode is None:
            return
        self._n += 1
        rid = f"{q.qid}#warm{self._n}"
        p = await self._ensure()
        p.stdin.write((json.dumps(self.warm_request(q, rid)) + "\n").encode())
        await p.stdin.drain()
        self._warm_key = key
        self.stats["warm_sent"] += 1

    def kill(self) -> None:
        self._warm_key = None
        super().kill()

    async def evaluate(self, q: ShadowQuery) -> ShadowResult:
        if q.level in ("known", "tracking", "consistency") and q.check_pose_deg is None:
            self.stats["not_needed"] += 1
            return self._noresult("not_needed", f"{q.level}:没有当前位姿,不核")
        if q.level == "local" and q.window is None:
            return self._noresult("bad_query", "局部没有窗口(只有核过的可信先验能开窗口)")
        aligned = bool(q.capture_sensor_ns is not None and q.map_dir
                       and (q.capture_source == "live" or q.bag_id))
        if not aligned:
            self.stats["unaligned"] += 1
            return self._noresult("unaligned", "没有采集时刻 / 来源:不能精确关联,不算")
        if q.map_identity is None:
            self.stats["legacy_map"] += 1
            return self._noresult("legacy_map_no_manifest",
                              "地图没有 D81 身份(旧图要先离线迁移清单):工程模式不算")
        deadline = self.deadline_for(q)
        if self._mono_ns() >= deadline:
            return self._noresult("timeout", "整次尝试的截止已经到了(不另起查询)")
        self._n += 1
        rid = f"{q.qid}#{self._n}"
        req = self.request(q, rid, deadline)
        try:
            await self._send_warm(q)
            p = await self._ensure()
            p.stdin.write((json.dumps(req) + "\n").encode())
            await p.stdin.drain()
            self.stats["sent"] += 1
            while True:
                left = (deadline - self._mono_ns()) / 1e9
                line = await asyncio.wait_for(p.stdout.readline(),
                                              max(0.0, left) + CLEANUP_GRACE_S)
                if not line:
                    raise RuntimeError("三维 worker 退出了")
                d = json.loads(line)
                if isinstance(d, dict) and d.get("req_id") == rid:
                    break
                self.stats["stale_reply"] += 1            # 预热回执 / 被取消那次的迟到结果:丢
        except asyncio.TimeoutError:
            self.kill()
            return self._noresult("timeout", "过了截止还没回:杀进程组(清理宽限不延长有效期)")
        except asyncio.CancelledError:
            self.kill()
            raise
        except Exception as exc:  # noqa: BLE001 - 进程坏了:杀掉,下次重起
            self.kill()
            return self._noresult("error", f"{type(exc).__name__}: {exc}")
        return self.parse(d, req=req, received_ns=self._mono_ns(), calibration=q.calibration)

    def parse(self, d: Any, *, req: dict[str, Any] | None = None,
              received_ns: int | None = None, calibration: str = "") -> ShadowResult:
        if not isinstance(d, dict) or d.get("schema") != LOC3D_SCHEMA or "decision" in d:
            self.stats["bad_schema"] += 1
            sch = d.get("schema") if isinstance(d, dict) else "?"
            return self._noresult("unsupported_schema", f"结果协议不对({sch}):不当证据")
        if req is None:
            return self._noresult("no_request", "没有对应的请求:不能核身份,不当证据", raw=d)
        if d.get("req_id") != req["req_id"]:
            return self._noresult("stale_reply", "请求号对不上", raw=d)
        if d.get("ident") != req["ident"] or (d.get("map") or {}).get("identity") \
                != req["map"]["identity"] or d.get("clock") != req["clock"]:
            self.stats["ident_mismatch"] += 1
            return self._noresult("identity_mismatch",
                              "结果回显的身份 / 地图 / 截止跟请求不一样:不当证据", raw=d)
        if received_ns is not None and received_ns > req["clock"]["deadline_mono_ns"]:
            self.stats["late"] += 1
            return self._noresult("late", "收到时已过截止:不当证据", raw={"void": d.get("void")})
        if d.get("status") != "done":
            return self._noresult(str(d.get("void") or "void"), str(d.get("reason", "")),
                              raw={"void": d.get("void"), "partial_diag": d.get("partial_diag")})
        forms = d.get("forms") or {}
        esc = (d.get("escalate") or {}).get("to") if req.get("level") == "local" else None
        evidence = {"identity": d.get("identity"), "forms": forms, "level": d.get("level"),
                    "escalate": d.get("escalate"), "op": req.get("op")}
        raw = {"worker": d.get("worker"), "timing": d.get("timing"),
               "resources": d.get("resources")}
        if req.get("op") == "check":
            return ShadowResult(provider=self.name, proxy=False, decision="no_result",
                                void="", note="轻量核验:只有描述,没有接受 / 拒绝",
                                raw=raw, evidence=evidence)
        # 第 4 轮 B4:**只有 L 是主输入**;L 不可用就是没有结论 —— S 只当候选 / 诊断,不顶上
        main = forms.get("L") or {}
        gate = main.get("research_gate") or {}
        pos, hd = main.get("position") or {}, main.get("heading") or {}
        problems: list[str] = []
        if not main or not gate:
            problems.append("L_unavailable")
        # 第 4 轮 B5 / B6:工程结论(worker 给的)跟研究门分开;客户端再逐项核一遍(纵深防御)
        eng = main.get("engineering") or {}
        if not eng.get("usable"):
            problems += [f"eng:{b}" for b in (eng.get("blockers") or ["missing"])]
        if (d.get("identity") or {}).get("status") != "VALID":
            problems.append(f"identity_{str((d.get('identity') or {}).get('status')).lower()}")
        st = {k: (main.get(k) or {}).get("status") for k in
              ("freshness", "capture_physical", "input_integrity", "search")}
        if st["freshness"] not in ("VALID", "NOT_APPLICABLE"):
            problems.append(f"freshness_{str(st['freshness']).lower()}")
        for k in ("capture_physical", "input_integrity", "search"):
            if st[k] != "VALID":
                problems.append(f"{k}_{str(st[k]).lower()}")
        if pos.get("status") != "VALID" or hd.get("status") != "VALID":
            problems.append("pose_not_valid")
        if not main.get("seed"):
            problems.append("no_seed")
        cal = calibration
        if cal and cal != "VALID":
            problems.append(f"calibration_{cal.split(':')[0].lower()}")
        pose = None
        if not problems:
            import math as _m
            pose = (float(pos["x"]), float(pos["y"]), _m.radians(float(hd["yaw_deg"])))
        incomplete = any(p.startswith("search_") or p.startswith("freshness_stale")
                         for p in problems)
        s_form = forms.get("S") or {}
        return ShadowResult(
            provider=self.name, proxy=False,
            decision=str(gate.get("decision") or "no_result") if not problems else "no_result",
            pose=pose, registration={"research_gate": gate, "withheld": problems,
                                     "engineering": eng,
                                     "S_diagnostic": {
                                         "research_gate": (s_form.get("research_gate") or {}
                                                           ).get("decision"),
                                         "role": "candidate_diagnostic"}},
            degeneracy=dict(main.get("direction_degeneracy") or {}),
            note=("没搜完 / 过期:不算「没找到」;" if incomplete else "")
            + ("证据不足:研究门结论不当可用结论;" if problems else "")
            + "研究门结论只用来记分歧;分项证据见 evidence",
            raw=raw, evidence=evidence, escalate=esc)


#: U3 计算进程的线程上限(见 :class:`U3Provider`)
THREAD_ENV = {"OPENBLAS_NUM_THREADS": "2", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "2"}
#: U3 计算进程:解释器(研究线的环境)和脚本
ENV_U3_PY = "NEXWAR_SHADOW3D_U3_PY"
ENV_U3_WORKER = "NEXWAR_SHADOW3D_U3_WORKER"
#: 3D-P0 worker:解释器(要装 nexwar_loc3d + scipy + small_gicp)和附加参数
#: (如 ``--bbs-cli ... --live``)
ENV_LOC3D_PY = "NEXWAR_SHADOW3D_LOC3D_PY"
ENV_LOC3D_ARGS = "NEXWAR_SHADOW3D_LOC3D_ARGS"
#: 第 3 轮:worker 进程树的 CPU 约束(如 ``4-7`` / ``2,3``)和可选的外层命令前缀
ENV_LOC3D_CPUS = "NEXWAR_SHADOW3D_CPUS"
ENV_LOC3D_WRAP = "NEXWAR_SHADOW3D_WRAP"


def parse_cpus(spec: str) -> set[int] | None:
    out: set[int] = set()
    for part in (spec or "").replace(" ", "").split(","):
        if not part:
            continue
        a, _, b = part.partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return out or None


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
        if env.get(ENV_LOC3D_WRAP):                      # 可选外层约束(如 systemd-run --scope ...)
            cmd = env[ENV_LOC3D_WRAP].split() + cmd
        return Loc3DProvider(cmd, cpus=parse_cpus(env.get(ENV_LOC3D_CPUS, "")))
    if spec == "u3":
        py = env.get(ENV_U3_PY, "/media/liang/E/navbench-wt/venv-p0/bin/python")
        w = env.get(ENV_U3_WORKER) or str(Path(__file__).resolve().parents[4] / "tools"
                                          / "u3_worker.py")
        return U3Provider([py, w])
    return StubProvider()


class _Log:
    """有界的 JSONL:满了换文件,最多留 :data:`LOG_KEEP` 个。写不进只记日志。"""

    def __init__(self, d: Path, stem: str = "shadow3d") -> None:
        self.dir = d
        self.n = 0
        self.stem = stem

    def _path(self, i: int) -> Path:
        return self.dir / f"{self.stem}.{i}.jsonl"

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


#: 第 3 轮:旧图(目录里没有 ``map_manifest.json``)的旁路清单库(``<库>/<map_id>/<version>.json``,
#: 由 ``nexwar_loc3d.mapident.migrate_legacy`` 离线写;不改原图)
ENV_MANIFEST_STORE = "NEXWAR_MAP_MANIFEST_STORE"


def map_identity(map_dir: str, map_ref: tuple[str, str] | None = None,
                 env: dict[str, str] | None = None) -> tuple[str, str, str, str] | None:
    """D81 地图身份(map_id, version, digest_alg, digest):读清单(地图目录里的,或旁路清单库里
    按 ``map_ref`` 找的),经 D81 解析校验。**不在这里重算摘要** —— 内容和身份对不对由 worker 在
    不可变快照上全量核。没有清单 → None(旧图,工程模式不算)。"""
    m = _manifest(map_dir, map_ref, env)
    return None if m is None else (m.map_id, m.version, m.digest_alg, m.digest)


def _manifest(map_dir: str, map_ref: tuple[str, str] | None, env: dict[str, str] | None
              ) -> Any:
    """第 4 轮 D1 / D2:规则只在 :mod:`nexwar_contract.map_identity`;每次重读(不缓存)。"""
    from nexwar_contract.map_identity import read_manifest
    env = os.environ if env is None else env
    try:
        return read_manifest(map_dir or None, store=env.get(ENV_MANIFEST_STORE),
                             map_ref=map_ref)
    except Exception:  # noqa: BLE001 - 清单坏了 = 没有可用身份
        log.warning("地图清单读不了:%s / %s", map_dir, map_ref)
        return None


def map_calibration(map_dir: str, map_ref: tuple[str, str] | None = None,
                    env: dict[str, str] | None = None) -> str:
    """第 4 轮 G:这张图的标定能不能用在本机机型 →
    ``VALID`` / ``UNKNOWN:原因`` / ``INVALID:原因``。"""
    from nexwar_contract.map_identity import calibration_applies
    env = os.environ if env is None else env
    m = _manifest(map_dir, map_ref, env)
    if m is None:
        return "UNKNOWN:没有地图清单"
    st, why = calibration_applies([dict(e) for e in m.calibration_evidence] or None,
                                  env.get(ENV_ROBOT_MODEL))
    return st if st == "VALID" else f"{st}:{why}"[:160]


class Shadow3D:
    """影子:旁听生产核对、后台算、写记录。**没有任何回写接口。**

    第 3 轮:身份代次 :attr:`identity_gen`(单调增)。换图、撤图、定位会话作废 / 换会话、后端代次变 →
    :meth:`on_identity_change`:代次 +1、正在算的撤销(杀进程组,预热一并作废)、队列清空。快照记下
    当时的代次;代次对不上的查询永久作废(A→B→A 回到同一张图也不认旧查询)。在算期间每
    :data:`WATCH_S` 秒查一次忙闲和身份探针(不靠下一次 offer)。"""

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
        self._latest: tuple[Any, ...] = (None, None, None, None)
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
        #: 第 3 轮:身份代次 + 探针(运行时给:现在的 (map_ref, D81 摘要, 后端代次))
        self.identity_gen = 0
        self.identity_log: deque[tuple[int, str, float]] = deque(maxlen=50)
        self.probe: Callable[[], tuple[Any, ...]] | None = None
        #: 第 4 轮 C5:收结果那一刻的定位会话(运行时给);写进记录,区分「当前有效」和「历史诊断」
        self.session_probe: Callable[[], Any] | None = None
        #: 第 4 轮 F:身份变化事件流(落盘,不只是内存里的环形队列)
        # 身份事件流放子目录 events/(影子目录里的 *.jsonl 仍只有影子记录,原有读法不受影响)
        self._events = _Log(Path(log_dir) / "events", stem="identity_events")
        self._att_dl: dict[str, int] = {}               # 第 4 轮 C1:尝试号 → 绝对截止
        #: N1:会话提交时输入已冻结、留下来算完归档成历史诊断的查询号(不进当前定位 / 许可)
        self._hist: set[str] = set()
        #: N1:终止记录(被清掉的队列条目等)的写盘任务;close 时等它们写完
        self._pending: set[asyncio.Task] = set()
        self._last_raw: ShadowResult | None = None
        self.stats.update(revoked_gen=0, dropped_gen=0, escalated=0, busy_cancel=0,
                          attempt_expired=0, identity_changed_at_accept=0,
                          identity_unverifiable=0, consistency=0, historical_kept=0,
                          dropped_terminal=0)

    def on_identity_change(self, reason: str, *, kill: bool = True) -> int:
        """换图 / 撤图 / 会话作废或换会话 / 后端代次变:代次 +1,撤销在算的,清空队列。不抛。

        第 4 轮 C4 / C5:``kill=False``(会话提交):代次照样 +1,但在算的那条**算完**再归档成历史诊断
        (同一次尝试提交前的结果可以存档,不当新会话的有效证据)。"""
        try:
            self.identity_gen += 1
            self.identity_log.append((self.identity_gen, str(reason)[:80], self._clock()))
            self._events.write({"gen": self.identity_gen, "reason": str(reason)[:120],
                                "mono_ns": time.monotonic_ns(), "wall_ms": int(time.time() * 1000),
                                "inflight": self._inflight.qid if self._inflight else None,
                                "queued": len(self._q)})
            # N1:队列里的每一条都要有终止记录。会话提交(kill=False)且输入已冻结的留下来,
            # 在原截止内算完、归档成历史诊断;其余逐条写 void(``dropped_gen:<原因>``),不静默丢。
            keep: deque[ShadowQuery] = deque()
            for q in self._q:
                if not kill and _input_frozen(q):
                    self._hist.add(q.qid)
                    self.stats["historical_kept"] += 1
                    keep.append(q)
                else:
                    self._hist.discard(q.qid)
                    self.stats["dropped_gen"] += 1
                    self._terminal(q, f"dropped_gen:{reason}"[:60])
            self._q = keep
            if self._inflight is not None and not self._revoked:
                if kill:
                    self._revoke(f"revoked_gen:{reason}"[:60])
                elif _input_frozen(self._inflight):
                    self._hist.add(self._inflight.qid)
            while len(self._hist) > 256:
                self._hist.pop()
        except Exception:
            log.exception("影子身份变更出错(不影响生产)")
        return self.identity_gen

    def _revoke(self, why: str) -> None:
        self._revoked = why
        self.stats["revoked"] += 1
        kill = getattr(self.provider, "kill", None)
        if kill is not None:
            kill()

    def _terminal(self, q: ShadowQuery, discard: str) -> None:
        """N1:没算就结束的查询写一行终止记录(同步上下文里调;写盘在后台,close 时等完)。"""
        self.stats["dropped_terminal"] += 1
        try:
            t = asyncio.get_running_loop().create_task(
                self._write(q, None, "", {"wall_s": 0.0, "cpu_s": 0.0}, discard))
        except RuntimeError:                           # 没有事件循环(不该发生):同步落盘
            self._write_sync(q, None, "", {"wall_s": 0.0, "cpu_s": 0.0}, discard)
            return
        self._pending.add(t)
        t.add_done_callback(self._pending.discard)

    @staticmethod
    def _key(q: ShadowQuery) -> tuple[Any, ...]:
        return (q.map_ref, q.map_identity[3] if q.map_identity else q.map_digest, q.src_epoch)

    def offer(self, q: ShadowQuery) -> None:
        """不等、不抛:放进队列就回。"""
        try:
            if self._closed:
                return
            self.stats["offered"] += 1
            # 第 4 轮 C1 / C2:交给影子这一刻记下;没有整次尝试截止的(如跟踪核验)此刻定下 ——
            # 排队时间算进截止,出队时不再重新计时
            from dataclasses import replace as _rep
            now_ns = time.monotonic_ns()
            q = _rep(q, offer_mono_ns=now_ns, attempt_deadline_ns=self._attempt_deadline(q, now_ns))
            if q.gen != self.identity_gen:
                # 快照之后身份已经变了(换图 / 会话作废 …):这条永久作废,不排队
                self.stats["revoked_gen"] += 1
                self._terminal(q, "revoked_before_offer")
                return
            self._latest = (*self._key(q), q.loc_session)
            cur = self._inflight
            if cur is not None and not self._revoked \
                    and (*self._key(q), q.loc_session) != (*self._key(cur), cur.loc_session):
                # 换图 / 同名图换内容 / 后端代次 / 会话变了:撤销正在算的那条(值比较,兜底)
                self._revoke("revoked_map" if self._key(q) != self._key(cur)
                             else "revoked_session")
            if q.map_ref != self._map_ref:
                # 换图:旧图的待算项作废(不拿新图去算旧查询)
                self.stats["dropped_map"] += len(self._q)
                for old in self._q:
                    self._hist.discard(old.qid)
                    self._terminal(old, "dropped_map")
                self._q.clear()
                self._map_ref = q.map_ref
            if len(self._q) >= self._qmax:
                old = self._q.popleft()
                self._hist.discard(old.qid)
                self.stats["dropped_full"] += 1
                self._terminal(old, "dropped_full")
            self._q.append(q)
            if self._task is None or self._task.done():
                self._task = asyncio.get_running_loop().create_task(self._run())
            self._wake.set()
        except Exception:
            log.exception("影子 offer 出错(不影响生产)")

    def _attempt_deadline(self, q: ShadowQuery, now_ns: int) -> int:
        """第 4 轮 C1:一次尝试(``attempt_id``)**一个**绝对截止,第一次交来时定下,之后各阶段共用
        (运行时给了就用运行时的;后来的阶段带来的更晚的截止不认)。运行时没给 → 此刻定:总预算 =
        min(整次尝试预算, 提供者的单次预算)。"""
        key = q.attempt_id or q.qid
        got = self._att_dl.get(key)
        if got is None:
            if q.attempt_deadline_ns is not None:
                got = int(q.attempt_deadline_ns)
            else:
                got = now_ns + int(attempt_budget_s() * 1e9)
                df = getattr(self.provider, "deadline_for", None)
                if callable(df):
                    from dataclasses import replace as _rep
                    try:
                        got = min(got, int(df(_rep(q, offer_mono_ns=now_ns,
                                                   attempt_deadline_ns=None))))
                    except Exception:  # noqa: BLE001 - 算不了就用整次尝试预算
                        pass
            self._att_dl[key] = got
            while len(self._att_dl) > 64:
                self._att_dl.pop(next(iter(self._att_dl)))
        elif q.attempt_deadline_ns is not None:
            got = min(got, int(q.attempt_deadline_ns))
        return got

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
            if q.gen != self.identity_gen and q.qid not in self._hist:
                self.stats["revoked_gen"] += 1
                await self._write(q, None, "", {"wall_s": 0.0, "cpu_s": 0.0}, "revoked_gen")
                continue
            self._inflight, self._revoked = q, ""
            watch = asyncio.get_running_loop().create_task(self._watch(q))
            try:
                await self._one(q)
            except asyncio.CancelledError:
                # N1:关闭时还在算的那条也要有终止记录(同步落盘,取消期间不再 await)
                cur = self._inflight or q
                try:
                    self._write_sync(cur, None, "", {"wall_s": 0.0, "cpu_s": 0.0}, "closed")
                except Exception:
                    log.exception("影子终止记录写不了(不影响生产)")
                raise
            finally:
                watch.cancel()
                self._inflight, self._revoked = None, ""

    async def _watch(self, q: ShadowQuery) -> None:
        """在算期间:任务开始了 → 取消;身份探针变了(没走 offer 的换图 / 后端代次)→ 代次 +1。"""
        try:
            while self._inflight is q and not self._revoked:
                await asyncio.sleep(WATCH_S)
                if self._inflight is not q or self._revoked:
                    return
                try:
                    busy = bool(self.busy()) if self.busy is not None else False
                except Exception:  # noqa: BLE001
                    busy = True
                if busy:
                    self.stats["busy_cancel"] += 1
                    self._revoke("task_active")
                    return
                if self.probe is not None:
                    try:
                        now = tuple(self.probe())
                    except Exception:  # noqa: BLE001
                        continue
                    if now != self._key(q):
                        self.on_identity_change("probe_changed")
                        return
        except asyncio.CancelledError:
            return

    async def _one(self, q: ShadowQuery) -> None:
        from dataclasses import replace as _rep
        if q.attempt_deadline_ns is None:
            # 不经 offer 直接进来的(测试):此刻定下;正常路径在 offer 时已经定了
            now_ns = time.monotonic_ns()
            q = _rep(q, offer_mono_ns=q.offer_mono_ns or now_ns,
                     attempt_deadline_ns=self._attempt_deadline(q, now_ns))
        await self._one_q(q)
        raw = self._last_raw
        live = not self._revoked and q.gen == self.identity_gen
        # 升级看 worker 的结论(局部没找到)和身份有没有变;这一条证据算不算有效另记(不足照样记不足)
        if raw is not None and raw.escalate == "global" and q.level == "local" and live:
            self.stats["escalated"] += 1
            q2 = _rep(q, qid=f"{q.qid}/global", level="global", window=None,
                      window_trust_json="", purpose="recovery_global",
                      offer_mono_ns=time.monotonic_ns())
            await self._one_q(q2)
            live = not self._revoked and q.gen == self.identity_gen
        hist = q.qid in self._hist and not self._revoked
        if q.consistency_deg is not None and q.level == "global" and (live or hist):
            # 第 4 轮 B2:全局消歧之后,对生产候选做一致性检查(只描述,不给接受;同一个尝试截止)
            self.stats["consistency"] += 1
            q3 = _rep(q, qid=f"{q.qid}/consistency", level="consistency", window=None,
                      window_trust_json="", check_pose_deg=q.consistency_deg,
                      purpose="consistency", consistency_deg=None,
                      offer_mono_ns=time.monotonic_ns())
            if hist:
                self._hist.add(q3.qid)
            await self._one_q(q3)
        self._hist.discard(q.qid)
        self._hist.discard(f"{q.qid}/consistency")

    def _tree(self) -> dict[str, Any]:
        pid = getattr(self.provider, "pid", None)
        try:
            return proc_tree_usage(pid() if callable(pid) else None)
        except Exception:  # noqa: BLE001
            return {}

    async def _one_q(self, q: ShadowQuery) -> ShadowResult | None:
        self._last_raw = None                          # 每条查询重新算(提前返回的不残留上一条)
        if q.attempt_deadline_ns is not None and time.monotonic_ns() >= q.attempt_deadline_ns:
            # 第 4 轮 C2:整次尝试的截止已经过了(含排队):不另起查询
            self.stats["attempt_expired"] += 1
            await self._write(q, None, "", {"wall_s": 0.0, "cpu_s": 0.0}, "attempt_expired")
            return None
        t0, c0 = self._clock(), time.process_time()
        tr0 = self._tree()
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
        tr1 = self._tree()
        t1 = self._clock()
        cost: dict[str, Any] = {"wall_s": round(t1 - t0, 4),
                                "cpu_s": round(time.process_time() - c0, 4),
                                "t_in": round(t0, 6), "t_done": round(t1, 6)}
        if tr1 or tr0:
            # worker 整棵进程树(被杀的那次只剩杀之前的:记 tree_partial)
            cost["tree_cpu_s"] = round(tr1.get("cpu_s", 0.0) - tr0.get("cpu_s", 0.0), 3) \
                if tr0.get("pids") and tr1.get("pids") else None
            cost["tree_rss_mb"] = tr1.get("rss_mb", tr0.get("rss_mb"))
            cost["tree_pids"] = tr1.get("pids", 0)
            cost["tree_partial"] = not (tr0.get("pids") and tr1.get("pids"))
        if res is not None and not isinstance(res, ShadowResult):
            self.stats["error"] += 1
            res, err = None, f"提供者回的不是结果:{type(res).__name__}"
        discard = ""
        # 第 4 轮 C7 / C8:收结果这一刻**同步**再核一次身份(探针只是辅助,不替代事件;这里补上
        # 「探针间隔里没走钩子的变化」)。没有可靠的身份信号 → 证据不足,不假定连续。
        ident_now = "UNKNOWN"
        if self.probe is not None:
            try:
                ident_now = "VALID" if tuple(self.probe()) == self._key(q) else "CHANGED"
            except Exception:  # noqa: BLE001
                ident_now = "UNKNOWN"
        if self._revoked:
            discard = self._revoked                    # 撤销的:不管回了什么都不进对照
        elif q.qid in self._hist and q.gen != self.identity_gen:
            # N1:会话提交前冻结了输入的查询,提交后照原截止算完 —— 只归档,不当当前证据
            discard = "historical_commit"
        elif q.gen != self.identity_gen:
            discard = "revoked_gen"                    # 算的时候身份变过(哪怕又变回来)
            self.stats["revoked_gen"] += 1
        elif ident_now == "CHANGED":
            discard = "identity_changed_at_accept"
            self.stats["identity_changed_at_accept"] += 1
            self.on_identity_change("probe_at_accept")
        elif q.attempt_deadline_ns is not None and time.monotonic_ns() > q.attempt_deadline_ns:
            discard = "late_attempt"                   # 收到时整次尝试的截止已过
        elif res is not None and res.void:
            discard = res.void
        elif (*self._key(q), q.loc_session) != self._latest:
            discard = "superseded"                     # 算的时候换了图 / 换了会话:迟到,不进对照
            self.stats["superseded"] += 1
        elif ident_now != "VALID":
            discard = "identity_unverifiable"
            self.stats["identity_unverifiable"] += 1
        cost["identity_at_accept"] = ident_now
        await self._write(q, res, err, cost, discard)
        self._last_raw = res if discard in ("", "identity_unverifiable") else None
        return None if discard else res

    async def _write(self, q: ShadowQuery, res: ShadowResult | None, err: str,
                     cost: dict[str, float], discard: str) -> None:
        if q.map_dir not in self._manifests:
            try:
                self._manifests[q.map_dir] = await asyncio.to_thread(map_manifest, q.map_dir)
            except Exception:  # noqa: BLE001
                self._manifests[q.map_dir] = {"dir": q.map_dir, "error": "算不了"}
        await asyncio.to_thread(self.log.write, self._row(q, res, err, cost, discard))
        self.stats["written"] += 1

    def _write_sync(self, q: ShadowQuery, res: ShadowResult | None, err: str,
                    cost: dict[str, float], discard: str) -> None:
        self._manifests.setdefault(q.map_dir, {"dir": q.map_dir, "error": "没算(同步终止记录)"})
        self.log.write(self._row(q, res, err, cost, discard))
        self.stats["written"] += 1

    def _row(self, q: ShadowQuery, res: ShadowResult | None, err: str,
             cost: dict[str, float], discard: str) -> dict[str, Any]:
        sess_done = None
        if self.session_probe is not None:
            try:
                sess_done = self.session_probe()
            except Exception:  # noqa: BLE001
                sess_done = "?"
        row = {"query": asdict(q), "manifest": self._manifests[q.map_dir],
               "shadow": asdict(res) if res is not None else None, "shadow_error": err,
               "cost": cost, "discard": discard,
               "agree": "n/a" if discard else _agree(q, res),
               # 第 4 轮 C5:当前运行有效 / 同一尝试的历史诊断(身份变过、迟到)/ 作废
               "evidence_class": _evidence_class(discard),
               "gen_at_done": self.identity_gen, "session_at_done": sess_done,
               # N1:历史诊断不进当前定位、不进运动许可(影子本来就没有回写接口;这里写明)
               "current_use": "none" if discard else "shadow_only"}
        return row

    async def close(self) -> None:
        self._closed = True
        for q in self._q:                              # N1:关的时候还在排队的也写终止记录
            self._terminal(q, "closed")
        self._q.clear()
        if self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)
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


_HISTORICAL = ("revoked_gen", "revoked_map", "revoked_session", "revoked_before_offer",
               "superseded", "identity_changed_at_accept", "late_attempt", "late",
               "historical_commit")


def _input_frozen(q: ShadowQuery) -> bool:
    """N1:这条查询的输入在快照时已经定死 —— 有对齐好的采集时刻(worker 只取这个时刻**及以前**的
    帧和里程,取不到就作废,不会拿之后的数据补)和 D81 地图身份。没对齐 / 没身份的 → 不算冻结。"""
    return q.capture_sensor_ns is not None and q.map_identity is not None


def _evidence_class(discard: str) -> str:
    """第 4 轮 C5:``current_run``(当前运行有效证据)/ ``historical_diagnostic``
    (身份变过、迟到:只存档,不作为新会话的有效证据)/ ``void``(没算 / 作废 / 证据不足)。"""
    if not discard:
        return "current_run"
    if discard in _HISTORICAL or discard.startswith("revoked_gen:"):
        return "historical_diagnostic"
    return "void"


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
