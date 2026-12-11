"""点云来源:按**采集身份**(机器人钟的里程报文头时间)取一个窗口的雷达帧和里程。

- :class:`BagSource`:录包(离线回放机);对齐做法同 D63(在录包里找报文头时间相同的那一条里程,
  ±2 ms、要唯一)。
- :class:`RingSource`:在线(机器人上,worker 自己订阅雷达和里程,**不经代理复制点云**)。有界环形
  缓冲(按时间和帧数),入口就把负时间戳、重发(同一报文头)、乱序、序号跳号记下来并丢掉坏帧。

两边都回同一种 :class:`~nexwar_loc3d.query.Capture`,完整性事实写在 ``integrity`` 里;来源只描述
事实,判定在 :mod:`nexwar_loc3d.evidence`。
"""
from __future__ import annotations

import bisect
import math
import threading
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from nexwar_loc3d.query import Capture, Frame, OdomSample

ODOM_TOPIC = "/odom/mc_odom"
LIDAR_TOPIC = "/front_lidar"
NOMINAL_PERIOD_S = 0.1


def mount_of(map_dir: str | Path) -> Any:
    from nexwar_localizer.frames import Frames
    from nexwar_localizer.obstacles import Mount
    return Mount.from_frames(Frames.load(Path(map_dir) / "frames.json"))


def content_digest(pts: np.ndarray) -> str:
    """点云内容摘要(只用来发现「同内容、新时间戳」;**不是**冻结的证明)。"""
    import hashlib
    a = np.ascontiguousarray(np.asarray(pts, dtype=np.float32))
    return hashlib.blake2b(a.tobytes(), digest_size=16).hexdigest()


def observed_facts(frames: list[Frame]) -> dict[str, Any]:
    """SRC-02:旁听节点 ``observed`` 级身份的事实(只说明话题上帧在前进;不是物理采集证明)。"""
    ob = [f.observed for f in frames]
    out: dict[str, Any] = {"n_with": sum(o is not None for o in ob), "n": len(frames)}
    if not frames or any(o is None for o in ob):
        out["available"] = False
        return out
    keys = {(o.get("sensor_id"), o.get("producer"), o.get("epoch")) for o in ob}
    seqs = [o.get("seq") for o in ob]
    gaps = sum(max(0, b - a - 1) for a, b in zip(seqs, seqs[1:], strict=False)
               if isinstance(a, int) and isinstance(b, int))
    back = sum(1 for a, b in zip(seqs, seqs[1:], strict=False)
               if isinstance(a, int) and isinstance(b, int) and b <= a)
    lvl = "observed" if all(o.get("level") == "observed" for o in ob) else "unknown"
    out.update(available=True, level=lvl, producers=len(keys), seq_gaps=gaps,
               seq_not_increasing=back)
    return out


def native_facts(frames: list[Frame]) -> dict[str, Any]:
    """原生采集身份(驱动给的传感器序号 / 硬件时间 / 驱动启动号)的事实;
    没有就记 ``available: False``。"""
    nat = [f.native for f in frames]
    if not frames or any(n is None for n in nat):
        return {"available": False, "n_with": sum(n is not None for n in nat)}
    seqs = [n.get("sensor_seq") for n in nat]
    hws = [n.get("hw_stamp_ns") for n in nat]
    boots = {n.get("driver_boot") for n in nat}
    restamp = sum(1 for a, b, fa, fb in zip(hws, hws[1:], frames, frames[1:], strict=False)
                  if a is not None and a == b and fb.stamp_ns != fa.stamp_ns)
    seq_back = sum(1 for a, b in zip(seqs, seqs[1:], strict=False)
                   if a is not None and b is not None and b <= a)
    return {"available": True, "restamped": restamp, "sensor_seq_not_increasing": seq_back,
            "driver_boots": len(boots),
            "clock_verified": all(n.get("clock_verified") is True for n in nat),
            "fields_missing": sum(
                1 for n in nat if n.get("sensor_seq") is None or n.get("hw_stamp_ns") is None)}


def frame_integrity(frames: list[Frame], t0: int, t1: int, *, period_s: float = NOMINAL_PERIOD_S
                    ) -> dict[str, Any]:
    """窗口里帧的时间事实:帧数、期望帧数、最大间隔(含两头)、序号跳号、同内容重发、原生身份。"""
    ts = [f.stamp_ns for f in frames]
    gaps = [(b - a) / 1e9 for a, b in zip([t0, *ts], [*ts, t1], strict=True)] if ts else \
        [(t1 - t0) / 1e9]
    seqs = [f.seq for f in frames if f.seq is not None]
    seq_gaps = sum(max(0, b - a - 1) for a, b in zip(seqs, seqs[1:], strict=False))
    cs = [f.content for f in frames]
    repeats = sum(1 for a, b in zip(cs, cs[1:], strict=False) if a is not None and a == b)
    return {"n_frames": len(frames),
            "expected_frames": int(round((t1 - t0) / 1e9 / period_s)),
            "max_gap_s": round(max(gaps), 4), "seq_gaps": int(seq_gaps),
            "period_s": period_s, "content_repeats": int(repeats),
            "content_hashed": sum(c is not None for c in cs), "native": native_facts(frames),
            "observed": observed_facts(frames)}


# ------------------------------------------------------------------ 录包
class BagSource:
    def __init__(self, bag: str | Path, *, lidar_topic: str = LIDAR_TOPIC,
                 odom_topic: str = ODOM_TOPIC) -> None:
        self.bag = str(bag)
        self.lidar_topic, self.odom_topic = lidar_topic, odom_topic
        self._hdr: list[tuple[int, int]] | None = None

    def _reader(self) -> Any:
        from rosbags.highlevel import AnyReader
        from rosbags.typesys import Stores, get_typestore
        return AnyReader([Path(self.bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE))

    def header_index(self) -> list[tuple[int, int]]:
        if self._hdr is None:
            out = []
            with self._reader() as rd:
                cs = [c for c in rd.connections if c.topic == self.odom_topic]
                for c, t, raw in rd.messages(connections=cs):
                    h = rd.deserialize(raw, c.msgtype).header.stamp
                    out.append((h.sec * 10**9 + h.nanosec, int(t)))
            out.sort()
            self._hdr = out
        return self._hdr

    def align(self, hdr_ns: int, tol_ns: int = 2_000_000) -> tuple[int | None, str]:
        idx = self.header_index()
        i = bisect.bisect_left(idx, (hdr_ns - tol_ns, -1))
        hits = []
        while i < len(idx) and idx[i][0] <= hdr_ns + tol_ns:
            hits.append(idx[i])
            i += 1
        if not hits:
            return None, "录包里没有这个报文头时间的里程"
        if len({h for h, _ in hits}) > 1:
            return None, "这个时间附近有几条里程,对不准是哪一条"
        return hits[-1][1], ""

    def capture(self, t_ns: int, t_kind: str, local_s: float, map_dir: str
                ) -> tuple[Capture | None, str, str]:
        from nexwar_localizer.build import cloud_xyz
        integ: dict[str, Any] = {"t_kind": t_kind, "t_req_ns": t_ns}
        if t_kind == "odom_header":
            bt, why = self.align(t_ns)
            integ["bag_ns"] = bt
            if bt is None:
                return None, "unaligned", why
            t_ns = bt
        t0 = t_ns - int(local_s * 1e9)
        od: list[OdomSample] = []
        frames: list[Frame] = []
        hdr_neg = dup = 0
        last_hdr: int | None = None
        mount = mount_of(map_dir)
        with self._reader() as rd:
            co = [c for c in rd.connections if c.topic == self.odom_topic]
            for c, t, raw in rd.messages(connections=co, start=t0, stop=t_ns + 1):
                m = rd.deserialize(raw, c.msgtype)
                p, q = m.pose.pose.position, m.pose.pose.orientation
                yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
                od.append(OdomSample(int(t), float(p.x), float(p.y), yaw))
            cl = [c for c in rd.connections if c.topic == self.lidar_topic]
            for c, t, raw in rd.messages(connections=cl, start=t0, stop=t_ns + 1):
                m = rd.deserialize(raw, c.msgtype)
                h = m.header.stamp
                hn = h.sec * 10**9 + h.nanosec
                if h.sec < 0:
                    hdr_neg += 1
                    continue
                if last_hdr is not None and hn == last_hdr:
                    dup += 1
                    continue
                last_hdr = hn
                pl = np.asarray(cloud_xyz(m), dtype=float)
                pl = pl[np.isfinite(pl).all(1)]
                frames.append(Frame(stamp_ns=int(t), pts=mount.to_base(pl), recv_ns=int(t),
                                    content=content_digest(pl)))
        integ.update(frame_integrity(frames, t0, t_ns))
        integ.update(neg_stamps=hdr_neg, resends=dup, reordered=0, clock="bag")
        cap = Capture(source=f"bag:{Path(self.bag).name}", t_end_ns=t_ns, local_s=local_s,
                      frames=frames, odom=od, integrity=integ)
        return cap, "", ""


# ------------------------------------------------------------------ 在线环形缓冲
class RingSource:
    """线程安全。存**雷达系**点(取窗口时按请求地图的安装外参转机体系)。

    ``keep_s`` 秒 / ``max_frames`` 帧,先到哪个按哪个丢旧的。"""

    def __init__(self, *, keep_s: float = 6.0, max_frames: int = 80,
                 period_s: float = NOMINAL_PERIOD_S) -> None:
        self.keep_ns = int(keep_s * 1e9)
        self.max_frames = int(max_frames)
        self.period_s = period_s
        self._lk = threading.Lock()
        self._frames: deque[Frame] = deque()
        self._odom: deque[OdomSample] = deque()
        self.stats = {"frames": 0, "neg_stamps": 0, "resends": 0, "reordered": 0,
                      "odom": 0, "odom_bad": 0, "evicted": 0}
        #: 每个异常的报文头时间(只留最近的),供窗口完整性用
        self._bad: deque[tuple[int, str]] = deque(maxlen=256)

    def push_scan(self, stamp_ns: int, pts_lidar: np.ndarray, *, recv_ns: int | None = None,
                  seq: int | None = None, native: dict[str, Any] | None = None,
                  observed: dict[str, Any] | None = None) -> bool:
        """``recv_ns`` = 本机**单调钟**收到时刻(缓冲滞后用);``native`` = 驱动给的原生身份(可无);
        ``observed`` = 旁听节点的采集身份引用(SRC-02,可无;身份晚到用 :meth:`attach_observed`)。"""
        import time as _t
        if recv_ns is None:
            recv_ns = _t.monotonic_ns()
        dig = content_digest(pts_lidar) if len(pts_lidar) else None
        with self._lk:
            if stamp_ns < 0:
                self.stats["neg_stamps"] += 1
                # 时间本身不可信:记在「它前面那一帧」的位置,窗口统计按到达顺序近似
                self._bad.append((self._frames[-1].stamp_ns if self._frames else 0, "neg"))
                return False
            if self._frames and stamp_ns == self._frames[-1].stamp_ns:
                self.stats["resends"] += 1
                self._bad.append((stamp_ns, "resend"))
                return False
            if self._frames and stamp_ns < self._frames[-1].stamp_ns:
                self.stats["reordered"] += 1
                self._bad.append((stamp_ns, "reorder"))
                return False
            p = np.asarray(pts_lidar, dtype=float)
            p = p[np.isfinite(p).all(1)] if len(p) else p.reshape(0, 3)
            self._frames.append(Frame(stamp_ns, p, recv_ns, seq, dig, native, observed))
            self.stats["frames"] += 1
            while self._frames and (len(self._frames) > self.max_frames
                                    or stamp_ns - self._frames[0].stamp_ns > self.keep_ns):
                self._frames.popleft()
                self.stats["evicted"] += 1
            return True

    def attach_observed(self, stamp_ns: int, observed: dict[str, Any]) -> bool:
        """SRC-02:身份比点云晚到 —— 按报文头时间严格相等补到缓冲里那一帧上;找不到就不补。"""
        with self._lk:
            for f in reversed(self._frames):
                if f.stamp_ns == stamp_ns:
                    if f.observed is None:
                        f.observed = dict(observed)
                        return True
                    return False
                if f.stamp_ns < stamp_ns:
                    return False
        return False

    def push_odom(self, stamp_ns: int, x: float, y: float, yaw: float) -> bool:
        with self._lk:
            if (stamp_ns < 0 or not all(math.isfinite(v) for v in (x, y, yaw))
                    or (self._odom and stamp_ns <= self._odom[-1].stamp_ns)):
                self.stats["odom_bad"] += 1
                return False
            self._odom.append(OdomSample(stamp_ns, float(x), float(y), float(yaw)))
            self.stats["odom"] += 1
            while self._odom and stamp_ns - self._odom[0].stamp_ns > self.keep_ns:
                self._odom.popleft()
            return True

    def newest_ns(self) -> int | None:
        with self._lk:
            ts = [d[-1].stamp_ns for d in (self._frames, self._odom) if d]
            return max(ts) if ts else None

    def capture(self, t_ns: int, t_kind: str, local_s: float, map_dir: str
                ) -> tuple[Capture | None, str, str]:
        if t_kind != "odom_header":
            return None, "bad_request", "在线来源只认机器人钟报文头时间"
        t0 = t_ns - int(local_s * 1e9)
        with self._lk:
            if not self._frames or not self._odom:
                return None, "no_scan", "缓冲里还没有雷达帧 / 里程"
            if t0 < self._frames[0].stamp_ns:
                return None, "stale", "请求的窗口已经滚出缓冲(结果来得太晚)"
            newest = max(self._frames[-1].stamp_ns, self._odom[-1].stamp_ns)
            if t_ns > newest:
                return None, "unaligned", "请求的采集时刻比缓冲里最新的还新(钟不一致?)"
            hit = [o for o in self._odom if abs(o.stamp_ns - t_ns) <= 2_000_000]
            if len(hit) != 1:
                return None, "unaligned", ("缓冲里没有这个报文头时间的里程" if not hit
                                           else "这个时间附近有几条里程")
            frames = [f for f in self._frames if t0 <= f.stamp_ns <= t_ns]
            od = [o for o in self._odom if t0 <= o.stamp_ns <= t_ns]
            bad = [k for ts, k in self._bad if t0 <= ts <= t_ns]
            ring = dict(self.stats)
            newest_recv = self._frames[-1].recv_ns
        # 缓冲里存雷达系点;安装外参按这次请求的地图(frames.json)转到机体系
        mount = mount_of(map_dir)
        frames = [Frame(f.stamp_ns, mount.to_base(f.pts) if len(f.pts) else f.pts, f.recv_ns,
                        f.seq, f.content, f.native, f.observed) for f in frames]
        integ = frame_integrity(frames, t0, t_ns, period_s=self.period_s)
        integ.update(t_kind=t_kind, t_req_ns=t_ns, neg_stamps=bad.count("neg"), ring=ring,
                     resends=bad.count("resend"), reordered=bad.count("reorder"),
                     clock="robot_header", newest_ns=newest,
                     lag_s=round((newest - t_ns) / 1e9, 4))
        import time as _t
        if newest_recv is not None:
            # 缓冲里最新一帧是本机多久以前收到的(驱动停了 / 断流时会一直涨)
            integ["recv_age_s"] = round((_t.monotonic_ns() - newest_recv) / 1e9, 4)
        return Capture(source="live", t_end_ns=t_ns, local_s=local_s, frames=frames, odom=od,
                       integrity=integ), "", ""
