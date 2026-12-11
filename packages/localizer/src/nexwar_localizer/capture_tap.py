"""SRC-02 旁听节点:在雷达驱动出口订点云,每帧发一条采集身份(``observed`` 级)。
**只能证明「这个话题上帧在前进」**:看不见 DDS 上游丢帧,看不见驱动内部卡住 / 重发旧帧,
所以契约里旁听节点只能是 ``observed``,不能升 ``driver`` / ``physical``。

- 前后雷达**分开**配置、分开发号(各自 ``sensor_id`` / 设备身份 / 话题 / 时钟标签)。
- 点云话题不动(不改消息类型、话题名、QoS);身份走旁路话题 ``/sensors/<sensor_id>/capture``
  (``std_msgs/String``,JSON),消费者按报文头时间严格相等配对
  (:class:`nexwar_contract.sensor_evidence.Pairer`)。
- rclpy 只在 :func:`run_ros` 里 import(机器人上);核心 :class:`TapCore` 纯 Python,
  离线回放 / 测试直接用。

**本轮没在 ROS 里跑过(NOT_RUN)**;没部署。
"""
from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Any

from nexwar_contract.sensor_evidence import CaptureIdent, SeqCheck

CAPTURE_TOPIC = "/sensors/{sensor_id}/capture"


@dataclass(frozen=True)
class TapSensor:
    """一台雷达的旁听配置(装机登记的值,不是运行时猜的)。"""
    sensor_id: str
    topic: str
    device_id: str
    identity_source: str = "install_registration"
    stamp_clock: str = "lidar_clock_unverified"


def cloud_digest(pts: Any) -> str:
    """廉价内容摘要:点数 + 前后各 64 个点的字节。只当「内容重复」提示。"""
    import numpy as np
    a = np.ascontiguousarray(np.asarray(pts, dtype=np.float32).reshape(-1, 3))
    h = hashlib.sha1(str(len(a)).encode())
    h.update(a[:64].tobytes())
    h.update(a[-64:].tobytes())
    return h.hexdigest()[:16]


class TapCore:
    """每台雷达一个计数器;每帧出一条 ``observed`` 级采集身份。同一报文头重复到来不另发号。"""

    def __init__(self, sensors: list[TapSensor], *, epoch: str | None = None) -> None:
        ids = [s.sensor_id for s in sensors]
        if len(set(ids)) != len(ids) or not ids:
            raise ValueError("旁听节点:sensor_id 要非空且不重复(前后雷达分开)")
        self.sensors = {s.sensor_id: s for s in sensors}
        self.epoch = epoch or secrets.token_hex(8)
        self._seq = dict.fromkeys(ids, 0)
        self._last_hdr: dict[str, int] = {}
        self.check = SeqCheck()
        self.counts: dict[str, int] = {}

    def on_cloud(self, sensor_id: str, hdr_stamp_ns: int, pts: Any = None, *,
                 digest: str | None = None, n_pts: int | None = None) -> CaptureIdent | None:
        s = self.sensors[sensor_id]
        hdr = int(hdr_stamp_ns)
        if hdr < 0:
            self.counts["neg_stamp"] = self.counts.get("neg_stamp", 0) + 1
            return None
        if self._last_hdr.get(sensor_id) == hdr:
            # 同一报文头又来一遍(重发):不另发号,记数(内容一样不一样另看摘要)
            self.counts["resend"] = self.counts.get("resend", 0) + 1
            return None
        if hdr < self._last_hdr.get(sensor_id, -1):
            self.counts["reordered"] = self.counts.get("reordered", 0) + 1
        self._last_hdr[sensor_id] = max(hdr, self._last_hdr.get(sensor_id, hdr))
        self._seq[sensor_id] += 1
        if pts is not None:
            digest = digest or cloud_digest(pts)
            n_pts = n_pts if n_pts is not None else int(len(pts))
        e = CaptureIdent(sensor_id=sensor_id, device_id=s.device_id,
                         identity_source=s.identity_source, producer="tap",
                         producer_epoch=self.epoch, seq=self._seq[sensor_id], hdr_stamp_ns=hdr,
                         stamp_clock=s.stamp_clock, level="observed", digest=digest, n_pts=n_pts)
        self.check.feed(e)
        return e


def run_ros(sensors: list[TapSensor]) -> None:  # pragma: no cover - 机器人上才跑
    import rclpy
    from rclpy.qos import QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import PointCloud2
    from std_msgs.msg import String

    from nexwar_localizer.build import cloud_xyz
    rclpy.init(args=None)
    node = rclpy.create_node("nexwar_capture_tap")
    core = TapCore(sensors)
    qos = QoSProfile(depth=2, reliability=ReliabilityPolicy.BEST_EFFORT)
    pubs = {s.sensor_id: node.create_publisher(String, CAPTURE_TOPIC.format(sensor_id=s.sensor_id),
                                               10) for s in sensors}

    def make(sid: str) -> Any:
        def cb(msg: Any) -> None:
            h = msg.header.stamp
            e = core.on_cloud(sid, h.sec * 10**9 + h.nanosec, cloud_xyz(msg))
            if e is not None:
                pubs[sid].publish(String(data=json.dumps(e.to_wire())))
        return cb
    for s in sensors:
        node.create_subscription(PointCloud2, s.topic, make(s.sensor_id), qos)
    rclpy.spin(node)
