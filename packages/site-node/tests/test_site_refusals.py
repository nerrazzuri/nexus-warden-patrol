"""W53 D10:派单被拒的原因代号。每个代号至少认得一句派遣器里的真原话(从源码里抓)。"""

from __future__ import annotations

from pathlib import Path

from nexwar_site.refusals import CODES, extra_for, not_ready_text, reason_code

SRC = (Path(__file__).resolve().parents[1] / "src" / "nexwar_site")

真原话 = {
    "held": "A 被 gina 叫停了:先点「恢复」再派",
    "zones_unconfirmed": "estate-1:7 当前的区域修订尚未做安全确认(放宽过、或者从未确认过)",
    "supervision": "A 要人现场监护:先在手机上打开「我在现场监护」",
    "teleop": "A 正在遥控",
    "offline": "A 不在线",
    "estop": "A 未就绪:急停按着",
    "not_localized": "A 未就绪: localized",
    "no_control": "A 未就绪:控制权不在站点(手柄或别的程序在控制)",
    "not_standing": "A 未就绪:没站起来(蹲着、趴着,或运动模式没就绪)",
    "not_ready": "A 未就绪: standing",
    "control_returned": "A 刚交还控制权(手持遥控器或别的程序用过):站点自己发起的任务 90 秒后才派",
    "loc_unconfirmed": "A 位置可疑:位置是自动找的,图上另一处 (17.0, -23.1) 也很像"
                       "(贴合度 0.70 对 0.62),"
                       "说不准是哪一处:看画面确认位置没错,或者在地图上给它设位置",
    "map_mismatch": "任务用的地图 'm1',A 加载的是 'm2'",
    "obstacles": "A 的避障不可用:感知已断开",
    "clock": "A 的钟差未知(站点刚起来",
    "zones_sync": "A 的区域尚未同步(机器人上第 3 版,站点第 4 版)",
    "deterring": "A 正在驱离",
    "manual_only": "A 站点设成只许手动派,不接排程",
    "heading": "A 的头尾方向是「反」:x",
    "unreachable": "第 2 个点无法到达",
    "stop_first": "A 正在执行任务 guard-1:先「原地停下」再趴下",
    "busy": "A 正在执行别的任务",
    "busy_return": "A 正在执行任务(可能刚出发):要回待命点,再点一次「回待命点」(会先停下这一趟)",
    "unsupported": "A 不支持 release_install",
    "unregistered": "没有登记过 Z",
    "bad_mission": "任务定义不成形: x",
}


def test_每个代号认得一句原话_每句原话认成对的代号():
    assert set(真原话) == {c for c, _, _ in CODES}
    for code, text in 真原话.items():
        assert reason_code(text)[0] == code, (code, text)


def test_原话里的关键词还在源码里():
    src = "".join(p.read_text(encoding="utf-8") for p in SRC.glob("*.py"))
    for kw in ("叫停了", "区域修订尚未做安全确认", "要人现场监护", "正在遥控", "不在线",
               "未就绪", "加载的是", "避障不可用", "钟差", "区域尚未同步", "正在驱离",
               "只许手动派", "头尾方向", "无法到达"):
        assert kw in src, kw


def test_认不出就不带():
    # 认不出原因:不带原因代号,只带通用的「派单被拒」错误码(日志设计 第 4 条)
    assert extra_for("随便什么") == {"err": "0x0213", "err_name": "dispatch.refused"}
    assert {"reason_code", "reason_en", "err"} <= set(extra_for("A 不在线"))


def test_11_11_A6_02_未就绪写人话_按哪一样分代号():
    """liang-d5 第 6 轮 A6-02:遥控里蹲下以后派单,站点回「A 未就绪: motion」,
    App 却说「还在启动、充电或站起来」—— 没说是因为蹲着。"""
    t = not_ready_text("A", ["motion"])
    assert "motion" not in t and "没站起来" in t
    assert reason_code(t)[0] == "not_standing"
    assert "stand" in reason_code(t)[1].lower()
    assert reason_code(not_ready_text("A", ["estop_clear", "motion"]))[0] == "estop", "急停最要紧"
    assert reason_code(not_ready_text("A", ["control"]))[0] == "no_control"
    assert reason_code(not_ready_text("A", ["loc_ok"]))[0] == "not_localized"
    assert extra_for(t)["err"] == "0x0207"
