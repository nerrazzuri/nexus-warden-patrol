"""U3 的三个候选源。每个源都回 :class:`SourceRun`:候选、搜索范围、搜索是否完整、失败原因、耗时。

- **T1** 生产二维全图搜索:``nexwar_agent.globalloc.Matcher.search`` + ``decide``,原样调用(当前检出的
  生产代码,不是研究副本)。
- **T3** 2.5D 高程相关(研究代理,移植自研究线 ``p0/run_methods.py`` 的 ``Elev``,参数冻结):
  地面以上 ≤ 2.5 m 的最高点栅格(0.3 m),5° 一档,FFT 掩码 SSD,σ = 0.6,前 12、相互隔 2 m / 20°。
- **T5** 3D-BBS(上游 KOKIAOKI/3d_bbs @ ``41529a3``,MIT,CPU 版):常驻子进程 ``bbs_cli``
  (研究线同一份源码,``native/bbs_cli.cpp``),地图体素金字塔每张图建一次,查询走 stdin。

搜索完整性(``complete``)和候选召回是两回事:完整只说「这个源按它的范围搜完了」,不说对不对。
"""
from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from nexwar_loc3d.mapmodel import HS, RES, MapModel, T_xyyaw, voxel, wrap_deg

RES3 = 0.3
HCAP = 2.5
T3_SIGMA = 0.6
T3_RADIUS = 30.0
YAWS = np.arange(-180, 180, 5.0)
TOPK = 12


@dataclass
class SourceRun:
    name: str
    ran: bool = False
    complete: bool = False           # 按自己的范围搜完了(没超时、没出错、没被截断)
    status: str = "NOT_RUN"          # OK / EMPTY / TIMEOUT / ERROR / NOT_RUN / SKIPPED
    reason: str = ""
    search_range: dict[str, Any] = field(default_factory=dict)
    cands: list[np.ndarray] = field(default_factory=list)   # 4 × 4 初值
    native: dict[str, Any] = field(default_factory=dict)    # 源自己的分数、判定(只记)
    t_s: float = 0.0
    proxy: bool = False


# ------------------------------------------------------------------ T1:生产二维
class T1Prod2D:
    def __init__(self, map_dir: str | Path) -> None:
        from nexwar_agent import globalloc as G
        self.G = G
        self.m = G.Matcher.from_dir(Path(map_dir))

    def run(self, mm: MapModel, wall: list[tuple[float, float]]) -> SourceRun:
        r = SourceRun("T1", ran=True, search_range={"kind": "whole_map_2d", "map": "floor/wall"})
        t0 = time.time()
        try:
            cands = self.m.search(wall)
        except self.G.GlobalLocError as e:
            r.status, r.reason, r.t_s = "ERROR", f"GlobalLocError: {e}"[:200], time.time() - t0
            return r
        best, why = self.G.decide(cands)
        r.t_s = time.time() - t0
        r.cands = [mm.T_of(c.x, c.y, math.degrees(c.yaw)) for c in cands]
        r.complete = True
        r.status = "OK" if r.cands else "EMPTY"
        if not r.cands:
            r.reason = "生产二维搜索没有候选(零候选,R62 A 轴)"
        r.native = {"decide_accept": best is not None, "decide_why": str(why)[:120],
                    "top": [[round(c.x, 2), round(c.y, 2), round(math.degrees(c.yaw), 1),
                             round(c.fit, 3)] for c in cands[:6]],
                    "wall_pts": len(wall)}
        return r

    def verify2d(self, wall: list[tuple[float, float]], pose: tuple[float, float, float]
                 ) -> dict[str, Any]:
        """生产 ``GlobalLocVerifier.verify`` 在一个位姿上(只记,不作接受条件)。"""
        import asyncio

        from nexwar_agent import prior_verify as PV
        m = self.m

        class _GL:
            ready, map_key = True, ("loc3d", "map")

            def scan_ref(self) -> tuple[float, float, float]:
                return (0.0, 0.0, 0.0)

            def scan(self, since: float = -math.inf) -> list[tuple[float, float]]:
                return wall

            def still_valid(self, ref: Any, odom: Any = None) -> bool:
                return True

            async def fits(self, pts: Any, poses: Any) -> list[float]:
                return [m.fit(pts, p) for p in poses]

            async def locate(self, pts: Any) -> Any:
                return m.search(pts)

        class _RT:
            globalloc = _GL()

        v = asyncio.run(PV.GlobalLocVerifier(_RT()).verify(tuple(pose)))
        return {"ok": bool(v.ok), "ambiguous": bool(v.ambiguous), "why": str(v.why)[:120],
                "fit": v.detail.get("fit"), "near_fit": v.detail.get("near_fit")}


# ------------------------------------------------------------------ T3:高程(研究代理)
class T3Elev:
    """移植自研究线 ``Elev``(逐行对照;参数冻结)。

    全图实例(复现模式和工程全局)与**窗口实例**(工程局部,:meth:`window`)用同一套打分:窗口实例把
    地图栅格裁到「窗口 + 查询半径」再做 FFT,窗口内每格的分数和全图实例**逐格相同**(有测试),
    只在窗口内取前 K(不会被窗口外的高分挤掉)。"""

    def __init__(self, m: MapModel) -> None:
        P = m.P3
        lo = m.origin
        shape = tuple(int(v) for v in np.ceil((P[:, :2].max(0) + 2 - lo) / RES3).astype(int))
        ij = np.floor((P[:, :2] - lo) / RES3).astype(int)
        ok = (ij >= 0).all(1) & (ij[:, 0] < shape[0]) & (ij[:, 1] < shape[1])
        ij, z = ij[ok], P[ok, 2]
        gi = np.clip(np.floor((lo + (ij + 0.5) * RES3 - m.origin) / RES).astype(int), 0,
                     np.array(m.G.shape) - 1)
        h = z - m.G[gi[:, 0], gi[:, 1]]
        low = h <= HCAP
        h = np.clip(h[low], 0.0, HCAP)
        H = np.full(shape, -1.0)
        np.maximum.at(H, (ij[low, 0], ij[low, 1]), h)
        M = (H >= 0).astype(np.float64)
        Hm = np.where(H >= 0, H, 0.0)
        gx = lo[0] + (np.arange(shape[0]) + 0.5) * RES3
        gy = lo[1] + (np.arange(shape[1]) + 0.5) * RES3
        valid = np.array([[m.floor_free(x, y) for y in gy] for x in gx])
        self._setup(np.asarray(lo, float), M, Hm, gx, gy, valid)
        self.crop: tuple[int, int, int, int] | None = None

    def _setup(self, lo: np.ndarray, M: np.ndarray, Hm: np.ndarray, gx: np.ndarray,
               gy: np.ndarray, valid: np.ndarray) -> None:
        self.lo = lo
        self.shape = M.shape
        self.M, self.Hm, self.gx, self.gy, self.valid = M, Hm, gx, gy, valid
        self.R = int(math.ceil(T3_RADIUS / RES3))
        self.K = 2 * self.R + 1
        self.fs = (self.shape[0] + self.K - 1, self.shape[1] + self.K - 1)
        self.FM = np.fft.rfft2(self.M, s=self.fs)
        self.FMh = np.fft.rfft2(self.M * Hm, s=self.fs)
        self.FMh2 = np.fft.rfft2(self.M * Hm * Hm, s=self.fs)

    def window(self, cx: float, cy: float, radius: float) -> T3Elev:
        """裁出「窗口 + 查询半径」的子实例(窗口内各格分数与全图相同)。"""
        pad = radius + T3_RADIUS + RES3
        i0 = max(0, int(math.floor((cx - pad - self.lo[0]) / RES3)))
        i1 = min(self.shape[0], int(math.ceil((cx + pad - self.lo[0]) / RES3)) + 1)
        j0 = max(0, int(math.floor((cy - pad - self.lo[1]) / RES3)))
        j1 = min(self.shape[1], int(math.ceil((cy + pad - self.lo[1]) / RES3)) + 1)
        sub = object.__new__(T3Elev)
        if i1 <= i0 or j1 <= j0:
            i0, i1, j0, j1 = 0, 1, 0, 1
        sub._setup(self.lo + np.array([i0, j0]) * RES3, self.M[i0:i1, j0:j1],
                   self.Hm[i0:i1, j0:j1], self.gx[i0:i1], self.gy[j0:j1],
                   self.valid[i0:i1, j0:j1])
        sub.crop = (i0, i1, j0, j1)
        return sub

    def search(self, Q: np.ndarray, *, yaws: np.ndarray = YAWS, topk: int = TOPK,
               sigma: float = T3_SIGMA, deadline: float | None = None,
               expired: Any = None, cell_mask: np.ndarray | None = None
               ) -> tuple[list[tuple[float, float, float, float]], int]:
        """→ (候选 (x, y, 航向度, 分数),实际搜完的航向档数)。截止到了就停在航向档边界。

        ``deadline``(墙钟秒)只给复现模式;工程模式传 ``expired()``(单调截止)。``cell_mask``:
        只在为真的格上出候选(窗口)。"""
        h = np.clip(Q[:, 2] + HS, 0.0, HCAP)
        keep = (np.hypot(Q[:, 0], Q[:, 1]) <= T3_RADIUS) & (Q[:, 2] + HS <= HCAP)
        Q, h = Q[keep], h[keep]
        R, K = self.R, self.K

        def g(A: np.ndarray) -> np.ndarray:
            return np.fft.rfft2(A[::-1, ::-1], s=self.fs)

        def cut(F: np.ndarray) -> np.ndarray:
            return np.fft.irfft2(F, s=self.fs)[R:R + self.shape[0], R:R + self.shape[1]]

        out = []
        done = []
        for yaw in yaws:
            if deadline is not None and time.time() > deadline:
                break
            if expired is not None and expired():
                break
            c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
            rr = Q[:, :2] @ np.array([[c, s], [-s, c]])
            kij = np.floor(rr / RES3).astype(int) + R
            ok = (kij >= 0).all(1) & (kij < K).all(1)
            Hq = np.full((K, K), -1.0)
            np.maximum.at(Hq, (kij[ok, 0], kij[ok, 1]), h[ok])
            Mq = (Hq >= 0).astype(np.float64)
            Hq = np.where(Hq >= 0, Hq, 0.0)
            nq = max(Mq.sum(), 1.0)
            ov = cut(self.FM * g(Mq))
            ssd = cut(self.FM * g(Mq * Hq * Hq)) + cut(self.FMh2 * g(Mq)) \
                - 2 * cut(self.FMh * g(Mq * Hq))
            msd = np.maximum(ssd, 0) / np.maximum(ov, 1.0)
            sc = (ov / nq) * np.exp(-msd / sigma ** 2)
            sc[~self.valid] = -1
            if cell_mask is not None:
                sc[~cell_mask] = -1
            out.append(sc)
            done.append(float(yaw))
        if not out:
            return [], 0
        A = np.stack(out)
        hyps: list[tuple[float, float, float, float]] = []
        for flat in np.argsort(A.ravel())[::-1]:
            k, i, j = np.unravel_index(flat, A.shape)
            if cell_mask is not None and A[k, i, j] < 0:
                break                                   # 窗口模式:剩下的都是不可通行 / 窗口外
            x, y, yw = float(self.gx[i]), float(self.gy[j]), float(done[k])
            if all(math.hypot(x - q[0], y - q[1]) > 2.0 or abs(wrap_deg(yw - q[2])) > 20
                   for q in hyps):
                hyps.append((x, y, yw, float(A[k, i, j])))
            if len(hyps) >= topk:
                break
        return hyps, len(done)

    def run(self, mm: MapModel, Q: np.ndarray, deadline: float | None = None) -> SourceRun:
        r = SourceRun("T3", ran=True, proxy=True,
                      search_range={"kind": "whole_map_elev", "res_m": RES3,
                                    "yaw_step_deg": 5.0, "radius_m": T3_RADIUS, "hcap_m": HCAP})
        t0 = time.time()
        hyps, n_yaw = self.search(Q, deadline=deadline)
        r.t_s = time.time() - t0
        r.search_range["yaw_bins_done"] = n_yaw
        r.search_range["yaw_bins_total"] = len(YAWS)
        r.complete = n_yaw == len(YAWS)
        r.cands = [mm.T_of(x, y, yw) for (x, y, yw, _s) in hyps]
        r.native = {"top": [[round(x, 2), round(y, 2), yw, round(s, 3)]
                            for (x, y, yw, s) in hyps[:6]]}
        if not r.complete:
            r.status, r.reason = "TIMEOUT", f"截止到了,航向只搜了 {n_yaw}/{len(YAWS)} 档"
        else:
            r.status = "OK" if r.cands else "EMPTY"
        return r


    def run_eng(self, mm: MapModel, Q: np.ndarray, budget: Any, window: Any = None
                ) -> SourceRun:
        """工程模式:单调截止;有 ``window`` 时**候选生成本身**只在窗口里(位置圆 + 航向档)。"""
        if window is None:
            core, mask, yaws = self, None, YAWS
            rng: dict[str, Any] = {"kind": "whole_map_elev"}
        else:
            core = self.window(window.x, window.y, window.radius_m)
            X, Y = np.meshgrid(core.gx, core.gy, indexing="ij")
            mask = np.hypot(X - window.x, Y - window.y) <= window.radius_m
            yaws = np.array([y for y in YAWS
                             if abs(wrap_deg(y - window.yaw_deg)) <= window.yaw_half_deg + 2.5])
            rng = {"kind": "local_elev", "window": {"x": window.x, "y": window.y,
                                                    "radius_m": window.radius_m,
                                                    "yaw_deg": window.yaw_deg,
                                                    "yaw_half_deg": window.yaw_half_deg},
                   "cells_in_window": int(mask.sum())}
        rng.update(res_m=RES3, yaw_step_deg=5.0, radius_m=T3_RADIUS, hcap_m=HCAP)
        r = SourceRun("T3", ran=True, proxy=True, search_range=rng)
        t0 = time.monotonic()
        if len(yaws) == 0 or (mask is not None and not mask.any()):
            r.complete, r.status, r.reason = True, "EMPTY", "窗口里没有格 / 航向档"
            return r
        hyps, n_yaw = core.search(Q, yaws=yaws, expired=budget.expired, cell_mask=mask)
        r.t_s = time.monotonic() - t0
        r.search_range["yaw_bins_done"] = n_yaw
        r.search_range["yaw_bins_total"] = int(len(yaws))
        r.complete = n_yaw == len(yaws)
        r.cands = [mm.T_of(x, y, yw) for (x, y, yw, _s) in hyps]
        r.native = {"top": [[round(x, 2), round(y, 2), yw, round(s, 3)]
                            for (x, y, yw, s) in hyps[:6]]}
        if not r.complete:
            r.status, r.reason = "TIMEOUT", f"截止到了,航向只搜了 {n_yaw}/{len(yaws)} 档"
        else:
            r.status = "OK" if r.cands else "EMPTY"
        return r


# ------------------------------------------------------------------ T5:3D-BBS 常驻子进程
BBS_RES, BBS_LEVELS, BBS_PCT, BBS_RP_DEG = 1.0, 6, 0.5, 2.0


class T5Bbs:
    """``bbs_cli MAP /dev/stdin ...``:地图体素金字塔建一次,之后每次写一个查询块、读一行 JSON。

    超时由 3D-BBS 自己的 ``timeout_ms`` 管(搜索不完整 → ``timeout: true``);子进程坏了 / 读不到
    结果 → 杀掉,下次重起(不会把旧结果给新查询:按顺序一问一答,出错就整个换掉)。"""

    def __init__(self, cli: str | Path, mm: MapModel, cache: Path, *, threads: int = 4) -> None:
        self.cli, self.threads = str(cli), int(threads)
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.map_bin = self.cache / f"bbs_map_{mm.digest[:16]}.bin"
        if not self.map_bin.exists():
            tmp = self.map_bin.with_suffix(".tmp")
            tmp.write_bytes(voxel(mm.P3, 0.2).astype(np.float32).tobytes())
            os.replace(tmp, self.map_bin)
        self._p: subprocess.Popen[bytes] | None = None
        self._tmo_ms: int | None = None
        self.build_ms: float | None = None

    def _start(self, tmo_ms: int) -> subprocess.Popen[bytes]:
        if self._p is not None and self._p.poll() is None and self._tmo_ms == tmo_ms:
            return self._p
        self.close()
        self._p = subprocess.Popen(
            [self.cli, str(self.map_bin), "/dev/stdin", str(BBS_RES), str(BBS_LEVELS),
             str(BBS_PCT), str(tmo_ms), str(self.threads), str(BBS_RP_DEG)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._tmo_ms = tmo_ms
        threading.Thread(target=self._drain_err, args=(self._p,), daemon=True).start()
        return self._p

    def _drain_err(self, p: subprocess.Popen[bytes]) -> None:
        assert p.stderr is not None
        for line in p.stderr:
            s = line.decode("utf-8", "replace").strip()
            if s.startswith("{") and "build_ms" in s:
                try:
                    self.build_ms = float(json.loads(s)["build_ms"])
                except (ValueError, KeyError):
                    pass

    def close(self) -> None:
        p, self._p = self._p, None
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(5)

    def run(self, mm: MapModel, Q: np.ndarray, *, tmo_ms: int = 20000,
            hard_s: float | None = None) -> SourceRun:
        r = SourceRun("T5", ran=True,
                      search_range={"kind": "whole_map_3d_bbs", "min_level_res_m": BBS_RES,
                                    "levels": BBS_LEVELS, "score_pct": BBS_PCT,
                                    "roll_pitch_deg": BBS_RP_DEG, "yaw": "full",
                                    "timeout_ms": tmo_ms, "upstream": "KOKIAOKI/3d_bbs@41529a3"})
        Qv = voxel(Q[np.hypot(Q[:, 0], Q[:, 1]) <= 40.0], 0.5).astype(np.float32)
        t0 = time.time()
        try:
            p = self._start(tmo_ms)
            assert p.stdin is not None and p.stdout is not None
            p.stdin.write(struct.pack("<i", len(Qv)) + Qv.tobytes())
            p.stdin.flush()
            line = _readline_timeout(p, hard_s if hard_s is not None else tmo_ms / 1000 + 60)
        except Exception as exc:  # noqa: BLE001 - 源失败:如实记,换掉进程
            self.close()
            r.status, r.reason, r.t_s = "ERROR", f"{type(exc).__name__}: {exc}"[:200], \
                time.time() - t0
            return r
        r.t_s = time.time() - t0
        if line is None:
            self.close()
            r.status, r.reason = "TIMEOUT", "bbs_cli 没在硬时限内回结果(进程已换)"
            return r
        b = json.loads(line)
        Tb = np.array(b["T"], dtype=float).reshape(4, 4)
        r.native = {"ok": bool(b["ok"]), "score_pct": b.get("score_pct"),
                    "timeout": bool(b.get("timeout")), "ms": b.get("ms"),
                    "pose": [round(v, 2) for v in T_xyyaw(Tb)], "build_ms": self.build_ms}
        r.complete = not bool(b.get("timeout"))
        r.cands = [Tb] if b["ok"] else []
        if b.get("timeout"):
            r.status, r.reason = "TIMEOUT", "3D-BBS 自己的搜索超时(分支定界没搜完)"
        elif not b["ok"]:
            r.status, r.reason = "EMPTY", "3D-BBS 没有达到分数比例的解"
        else:
            r.status = "OK"
        return r


def _readline_timeout(p: subprocess.Popen[bytes], seconds: float) -> str | None:
    """读一行 JSON 结果(跳过非 JSON 行);到时限回 None。"""
    import select
    assert p.stdout is not None
    end = time.time() + seconds
    buf = b""
    fd = p.stdout.fileno()
    while time.time() < end:
        rl, _, _ = select.select([fd], [], [], max(0.0, min(1.0, end - time.time())))
        if not rl:
            if p.poll() is not None:
                raise RuntimeError(f"bbs_cli 退出了(返回 {p.returncode})")
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            raise RuntimeError("bbs_cli 输出关了")
        buf += chunk
        while b"\n" in buf:
            ln, buf = buf.split(b"\n", 1)
            s = ln.decode("utf-8", "replace").strip()
            if s.startswith("{"):
                return s
    return None


# ------------------------------------------------------------------ T5(工程):窗口 + 单调截止
#: 余量:BBS 自己的超时比剩余时间早这么多,留给读结果 / 精配
T5_MARGIN_S = 0.3
#: 剩余不到这么多就不跑 T5(记 NOT_RUN(deadline),**不补时**)
T5_MIN_S = 0.5


class T5BbsWin:
    """``bbs_cli2``(``native/bbs_cli2.cpp``):每个查询自带搜索范围(全图 / 窗口外接框 + 航向区间)和
    超时。等待**以单调截止封顶**:到点没回 → 杀掉进程(清理),本源记 TIMEOUT —— 不再有
    「超时 + 60 s」的等待。冻结的 ``bbs_cli`` 只给复现模式。"""

    def __init__(self, cli: str | Path, mm: MapModel, cache: Path, *, threads: int = 4) -> None:
        self.cli, self.threads = str(cli), int(threads)
        self.cache = Path(cache)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.map_bin = self.cache / "bbs_map.bin"
        if not self.map_bin.exists():
            tmp = self.map_bin.with_suffix(f".tmp{os.getpid()}")
            tmp.write_bytes(voxel(mm.P3, 0.2).astype(np.float32).tobytes())
            os.replace(tmp, self.map_bin)
        self._p: subprocess.Popen[bytes] | None = None
        self.build_ms: float | None = None
        self.killed = 0

    def _start(self) -> subprocess.Popen[bytes]:
        if self._p is not None and self._p.poll() is None:
            return self._p
        self.close()
        self._p = subprocess.Popen(
            [self.cli, str(self.map_bin), str(BBS_RES), str(BBS_LEVELS), str(BBS_PCT),
             str(self.threads), str(BBS_RP_DEG)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        threading.Thread(target=self._drain_err, args=(self._p,), daemon=True).start()
        return self._p

    def _drain_err(self, p: subprocess.Popen[bytes]) -> None:
        assert p.stderr is not None
        for line in p.stderr:
            s = line.decode("utf-8", "replace").strip()
            if s.startswith("{") and "build_ms" in s:
                try:
                    self.build_ms = float(json.loads(s)["build_ms"])
                except (ValueError, KeyError):
                    pass

    def close(self) -> None:
        p, self._p = self._p, None
        if p is not None and p.poll() is None:
            p.kill()
            p.wait(5)
            self.killed += 1

    def run(self, mm: MapModel, Q: np.ndarray, budget: Any, window: Any = None,
            cap_ms: int = 20000) -> SourceRun:
        left = budget.left_s()
        tmo_ms = int(min(cap_ms, (left - T5_MARGIN_S) * 1000))
        if window is None:
            rng: dict[str, Any] = {"kind": "whole_map_3d_bbs", "yaw": "full"}
            box = (0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        else:
            import math as _m
            y0 = _m.radians(window.yaw_deg - window.yaw_half_deg)
            y1 = _m.radians(window.yaw_deg + window.yaw_half_deg)
            box = (1, window.x - window.radius_m, window.y - window.radius_m,
                   window.x + window.radius_m, window.y + window.radius_m, y0, y1)
            rng = {"kind": "local_3d_bbs_box", "window": {
                "x": window.x, "y": window.y, "radius_m": window.radius_m,
                "yaw_deg": window.yaw_deg, "yaw_half_deg": window.yaw_half_deg},
                "note": "BBS 搜外接方框 + 航向区间;精配后再按圆窗核"}
        rng.update(min_level_res_m=BBS_RES, levels=BBS_LEVELS, score_pct=BBS_PCT,
                   roll_pitch_deg=BBS_RP_DEG, timeout_ms=tmo_ms,
                   upstream="KOKIAOKI/3d_bbs@41529a3", cli="bbs_cli2")
        r = SourceRun("T5", ran=True, search_range=rng)
        if tmo_ms < T5_MIN_S * 1000:
            r.ran, r.status = False, "NOT_RUN"
            r.reason = f"剩余 {left:.2f} s 不够跑 T5(不补时)"
            return r
        Qv = voxel(Q[np.hypot(Q[:, 0], Q[:, 1]) <= 40.0], 0.5).astype(np.float32)
        hdr = struct.pack("<iii", len(Qv), box[0], tmo_ms) + struct.pack("<6d", *box[1:])
        t0 = time.monotonic()
        try:
            p = self._start()
            assert p.stdin is not None and p.stdout is not None
            p.stdin.write(hdr + Qv.tobytes())
            p.stdin.flush()
            line = _readline_until(p, budget)
        except Exception as exc:  # noqa: BLE001 - 源失败:如实记,换掉进程
            self.close()
            r.status, r.reason, r.t_s = "ERROR", f"{type(exc).__name__}: {exc}"[:200], \
                time.monotonic() - t0
            return r
        r.t_s = time.monotonic() - t0
        if line is None:
            self.close()                                # 清理:不延长结果有效期
            r.status, r.reason = "TIMEOUT", "整体截止到了 bbs_cli2 还没回(进程已杀)"
            return r
        b = json.loads(line)
        Tb = np.array(b["T"], dtype=float).reshape(4, 4)
        r.native = {"ok": bool(b["ok"]), "score_pct": b.get("score_pct"),
                    "timeout": bool(b.get("timeout")), "ms": b.get("ms"),
                    "pose": [round(v, 2) for v in T_xyyaw(Tb)], "build_ms": self.build_ms}
        r.complete = not bool(b.get("timeout"))
        r.cands = [Tb] if b["ok"] else []
        if b.get("timeout"):
            r.status, r.reason = "TIMEOUT", "3D-BBS 自己的搜索超时(分支定界没搜完)"
        elif not b["ok"]:
            r.status, r.reason = "EMPTY", "3D-BBS 在范围内没有达到分数比例的解"
        else:
            r.status = "OK"
        return r


def _readline_until(p: subprocess.Popen[bytes], budget: Any) -> str | None:
    """读一行 JSON(跳过非 JSON 行);等待以 ``budget`` 的单调截止封顶,到点回 None。"""
    import select
    assert p.stdout is not None
    buf = b""
    fd = p.stdout.fileno()
    while True:
        left = budget.left_s()
        if left <= 0:
            return None
        rl, _, _ = select.select([fd], [], [], min(0.5, left))
        if not rl:
            if p.poll() is not None:
                raise RuntimeError(f"bbs_cli2 退出了(返回 {p.returncode})")
            continue
        chunk = os.read(fd, 65536)
        if not chunk:
            raise RuntimeError("bbs_cli2 输出关了")
        buf += chunk
        while b"\n" in buf:
            ln, buf = buf.split(b"\n", 1)
            s = ln.decode("utf-8", "replace").strip()
            if s.startswith("{"):
                return s
