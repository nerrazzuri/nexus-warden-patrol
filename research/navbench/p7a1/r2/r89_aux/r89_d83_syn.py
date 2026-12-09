#!/usr/bin/env python3
"""R89 round-2: independent synthetic counterexamples against DEV D83 IdentBinder (3464abd5 / D83 f33319ea).

Oracle = the owner's 4-layer requirement (identity / input completeness / output freshness / pose correctness),
written here independently; DEV test helpers are NOT used. Only DEV production modules are imported.
Output: JSON lines (one per case) on stdout.
"""
from __future__ import annotations

import json
import sys

from nexwar_agent.native_ident import IdentBinder
from nexwar_contract.errors import ContractError
from nexwar_contract.identbridge import Ident, parse_ident

E = "epochA"
MS = 1_000_000
S = 1_000_000_000
T0 = 1_776_401_029 * S          # sensor/header clock (like real data, ~230 d behind wall clock)
P0 = 3_056_462_000 * S          # engine steady clock


class Clk:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def wire(out_seq, stamp, lidar_seq, lt0=None, lt1=None, *, kind="native", reuse=False, imu=True,
         proc=None, recv="auto", epoch=E, ms="m1", ls="l1"):
    """Build an ident wire dict (the bridge message), independent of DEV test helpers."""
    lt0 = stamp - 100 * MS if lt0 is None else lt0
    lt1 = stamp if lt1 is None else lt1
    ins = [["lidar", lidar_seq, lt0, lt1, reuse]]
    if imu:
        ins.append(["imu", lidar_seq, lt0 + 1, lt1, reuse])
    proc = P0 + out_seq * 100 * MS if proc is None else proc
    recv = proc - 10 * MS if recv == "auto" else recv
    return {"t": "ident", "pose_stamp_ns": stamp, "map_session": ms, "loc_session": ls,
            "engine_epoch": epoch, "out_seq": out_seq, "kind": kind if kind else "native",
            "proc_ns": proc, "clock": "engine_steady", "recv_ns": recv, "inputs": ins}


def mk():
    c = Clk()
    b = IdentBinder(c)
    b.set_sessions("m1", "l1")
    return b, c


def step(b, c, kind, x, dt=0.01):
    c.t += dt
    if kind == "pose":
        return b.on_pose(x)
    return b.on_ident(parse_ident(x) if isinstance(x, dict) else x)


def codes(bs):
    return [b.code or "proven" for b in bs]


def good_pair(b, c, n, stamp, lseq, dt=0.01, **kw):
    r = step(b, c, "pose", stamp, dt)
    r += step(b, c, "ident", wire(n, stamp, lseq, **kw), dt)
    return r


CASES = []


def case(cid, layer, desc, expected):
    def deco(fn):
        CASES.append((cid, layer, desc, expected, fn))
        return fn
    return deco


@case("C01", "identity", "正常一对一(对照)", "proven")
def c01():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1)
    return codes(r), r[-1].proven is True


@case("C02", "identity", "−1 s 占位时戳(负数)经报文入口 parse_ident", "报文被拒(ContractError)")
def c02():
    try:
        parse_ident(wire(1, -1 * S, 1, lt0=T0, lt1=T0 + 99 * MS))   # inputs valid, only pose stamp < 0
        return ["accepted"], False
    except ContractError as e:
        return [f"ContractError:{e}"], True


@case("C03", "identity", "−1 s 时戳走回放工具同款路径(直接构造 Ident,绕过 parse_ident);"
      "两条不同输出共用同一键", "首条也不应判 proven(时戳无效/键不唯一)")
def c03():
    from nexwar_contract.src_ident import from_superlio
    b, c = mk()
    out = []
    for i in range(3):
        d = {"epoch": E, "out_seq": i + 1, "odom_stamp_ns": -S, "pub_mono_ns": P0 + i * MS,
             "consumed": {"in_seq": 10 + i, "start_ns": T0 + i * 100 * MS, "end_ns": T0 + i * 100 * MS + 99 * MS,
                          "imu_n": 0, "imu_first_ns": 0, "imu_last_ns": 0,
                          "recv_mono_ns": P0 + i * MS - 5 * MS, "consume_mono_ns": P0 + i * MS}}
        s = from_superlio(d)
        out += step(b, c, "pose", -S)
        out += step(b, c, "ident", Ident(s, s.out_stamp_ns, "m1", "l1"))
    cs = codes(out)
    return cs, "proven" not in cs


@case("C04", "identity", "位姿时戳不在所消费输入时间范围内(位姿戳比雷达帧末尾晚 10 s)",
      "拒(身份与位姿时间不自洽)")
def c04():
    b, c = mk()
    r = good_pair(b, c, 1, T0 + 10 * S, 1, lt0=T0 - 100 * MS, lt1=T0)
    return codes(r), not r[-1].proven


@case("C05", "identity", "位姿时戳倒退而 out_seq/输入序号前进(乱序输出时戳)", "拒或标记")
def c05():
    b, c = mk()
    r = good_pair(b, c, 1, T0 + 1 * S, 1, lt0=T0, lt1=T0 + 1 * S)
    r += good_pair(b, c, 2, T0 + 500 * MS, 2, lt0=T0 + 1 * S, lt1=T0 + 1100 * MS)
    return codes(r), not r[-1].proven


@case("C06", "identity", "同一身份报文原样重发(旧输出再送)", "dup_ident 拒")
def c06():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1)
    r += step(b, c, "ident", wire(1, T0, 1))
    return codes(r), r[-1].code in ("dup_ident",)


@case("C07", "freshness", "旧输出(位姿+身份)在 _done 记忆(4*max_pending=1024 键)淘汰后整对重发",
      "拒(out_seq 不前进)")
def c07():
    b, c = mk()
    for i in range(1, 1100):
        good_pair(b, c, i, T0 + i * 100 * MS, i, dt=0.001)
    r = step(b, c, "pose", T0 + 1 * 100 * MS)
    r += step(b, c, "ident", wire(1, T0 + 1 * 100 * MS, 1))
    return codes(r), not any(x.proven for x in r)


@case("C08", "identity", "同一时戳键在 _done 淘汰后被新输出(out_seq、输入都前进)复用",
      "应识别键重复(键不唯一)")
def c08():
    b, c = mk()
    good_pair(b, c, 1, T0, 1, dt=0.001)
    for i in range(2, 1100):
        good_pair(b, c, i, T0 + i * 100 * MS, i, dt=0.001)
    r = step(b, c, "pose", T0)
    r += step(b, c, "ident", wire(1100, T0, 1100, lt0=T0 + 1100 * 100 * MS, lt1=T0 + 1100 * 100 * MS + MS))
    return codes(r), not any(x.proven for x in r)


@case("C09", "identity", "身份 out_seq 乱序(2 先于 1 到)", "迟到的 1 被拒")
def c09():
    b, c = mk()
    r = step(b, c, "pose", T0)
    r += step(b, c, "pose", T0 + 100 * MS)
    r += step(b, c, "ident", wire(2, T0 + 100 * MS, 2))
    r += step(b, c, "ident", wire(1, T0, 1))
    return codes(r), r[-1].code == "out_seq"


@case("C10", "identity", "把旧输出的身份(同一雷达序号、不声明复用)挂到新位姿键上", "frozen 拒")
def c10():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 5)
    r += good_pair(b, c, 2, T0 + 100 * MS, 5, lt0=T0 - 100 * MS, lt1=T0)
    return codes(r), r[-1].code == "frozen"


@case("C11", "identity", "旧身份改序号前进、但输入时间还是旧的", "clock_back 拒")
def c11():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 5)
    r += good_pair(b, c, 2, T0 + 100 * MS, 6, lt0=T0 - 100 * MS, lt1=T0)
    return codes(r), r[-1].code == "clock_back"


@case("C12", "identity", "旧内容换新时间戳(输入序号、时间都前进,内容旧)", "协议层无法识别(DEV 已声明)")
def c12():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1)
    r += good_pair(b, c, 2, T0 + 100 * MS, 2)
    return codes(r), not r[-1].proven


@case("C13", "input", "雷达输入序号跳号(丢 3 帧:1,2,6)", "判输入不完整(拒或降级)")
def c13():
    b, c = mk()
    r = []
    for n, (seq, t) in enumerate([(1, 0), (2, 100), (6, 500)], 1):
        r += good_pair(b, c, n, T0 + t * MS, seq)
    return codes(r) + [f"tracker_gaps={b.tracker.gaps}", f"fresh={r[-1].fresh}"], not r[-1].proven


@case("C14", "input", "雷达在引擎之前丢帧(DDS):引擎侧序号连续,传感器时间跳 2.6 s", "判输入缺口(拒或降级)")
def c14():
    b, c = mk()
    r = []
    for n, (seq, t) in enumerate([(1, 0), (2, 100), (3, 2700)], 1):
        r += good_pair(b, c, n, T0 + t * MS, seq)
    return codes(r) + [f"tracker_gaps={b.tracker.gaps}"], not r[-1].proven or b.tracker.gaps > 0


@case("C15", "input", "无 IMU 输入(imu_n=0)的 native 身份", "判输入不完整")
def c15():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1, imu=False)
    return codes(r), not r[-1].proven


@case("C16", "input", "recv_ns=null(报文允许)→ 积压检查被跳过;proc-recv 实为 5 s", "积压仍应可判")
def c16():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1, recv=None)
    return codes(r), not r[-1].proven


@case("C17", "input", "积压:proc-recv = 400 ms", "backlog 拒")
def c17():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1, proc=P0 + S, recv=P0 + S - 400 * MS)
    return codes(r), r[-1].code == "backlog"


@case("C18", "freshness", "整对输出在代理侧晚到(引擎产出后 5 s 才送达;引擎钟/传感器钟都显示旧)",
      "输出不新鲜,不刷新鲜度")
def c18():
    b, c = mk()
    good_pair(b, c, 1, T0, 1)
    c.t += 5.0   # link stall: the next output was produced ~0.1 s later in engine time but arrives 5 s later
    r = good_pair(b, c, 2, T0 + 100 * MS, 2)
    fw = b.freshness_why(c.t, 0.3)
    return codes(r) + [f"fresh={r[-1].fresh}", f"freshness_why={fw!r}"], (not r[-1].fresh) or fw != ""


@case("C19", "freshness", "全部输入声明 reuse 的同一帧反复出输出", "可 proven 但不刷新鲜度,超时后 freshness_why 非空")
def c19():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1)
    for n in range(2, 12):
        r += good_pair(b, c, n, T0 + n * MS, 1, lt0=T0 - 100 * MS, lt1=T0, reuse=True, dt=0.1)
    fw = b.freshness_why(c.t, 0.3)
    return [f"proven={sum(x.proven for x in r)}", f"fresh_last={r[-1].fresh}", f"freshness_why={fw!r}"], fw != ""


@case("C20", "freshness", "身份晚于窗口 0.6 s 才到", "missing_ident 后 late_ident")
def c20():
    b, c = mk()
    r = step(b, c, "pose", T0)
    c.t += 0.6
    r += step(b, c, "ident", wire(1, T0, 1))
    return codes(r), codes(r) == ["missing_ident", "late_ident"]


@case("C21", "freshness", "头时钟与代理墙钟差 230 天(一致的传感器钟)", "身份层不受影响;"
      "鲜度不得拿头时戳比墙钟")
def c21():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1)          # T0 ~ 2026-04-17 while agent wall ~ 2026-12
    fw = b.freshness_why(c.t, 0.3)
    return codes(r) + [f"freshness_why={fw!r}"], r[-1].proven and fw == ""


@case("C22", "identity", "引擎重启:新 epoch out_seq=1 接受,旧 epoch 迟到拒", "proven 然后 epoch_mid")
def c22():
    b, c = mk()
    r = good_pair(b, c, 5, T0, 5)
    r += good_pair(b, c, 1, T0 + S, 1, epoch="epochB")
    r += good_pair(b, c, 6, T0 + 100 * MS, 6)
    return codes(r), codes(r)[-1] == "epoch_mid"


@case("C23", "identity", "旧会话身份", "old_session")
def c23():
    b, c = mk()
    r = good_pair(b, c, 1, T0, 1, ms="m0")
    return codes(r), "old_session" in codes(r)


@case("C24", "pose", "身份全对、位姿值错 90°/5 m(IdentBinder.on_pose 只收 stamp_ns,看不到位姿值)",
      "proven 不得被解读为位姿正确;应有独立位姿健康证据")
def c24():
    import inspect
    b, c = mk()
    sig = str(inspect.signature(b.on_pose))
    r = good_pair(b, c, 1, T0, 1)
    return codes(r) + [f"on_pose{sig}"], not r[-1].proven


@case("C25", "identity", "两路交叉:身份 A 的键写成位姿 B 的时戳(A/B 输入互换)", "拒(身份与位姿不对应)")
def c25():
    b, c = mk()
    # pose B at T0+100ms really from lidar 2; ident claims it consumed lidar 1 (window ends at T0)
    r = step(b, c, "pose", T0 + 100 * MS)
    r += step(b, c, "ident", wire(1, T0 + 100 * MS, 1, lt0=T0 - 100 * MS, lt1=T0))
    return codes(r), not r[-1].proven


def main() -> None:
    meets = gaps = 0
    for cid, layer, desc, exp, fn in CASES:
        try:
            actual, ok = fn()
        except Exception as e:  # noqa: BLE001
            actual, ok = [f"EXC {type(e).__name__}: {e}"], False
        v = "MEETS" if ok else "GAP"
        meets += ok
        gaps += not ok
        print(json.dumps({"id": cid, "layer": layer, "case": desc, "expected": exp, "actual": actual,
                          "verdict": v}, ensure_ascii=False))
    print(json.dumps({"summary": {"cases": len(CASES), "MEETS": meets, "GAP": gaps}}), file=sys.stderr)


if __name__ == "__main__":
    main()
