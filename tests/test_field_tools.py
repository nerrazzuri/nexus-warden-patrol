"""Phase 6 现场工具(周一 L1/L2):控制权持续监视 ``tools/field_control_watch.py``、每组实验完整性检查
``tools/field_run_check.py``。日志样例照抄 12-03 真机原文(厂家板 ``robot_remote.stdout``、旁路
journal),钟差用 12-04 实测的 19 880 141 s。"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


W = _load("field_control_watch")
C = _load("field_run_check")
OFF = 19880141.0

V_APP = ("[robot_remote-1] [0m[2026-04-17 12:57:57.950] [INFO] [robot_remote]: "
         "Session 192.168.144.11:8082 is now master[0m")
V_ORIN = ("[robot_remote-1] [0m[2026-04-17 13:01:59.590] [INFO] [robot_remote]: "
          "Session 192.168.168.100:33415 is now master[0m")
V_REFUSED = ("[robot_remote-1] [33m[2026-04-17 12:58:00.426] [WARN] [robot_remote]: Current "
             "master session 192.168.144.11:8082 is of App type, cannot be preempted[0m")


def test_厂家板_master_交接按钟差换到真实时刻():
    e = W.parse_vendor(V_APP, OFF)
    assert e["master"] == "192.168.144.11"
    from datetime import datetime, timedelta, timezone
    got = datetime.fromtimestamp(e["t"], timezone(timedelta(hours=8)))
    assert got.strftime("%m-%d %H:%M:%S.%f")[:-3] == "12-03 15:13:38.950"
    r = W.parse_vendor(V_REFUSED, OFF)
    assert r["refused"] and r["master_type"] == "App" and r["master"] == "192.168.144.11"
    assert W.parse_vendor("[robot_remote-1] 随便一行", OFF) is None


def test_钟差和日志用同一个读法_板子时区怎么设都抵消():
    s = "2026-04-17 12:57:57.950123456"
    assert W.vendor_stamp(s) == W.vendor_stamp(s[:26])


@pytest.mark.parametrize("line,held,why", [
    ("1796281511.759563 [!!] 控制权被别的主控拿走了(手持遥控器或上装)。", False, "OnControlLost"),
    ("1796281513.875 [CTRL] TakeControlAck: FAILURE 'Failed to take control, another master "
     "exists.'", False, "'Failed to take control, another master exists.'"),
    ("1796281522.876 [agent] 心跳#775 held=0 motion=5 batt=86%/84%", False, "heartbeat"),
    ("1796281297.768 [agent] 心跳#700 held=1 motion=5 batt=87%/85%", True, "heartbeat"),
    ("1796281600.0 [CTRL] 自己重抢回了控制权", True, "retake"),
])
def test_旁路日志(line, held, why):
    e = W.parse_sidecar(line)
    assert e["held"] is held and e["why"] == why


def test_判定_master_不是_Orin_或旁路没握着_都不行():
    st = W.State()
    assert not st.verdict()[0]
    st.apply({"t": 1, "held": True})
    assert st.verdict()[0]
    st.apply({"t": 2, "master": "192.168.168.100"})
    assert st.verdict() == (True, "master = Orin,旁路 held=1")
    st.apply({"t": 3, "master": "192.168.144.11"})
    ok, why = st.verdict()
    assert not ok and "192.168.144.11" in why
    st.apply({"t": 4, "master": "192.168.168.100", "held": False})
    assert not st.verdict()[0], "两条说法不一致按不行"


def _bag(path: Path, rows: dict[str, list[float]]) -> Path:
    db = path / "b_0.db3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE topics(id INTEGER PRIMARY KEY, name TEXT, type TEXT, "
                "serialization_format TEXT, offered_qos_profiles TEXT)")
    con.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, topic_id INTEGER, "
                "timestamp INTEGER, data BLOB)")
    for i, (name, ts) in enumerate(rows.items(), 1):
        con.execute("INSERT INTO topics VALUES(?,?,?,?,?)", (i, name, "x", "cdr", ""))
        con.executemany("INSERT INTO messages(topic_id,timestamp,data) VALUES(?,?,?)",
                        [(i, int(t * 1e9), b"") for t in ts])
    con.commit()
    con.close()
    return db


def _hz(hz, t0=1000.0, dur=10.0, gap=None):
    n = int(dur * hz)
    ts = [t0 + k / hz for k in range(n)]
    if gap is not None:
        ts = [t for t in ts if not gap[0] <= t - t0 < gap[1]]
    return ts


def _全(**over):
    rows = {n: _hz(max(hz * 1.1, 1.0)) for n, (hz, _) in {**C.REQUIRED, **C.LIO}.items()}
    rows.update(over)
    return rows


def test_完整的一组_PASS(tmp_path):
    r = C.check(_bag(tmp_path, _全()), "full", None)
    assert r["result"] == "PASS", r["topics"]


@pytest.mark.parametrize("name,ts,why", [
    ("/front_lidar", [], "没录上"),
    ("/odom/mc_odom", _hz(20), "频率"),
    ("/front_lidar/imu", _hz(220, gap=(3, 3.5)), "断档"),
])
def test_缺话题_频率不够_断档_FAIL(tmp_path, name, ts, why):
    r = C.check(_bag(tmp_path, _全(**{name: ts})), "full", None)
    assert r["result"] == "FAIL"
    assert any(row[0] == name and why in row[5] for row in r["topics"]), r["topics"]


def test_定位器没开的组_不要求_LIO(tmp_path):
    rows = _全()
    for n in C.LIO:
        rows.pop(n)
    db = _bag(tmp_path, rows)
    assert C.check(db, "nolio", None)["result"] == "PASS"
    assert C.check(db, "full", None)["result"] == "FAIL"


def test_录包期间控制权不在_Orin_FAIL(tmp_path):
    db = _bag(tmp_path, _全())
    log = tmp_path / "ctl.jsonl"
    orin, app = "192.168.168.100", "192.168.144.11"
    log.write_text("\n".join(json.dumps(e) for e in [
        {"t": 990.0, "master": orin}, {"t": 1004.0, "master": app}, {"t": 1006.0, "master": orin},
    ]), encoding="utf-8")
    r = C.check(db, "full", log)
    assert r["result"] == "FAIL" and app in r["control"]["why"]
    log.write_text(json.dumps({"t": 990.0, "master": orin}), encoding="utf-8")
    assert C.check(db, "full", log)["control"]["ok"]
    log.write_text(json.dumps({"t": 1001.0, "master": orin}), encoding="utf-8")
    assert not C.check(db, "full", log)["control"]["ok"], "监视晚开了,开头那段没覆盖"


# ------------------------------------------------------------- 取证分析 tools/loc_forensics.py
F = _load("loc_forensics")


@pytest.mark.parametrize("line,want", [
    ("2026-12-03T15:01:37.767835+0800 orin nexwar_sidecar[1]: x", "15:01:37.767"),
    ("[robot_remote-1] [0m[2026-12-03 15:13:38.950] [INFO] y", "15:13:38.950"),
    ("2026-12-03 15:03:40,084 INFO nexwar_agent z", "15:03:40.084"),
    ("1796281511.759563 [!!] 控制权", "15:05:11.759"),
])
def test_取证_四种行首时刻都认(line, want):
    assert F._iso(F.parse_time(line)) == want


def test_取证_日志里找量级_带钟差_截时间窗(tmp_path):
    log = tmp_path / "robot_remote.stdout"
    log.write_text("\n".join([
        "[robot_remote-1] [2026-04-17 12:58:00.000] reloc jump 1384.2 m",   # 换算后 15:14:21
        "[robot_remote-1] [2026-04-17 12:58:01.000] frame id:432",           # 432 不在 ±2% 内
        "[robot_remote-1] [2026-04-17 12:58:02.000] points 553000",          # 55 万 ±10%
        "[robot_remote-1] [2026-04-17 13:30:00.000] 1385 窗口外",
    ]), encoding="utf-8")
    rep = F.Report()
    mags = F.parse_mags("477,1385,550000:0.1", 0.02)
    t0 = F._stamp("2026-12-03 15:12:00")
    F.scan_log(log, 19880141.0, t0, t0 + 300, mags, rep)
    got = sorted((h.target, h.value) for h in rep.hits)
    assert got == [(1385.0, 1384.2), (550000.0, 553000.0)], got
    assert not rep.missing


def test_取证_连着的命中并成一段():
    rep = F.Report()
    for k in range(50):
        rep.hit(F.Hit(100.0 + k * 0.05, "/lio", "位置模长", 470.0, 477.0))
    rep.hit(F.Hit(110.0, "/lio", "位置模长", 470.0, 477.0))
    assert [(h.count, round(h.last_t, 2)) for h in rep.hits] == [(50, 102.45), (1, 110.0)]


def test_取证_时间窗里没有行要报出来(tmp_path):
    log = tmp_path / "a.log"
    log.write_text("2026-12-03T10:00:00.000000+0800 x 477\n", encoding="utf-8")
    rep = F.Report()
    F.scan_log(log, 0.0, F._stamp("2026-12-03 15:00:00"), F._stamp("2026-12-03 15:10:00"),
               F.parse_mags("477", 0.02), rep)
    assert rep.hits == [] and rep.missing and "钟差" in rep.missing[0]
