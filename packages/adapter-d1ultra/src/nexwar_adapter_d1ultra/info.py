"""D1 Ultra 资料收集清单(MP-ULTRA-01 §1)+ 收到资料后的登记 / 阻断判定。

每份资料收到后登记一条记录(来源文档、收到时间、sha256);**登记 ≠ 核实**:登记只说明资料到了,
档案里的值要另外核实后才升级(每次单独评审)。没登记的项阻断它对应的功能。

    python -m nexwar_adapter_d1ultra.info            # 打印清单和当前阻断(JSON)
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any

#: 功能 → 依赖哪些资料项
CAPABILITIES = ("adapter", "teleop", "autonomy", "local_recovery", "tilt_protection",
                "route_check", "planning", "localization", "peripherals", "fault_latch",
                "recharge")


@dataclass(frozen=True)
class InfoItem:
    id: str
    title: str
    why: str
    blocks: tuple[str, ...]


ITEMS: tuple[InfoItem, ...] = (
    InfoItem("U01", "SDK 包 + 版本号 + 开发指南(跟 D1 Max RobotSDK 的头文件 diff)",
             "决定能不能共用 SDK 编解码;不同就不共享", ("adapter", "teleop", "autonomy")),
    InfoItem("U02", "控制接口:运动命令形式、下发频率、控制权获取 / 释放 / 丢失回调、释放后能否再抢",
             "控制权与安全停", ("teleop", "autonomy")),
    InfoItem("U03", "停车能力:软 / 硬急停、断链后多久自己停、停车距离 / 时延(规格或实测)",
             "档案 braking;运动许可", ("teleop", "autonomy")),
    InfoItem("U04", "里程:结构、坐标系、频率、时间戳含义与时钟域、有没有序号",
             "SRC-01 证据等级", ("local_recovery", "autonomy")),
    InfoItem("U05", "IMU:频率、四元数顺序、时间戳", "姿态、冲击判断", ("tilt_protection",)),
    InfoItem("U06", "机身:长宽高、重量、最大载荷、上装安装面与接口、供电",
             "档案 envelope / payload", ("route_check", "autonomy")),
    InfoItem("U07", "运动:各档最高速度、角速度、能否横移、台阶 / 坡度 / 楼梯、姿态",
             "档案 motion / terrain", ("planning", "teleop", "autonomy")),
    InfoItem("U08", "雷达:上装型号、安装位置、驱动、时钟方式", "SRC-02、D71 识别",
             ("localization", "autonomy")),
    InfoItem("U09", "相机、灯、语音等外设接口", "业务功能(非安全)", ("peripherals",)),
    InfoItem("U10", "故障上报方式(推一次还是快照)", "HalCapabilities.faults", ("fault_latch",)),
    InfoItem("U11", "回充", "recharge_mode(非安全)", ("recharge",)),
    InfoItem("U12", "一台样机(或远程样机)+ 一段静止 / 低速原始数据", "核实 U04 / U05 / U08",
             ("teleop", "autonomy", "local_recovery", "localization")),
)
_BY_ID = {i.id: i for i in ITEMS}
RECORD_FIELDS = ("item", "source_doc", "received", "sha256")
_PLACEHOLDER = ("", "todo", "tbd", "example", "placeholder", "fake", "n/a")


def check_record(rec: dict[str, Any]) -> str:
    """一条资料登记对不对;对 → ""。"""
    for k in RECORD_FIELDS:
        v = rec.get(k)
        if not isinstance(v, str) or v.strip().lower() in _PLACEHOLDER:
            return f"{k} 缺或是占位"
    if rec["item"] not in _BY_ID:
        return f"没有这项资料:{rec['item']}"
    sha = rec["sha256"]
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha) or set(sha) == {"0"}:
        return "sha256 不像真实摘要"
    return ""


def blocking(records: list[dict[str, Any]]) -> dict[str, Any]:
    """按已登记的资料算:每个功能还缺哪几项。坏记录不算登记,单列出来。"""
    got, bad = set(), []
    for r in records:
        why = check_record(r)
        if why:
            bad.append({"record": r.get("item"), "why": why})
        else:
            got.add(r["item"])
    need: dict[str, list[str]] = {c: [] for c in CAPABILITIES}
    for it in ITEMS:
        if it.id not in got:
            for c in it.blocks:
                need[c].append(it.id)
    return {"received": sorted(got), "bad_records": bad,
            "blocked": {c: v for c, v in need.items() if v},
            "note": "登记 ≠ 核实:档案值要另外核实后才升级(每次单独评审)"}


def main(argv: list[str] | None = None) -> int:
    recs: list[dict[str, Any]] = []
    a = argv if argv is not None else sys.argv[1:]
    if a:
        with open(a[0], encoding="utf-8") as f:
            recs = [json.loads(line) for line in f if line.strip()]
    out = {"items": [i.__dict__ | {"blocks": list(i.blocks)} for i in ITEMS],
           "status": blocking(recs)}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
