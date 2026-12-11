"""三维核验 worker 进程:stdin 一行请求 → stdout 一行结果(``loc3d/3``)。诊断只写 stderr。

一次只算一个(按行顺序)。取消 / 硬超时由调用方(代理 ``Loc3DProvider``)杀进程组;资源上限
(nice、地址空间、线程数)也由调用方在启动时设。worker 自己:

- 认不出的协议 → 回 ``unsupported_schema``,不算;
- 换图(摘要变了)→ 丢掉旧模型和旧 BBS 进程;
- 结果一行超过 :data:`~nexwar_loc3d.protocol.MAX_LINE` → 截掉明细只留身份和作废原因。

在线来源(``--live``):worker 自己订阅雷达和里程(``ros_feed``),点云不经代理复制。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from nexwar_loc3d.protocol import MAX_LINE, ProtocolError, parse_request, void_reply


def _emit(d: dict[str, Any]) -> None:
    s = json.dumps(d, ensure_ascii=False, default=str)
    if len(s.encode()) > MAX_LINE:
        s = json.dumps(void_reply(d.get("req_id"), "reply_too_large", "结果太长,明细已截掉",
                                  identity=d.get("identity")), ensure_ascii=False, default=str)
    sys.stdout.write(s + "\n")
    sys.stdout.flush()


def serve(lines: Any, engine: Any, sources: dict[str, Any]) -> int:
    from nexwar_loc3d.sources import BagSource
    bags: dict[str, Any] = {}
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        rid = None
        try:
            try:
                rid = json.loads(raw).get("req_id")
            except Exception:  # noqa: BLE001 - 坏行:req_id 不知道
                rid = None
            req = parse_request(raw)
        except ProtocolError as e:
            _emit(void_reply(rid, e.void, e.reason))
            continue
        if req.op == "warm":
            _emit(engine.handle(req, None))
            continue
        if req.capture_source == "bag":
            assert req.bag is not None
            src = bags.get(req.bag)
            if src is None:
                if len(bags) >= 4:
                    bags.clear()
                src = bags[req.bag] = BagSource(req.bag)
        else:
            src = sources.get("live")
            if src is None:
                _emit(void_reply(req.req_id, "no_source", "这个 worker 没开在线来源(--live)",
                                 req))
                continue
        _emit(engine.handle(req, src))
    engine.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="三维核验 worker(Shadow / 离线;不签发许可)")
    ap.add_argument("--bbs-cli", default=os.environ.get("NEXWAR_LOC3D_BBS_CLI"),
                    help="冻结的 bbs_cli(只给复现模式)")
    ap.add_argument("--bbs-cli2", default=os.environ.get("NEXWAR_LOC3D_BBS_CLI2"),
                    help="工程模式的 bbs_cli2(每个查询自带范围 / 超时)")
    ap.add_argument("--cache", default=os.environ.get("NEXWAR_LOC3D_CACHE",
                                                      "/var/tmp/nexwar-loc3d"))
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--live", action="store_true", help="订阅雷达 / 里程(机器人上;要 ROS)")
    ap.add_argument("--lidar-topic", default="/front_lidar")
    ap.add_argument("--odom-topic", default="/odom/mc_odom")
    # SRC-02:旁听节点的采集身份话题(空 = 不接;接了也只是 observed 级,物理采集照旧 UNKNOWN)
    ap.add_argument("--capture-topic", default="")
    ap.add_argument("--sensor-id", default="front")
    a = ap.parse_args(argv)
    from nexwar_loc3d.engine import U3Engine, code_identity
    eng = U3Engine(bbs_cli=a.bbs_cli, cache=Path(a.cache), threads=a.threads,
                   code=code_identity(), bbs_cli2=a.bbs_cli2)
    sources: dict[str, Any] = {}
    if a.live:
        from nexwar_loc3d.ros_feed import start_feed
        from nexwar_loc3d.sources import RingSource
        ring = RingSource()
        start_feed(ring, lidar_topic=a.lidar_topic, odom_topic=a.odom_topic,
                   capture_topic=a.capture_topic, sensor_id=a.sensor_id)
        sources["live"] = ring
    return serve(sys.stdin, eng, sources)


if __name__ == "__main__":
    sys.exit(main())
