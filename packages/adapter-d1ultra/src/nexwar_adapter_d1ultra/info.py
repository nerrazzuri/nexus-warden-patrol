"""D1 Ultra 资料收集清单(MP-ULTRA-01 §1)+ 收到资料后的登记 / 阻断判定。

每份资料收到后登记一条记录(来源文档、收到时间、sha256);**登记 ≠ 核实**:登记只说明资料到了,
档案里的值要另外核实后才升级(每次单独评审)。没登记的项阻断它对应的功能。

    python -m nexwar_adapter_d1ultra.info            # 打印清单和当前阻断(按 RECEIVED 算,JSON)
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


_SDK = "D1 Ultra-W SDK V2.0.7 (agibot_D1_Edu-Ultra).zip"
_SDK_SHA = "22efb7ff19fc345c2c9943a47fb19088d03b6fc1b638877fd9b010ba7b80dca2"
_GUIDE = "智元四足机器人D1 Ultra-W SDK开发指南V2.0.7_20260717.pdf"
_GUIDE_SHA = "9e39fb0836afd9022600cc6408103623ddbea8f75d7be624a8e213d90548a120"
_URDF = "D1 Ultra-W URDF (ultra_w_description).zip"
_URDF_SHA = "3559be613b581aa3724067805a91b4dc19cd727a3e8b0e94d5cd14306e15284b"
_STEP = "D1 Ultra-W 三维模型.stp"
_STEP_SHA = "5e47f0303a5e6059906a5286f79b73a014e728d44d96d8cd6305bcb44520bfac"
_D = "2026-12-11"


def _rec(item: str, doc: str, sha: str, note: str) -> dict[str, str]:
    return {"item": item, "source_doc": doc, "received": _D, "sha256": sha, "note": note}


#: 12-11 收到的厂家资料(文件在 Owner 的台式机上,**没进仓库**;这里只记文件名和摘要)。
#: 登记 ≠ 核实:有记录只说明这项资料到了,答案写在 note 里;档案值另审(profile.py)。
RECEIVED: tuple[dict[str, str], ...] = (
    _rec("U01", _SDK, _SDK_SHA, "SDK V2.0.7,Ultra-W 用 zsl-1w;x86_64 库文件跟 D1 Edu SDK v0.2.7 "
         "逐字节相同(sha256 一致),跟 D1 Max RobotSDK 不是一家"),
    _rec("U01", _GUIDE, _GUIDE_SHA, "开发指南 V2.0.7(Ultra-W),要求运控固件 ≥ 0.2.6"),
    _rec("U02", _GUIDE, _GUIDE_SHA, "move(vx,vy,yaw) 速度式;20–50 Hz 稳、最多 500 Hz(FAQ 6.7;"
         "§4.1 开头写「要 500 Hz」,对不上);3 秒没数据自己阻尼趴下(6.9);SDK 优先于手柄、"
         "不能交回(6.11);没有控制权丢失回调"),
    _rec("U04", _GUIDE, _GUIDE_SHA, "getPosition 上电原点系 x,y,z;getBodyVelocity / "
         "getWorldVelocity;状态 50 Hz;**没有时间戳、没有序号**(时钟域无从谈起)"),
    _rec("U05", _GUIDE, _GUIDE_SHA, "四元数 [w,x,y,z]、RPY(ZYX)、加速度 m/s²、角速度 rad/s;"
         "原始数据,没有时间戳"),
    _rec("U06", _GUIDE, _GUIDE_SHA, "站立 630×430×485 mm,趴地 690×540×165 mm,22 kg,额定载荷 "
         "5 kg;旧文档(SDK 包内)D1 Ultra 16 kg / 宽 360 mm 是非 W 版"),
    _rec("U06", _URDF, _URDF_SHA, "URDF D1_Ultra-W:16 关节(每腿 abad/hip/knee/foot,foot 是轮,"
         "限位 ±999999);各连杆质量合计 20.56 kg(跟规格 22 kg 差电池 / 外壳?没核)"),
    _rec("U06", _STEP, _STEP_SHA, "整机 STEP 三维模型(107 MB),上装安装面待从模型量"),
    _rec("U07", _GUIDE, _GUIDE_SHA, "move vx ≤3.7、vy 0.1–1.0、yaw 0.1–3.0;crawl / climb 两种低速"
         "步态;楼梯 16 cm、坡 30°(极限 40°)"),
    _rec("U09", _GUIDE, _GUIDE_SHA, "前相机 RTSP rtsp://<机器人>:8554/test;灯语运控自管(§5.2),"
         "SDK 不给灯 / 喇叭"),
)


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
    recs: list[dict[str, Any]] = list(RECEIVED)
    a = argv if argv is not None else sys.argv[1:]
    if a:                                   # 给了文件就只按文件算(另一批资料 / 测试)
        with open(a[0], encoding="utf-8") as f:
            recs = [json.loads(line) for line in f if line.strip()]
    out = {"items": [i.__dict__ | {"blocks": list(i.blocks)} for i in ITEMS],
           "status": blocking(recs)}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
