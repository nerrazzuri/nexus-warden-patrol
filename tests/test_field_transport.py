"""数据传输完整性(用户 12-05 P0):逐帧对雷达 ↔ 位姿、两次快照的增量、快照脱敏、远端脚本能跑。"""
from __future__ import annotations

import importlib.util
import re
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


FM = _load("lio_frame_match")
TD = _load("field_transport_delta")


def test_消息头时刻_从CDR里直接读():
    cdr = b"\x00\x01\x00\x00" + struct.pack("<iI", 1776401766, 100000000) + b"frame_id..."
    assert FM.header_stamp(cdr) == pytest.approx(1776401766.1)


def test_雷达断档_重复_乱序都数出来():
    t = [i * 0.1 for i in range(100)]
    del t[50:53]                       # 断 3 帧
    t.insert(10, t[10])                # 一帧重复
    t[20], t[21] = t[21], t[20]        # 一对乱序
    s = FM.series(t)
    assert s["duplicates"] == 1 and s["out_of_order"] == 1
    assert s["gaps"] == 1 and s["missing_by_gaps"] == 3 and s["gap_max_s"] == pytest.approx(0.4)


def test_定位器漏的帧_只算位姿首尾之间_扣掉固定偏差():
    lidar = [1000.0 + i * 0.1 for i in range(300)]
    # 位姿比雷达早 4 ms;第 0–49 帧还没起来(等初值),中间漏了 120–124 和 200
    odom = [x - 0.004 for i, x in enumerate(lidar) if i >= 50 and not 120 <= i <= 124 and i != 200]
    m = FM.match(lidar, odom)
    assert m["offset_s"] == pytest.approx(-0.004, abs=1e-6)
    assert m["lidar_in_window"] == 250 and m["processed"] == 244 and m["skipped"] == 6
    assert m["skip_runs"] == 2 and m["odom_unmatched"] == 0
    assert m["skip_runs_first"].startswith("7.0s×5")
    assert m["stalls"] == 0 and m["running_skipped"] == 6


def test_长停顿和运行中漏帧分开数():
    lidar = [i * 0.1 for i in range(1000)]
    odom = [x for i, x in enumerate(lidar) if not 300 <= i < 450 and i not in (600, 700)]
    m = FM.match(lidar, odom)
    assert m["stalls"] == 1 and m["stall_frames"] == 150 and m["stalls_list"] == "30.0s+15.0s"
    assert m["running_frames"] == 850 and m["running_skipped"] == 2
    assert m["running_processed_pct"] == pytest.approx(100 * 848 / 850, abs=1e-3)


def test_没有位姿_报_UNKNOWN_不报处理率():
    assert "note" in FM.match([1.0, 1.1], [])


NSTAT_B = "#kernel\nUdpRcvbufErrors 10 0.0\nUdpInErrors 10 0.0\nIpInReceives 100 0.0\n"
NSTAT_A = "#kernel\nUdpRcvbufErrors 250 0.0\nUdpInErrors 250 0.0\nIpInReceives 900 0.0\n"
LINK_B = '[{"ifname":"eth0","stats64":{"rx":{"packets":5,"dropped":1},"tx":{"dropped":0}}}]'
LINK_A = '[{"ifname":"eth0","stats64":{"rx":{"packets":99,"dropped":4},"tx":{"dropped":0}}}]'


def _snap(mono: float, nstat: str, link: str) -> str:
    return (f"##### orin 2026-12-07 mono={mono}\n===== nstat =====\n{nstat}"
            f"===== ip-json =====\n{link}\n===== ip-s-link =====\nx\n")


def test_增量_标出UDP缓冲区错误和网卡丢包(tmp_path):
    d = TD.delta(_snap(100.0, NSTAT_B, LINK_B), _snap(160.5, NSTAT_A, LINK_A))
    assert d["interval_s"] == 60.5
    assert d["watch"] == {"UdpRcvbufErrors": 240, "UdpInErrors": 240}
    assert d["nic_drops"]["eth0"]["rx_dropped"] == 3
    (tmp_path / "before-1-orin.txt").write_text(_snap(1.0, NSTAT_B, LINK_B))
    (tmp_path / "after-2-orin.txt").write_text(_snap(2.0, NSTAT_A, LINK_A))
    assert TD.main([str(tmp_path)]) == 0
    assert "全机计数" in (tmp_path / "delta.json").read_text()


def _redact(text: str) -> str:
    sh = (ROOT / "tools" / "field_transport_snapshot.sh").read_text()
    fn = re.search(r"^redact\(\) \{.*?^\}", sh, re.S | re.M).group(0)
    return subprocess.run(["bash", "-c", fn + "\nredact"], input=text, capture_output=True,
                          text=True, check=True).stdout


@pytest.mark.parametrize("line", [
    "ffmpeg -i rtsp://admin:Secr3t@192.168.168.168:8554/thermal -c copy",
    "curl https://user:hunter2@example.com/x",
    "env: TOKEN=abcdef123",
    "--password Secr3t",
    "api_key: abcd1234",
])
def test_快照脱敏_rtsp_URL账号_密码令牌都打码(line):
    out = _redact(line + "\n")
    assert "打码" in out
    for secret in ("Secr3t", "hunter2", "abcdef123", "abcd1234"):
        assert secret not in out


def test_快照脱敏_普通参数不动():
    s = "ros2 run super_lio super_lio_node --ros-args --params-file /opt/x.yaml\n"
    assert _redact(s) == s


@pytest.mark.parametrize("script", ["field_transport_snapshot.sh", "robot_disk_inventory.sh"])
def test_远端那段_bash_语法对(script, tmp_path):
    """远端脚本在 heredoc 里,``bash -n`` 查外层查不到它(12-05:标题里的括号让远端在半路报错)。"""
    sh = (ROOT / "tools" / script).read_text()
    body = re.search(r"<<'REMOTE'[^\n]*\n(.*?)\nREMOTE\n", sh, re.S).group(1)
    f = tmp_path / "remote.sh"
    f.write_text(body)
    r = subprocess.run(["bash", "-n", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    r = subprocess.run(["bash", "-n", str(ROOT / "tools" / script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_db3_直接读_不要ROS(tmp_path):
    import sqlite3
    con = sqlite3.connect(tmp_path / "g_0.db3")
    con.execute("CREATE TABLE topics(id INTEGER, name TEXT)")
    con.execute("CREATE TABLE messages(id INTEGER, topic_id INTEGER, timestamp INTEGER, data BLOB)")
    con.executemany("INSERT INTO topics VALUES (?, ?)",
                    [(1, "/front_lidar"), (2, "/nexwar_loc/lio/odom")])
    for i in range(30):
        cdr = b"\x00\x01\x00\x00" + struct.pack("<iI", 100 + i // 10, (i % 10) * 100_000_000)
        con.execute("INSERT INTO messages VALUES (?, 1, ?, ?)", (i, i, cdr))
        if i not in (5, 6):
            con.execute("INSERT INTO messages VALUES (?, 2, ?, ?)", (100 + i, i, cdr))
    con.commit()
    con.close()
    got = FM.read(tmp_path, ["/front_lidar", "/nexwar_loc/lio/odom", "/front_lidar/imu"])
    assert len(got["/front_lidar"]) == 30 and "/front_lidar/imu" not in got
    m = FM.match(got["/front_lidar"], got["/nexwar_loc/lio/odom"])
    assert m["skipped"] == 2 and m["skip_runs"] == 1


def test_用户1205_回放帧完整性_按录包元数据数_不够或数不出来都带invalid(tmp_path):
    def meta(d, topic, n):
        d.mkdir()
        (d / "metadata.yaml").write_text(f"    - topic_metadata:\n        name: {topic}\n"
                                         f"        type: t\n      message_count: {n}\n"
                                         "    - topic_metadata:\n        name: /front_lidar/imu\n"
                                         "      message_count: 99999\n")
        return d
    bag = meta(tmp_path / "bag", "/front_lidar", 846)
    assert "invalid" not in FM.integrity(bag, meta(tmp_path / "a", "/lio/odom", 833))   # 98.5%
    bad = FM.integrity(bag, meta(tmp_path / "b", "/lio/odom", 261))                     # 修复前
    assert "30.9%" in bad["invalid"]
    assert "UNKNOWN" in FM.integrity(bag, tmp_path / "没有")["invalid"]
    assert FM.meta_count(bag, "/front_lidar") == 846          # 不会数成 /front_lidar/imu


def test_帧完整性要求_工具和定位包同一个值():
    spec = importlib.util.spec_from_file_location(
        "sl", ROOT / "packages/localizer/src/nexwar_localizer/superlio.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.REPLAY_MIN_FRAME_RATIO == FM.MIN_FRAME_RATIO


def _db3(d, topic, stamps):
    import sqlite3
    d.mkdir()
    con = sqlite3.connect(d / "x_0.db3")
    con.execute("CREATE TABLE topics(id INTEGER, name TEXT)")
    con.execute("CREATE TABLE messages(id INTEGER, topic_id INTEGER, timestamp INTEGER, data BLOB)")
    con.execute("INSERT INTO topics VALUES (1, ?)", (topic,))
    for i, t in enumerate(stamps):
        s = int(t)
        cdr = b"\x00\x01\x00\x00" + struct.pack("<iI", s, round((t - s) * 1e9)) + b"x" * 64
        con.execute("INSERT INTO messages VALUES (?, 1, ?, ?)", (i, i, cdr))
    con.commit()
    con.close()
    return d


def test_用户1205_重定位起步等初值不算丢_中途停顿照算(tmp_path):
    """12-05 B02:按条数 82%(起步那段等初值没位姿),逐帧对时 98.4%。"""
    lidar = [100 + i * 0.1 for i in range(200)]
    bag = _db3(tmp_path / "bag", "/front_lidar", lidar)
    late = _db3(tmp_path / "late", "/lio/odom", lidar[40:])            # 起步 40 帧没位姿
    d = FM.integrity(bag, late)
    assert d["method"].startswith("逐帧") and d["ratio"] == 1.0 and "invalid" not in d
    stall = _db3(tmp_path / "stall", "/lio/odom", lidar[:80] + lidar[120:])   # 中途停 40 帧
    assert "80.0%" in FM.integrity(bag, stall)["invalid"]
