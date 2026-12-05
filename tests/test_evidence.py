"""现场证据包工具(tools/nexwar_evidence.py,nav-foundation P0-B):假机器人文件树、假命令。"""

from __future__ import annotations

import http.server
import importlib.util
import io
import json
import os
import stat
import tarfile
import threading
import urllib.parse
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "nexwar_evidence.py"
_spec = importlib.util.spec_from_file_location("nexwar_evidence", TOOL)
E = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(E)

SECRET_PIN = "PIN-731942"
SECRET_TOKEN = "tok-QQ5Z81"
SECRET_BEARER = "brr-K2M9X4"
SECRET_YAML = "yml-W7E3"


def _exe(p: Path, body: str) -> None:
    p.write_text("#!/bin/bash\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    """假机器人(文件树 + 假命令)、假 ssh。"""
    root = tmp_path / "robot"
    (root / "etc/nexwar/tls").mkdir(parents=True)
    (root / "etc/nexwar/env").write_text(f"NEXWAR_SITE=10.0.0.1\nDEVICE_PIN={SECRET_PIN}\n")
    (root / "etc/nexwar/registration.json").write_text(
        json.dumps({"robot_id": "C1", "token": SECRET_TOKEN, "keyframes": 2943}))
    (root / "etc/nexwar/lidars.json").write_text('{"front": {"x": 0.3}}')
    (root / "etc/nexwar/tls/robot.key").write_text("PRIVATE")
    (root / "etc/nexwar/persons.key").write_text("PRIVATE2")
    (root / "etc/nexwar/api_token.json").write_text('{"v": "PRIVATE3"}')
    (root / "tmp/nexwar_localizer").mkdir(parents=True)
    (root / "tmp/nexwar_localizer/superlio-reloc.yaml").write_text(
        f"ros__parameters:\n  api_key: {SECRET_YAML}\n  keyframe_count: 5\n")
    m = root / "var/lib/nexwar/agent/maps/main/20261202-2"
    m.mkdir(parents=True)
    (m / "build.json").write_text('{"keyframes": 2943}')
    (m / "map.pcd").write_bytes(b"PCDDATA")
    (root / "var/lib/nexwar/agent/maps/active.json").write_text('{"map_id": "main"}')
    bag = root / "var/lib/nexwar/agent/mapbags/map-20261202-2"
    bag.mkdir(parents=True)
    (bag / "metadata.yaml").write_text("rosbag2_bagfile_information:\n  version: 5\n")
    (bag / "data.mcap").write_bytes(b"x" * 100)
    (root / "opt/nexwar/rel-39").mkdir(parents=True)
    (root / "opt/nexwar/rel-39/VERSION").write_text("rc.1-39-7ef68c0e\n")
    (root / "opt/nexwar/current").symlink_to(root / "opt/nexwar/rel-39")

    fb = tmp_path / "fakebin"
    fb.mkdir()
    _exe(fb / "journalctl", 'case "$*" in *-u\\ nexwar_localizer*) '
         f'echo "2026-12-03T08:31:00 loc: 重定位之后第一帧离给的位置 1.7 m"; '
         f'echo "Authorization: Bearer {SECRET_BEARER}";; '
         '*--list-boots*) echo " 0 abc Wed 2026-12-03";; *) echo "-- No entries --";; esac')
    _exe(fb / "systemctl", 'echo "ActiveState=active"')
    for c in ("chronyc", "timedatectl", "iw", "ip", "dpkg-query"):
        _exe(fb / c, f'echo "{c} ok"')
    _exe(fb / "tailscale", 'echo "tailscale not running" >&2; exit 1')

    ssh = tmp_path / "fake-ssh"
    _exe(ssh, 'while [ $# -gt 0 ]; do case "$1" in -o|-p) shift 2;; *) break;; esac; done\n'
         'shift\nexec env ROOT="$FAKE_ROOT" PATH="$FAKE_BIN:$PATH" bash -c "$*"')
    dead = tmp_path / "dead-ssh"
    _exe(dead, 'echo "ssh: connect to host: No route to host" >&2; exit 255')
    lroot = tmp_path / "laptop"
    lroot.mkdir()
    return {"root": root, "bin": fb, "ssh": ssh, "dead": dead, "laptop": lroot, "tmp": tmp_path}


def _local(w: dict[str, Path]) -> str:
    return f"env ROOT={w['laptop']} PATH={w['bin']}:{os.environ['PATH']} bash -c"


def _run(w: dict[str, Path], monkeypatch: pytest.MonkeyPatch, *extra: str,
         ssh: str = "ssh") -> tuple[int, Path]:
    monkeypatch.setenv("FAKE_ROOT", str(w["root"]))
    monkeypatch.setenv("FAKE_BIN", str(w["bin"]))
    out = w["tmp"] / "pack"
    rc = E.collect(["--since", "2026-12-03 08:00", "--until", "2026-12-03 09:00",
                    "--out", str(out), "--robot-ssh", "C1=robot@fake",
                    "--ssh-cmd", str(w[ssh]), "--local-cmd", _local(w), *extra])
    return rc, out


def _all_text(out: Path) -> str:
    return "\n".join(p.read_bytes().decode("utf-8", "replace")
                     for p in out.rglob("*") if p.is_file())


def test_collects_robot_logs_config_maps_and_bag_list(world, monkeypatch):
    rc, out = _run(world, monkeypatch)
    assert rc == 2                                     # 没给站点、没给事件:不齐
    log = (out / "logs/robot-C1/nexwar_localizer.log").read_text()
    assert "1.7 m" in log
    assert (out / "config/robot-C1/lidars.json").is_file()
    assert (out / "config/robot-C1/localizer/superlio-reloc.yaml").is_file()
    assert (out / "maps/robot-C1/main/20261202-2/build.json").is_file()
    assert not (out / "maps/robot-C1/main/20261202-2/map.pcd").exists()     # 默认不带点云
    tsv = (out / "raw_bags/robot-C1/bags.tsv").read_text()
    assert "mapbags/map-20261202-2" in tsv
    assert (out / "raw_bags/robot-C1/map-20261202-2/metadata.yaml").is_file()
    assert "rc.1-39-7ef68c0e" in (out / "versions/robot-C1/VERSION").read_text()
    m = json.loads((out / "manifest.json").read_text())
    assert m["complete"] is False
    items = {x["item"] for x in m["missing"]}
    assert "logs/site/support-bundle.tar.gz" in items and "events.json" in items
    assert "network/robot-C1/tailscale-status.json" in items                 # 命令失败要记缺
    assert {"robot-C1", "laptop"} <= set(m["clocks"])
    assert abs(m["clocks"]["robot-C1"]["offset_s"]) < 5
    assert (out / "ground_truth/README.md").is_file()
    assert E.verify([str(out)]) == 0


def test_secrets_never_reach_the_pack(world, monkeypatch):
    _, out = _run(world, monkeypatch)
    text = _all_text(out)
    for s in (SECRET_PIN, SECRET_TOKEN, SECRET_BEARER, SECRET_YAML, "PRIVATE"):
        assert s not in text, s
    assert "DEVICE_PIN=***" in (out / "config/robot-C1/env").read_text()
    reg = json.loads((out / "config/robot-C1/registration.json").read_text())
    assert reg["token"] == "***" and reg["keyframes"] == 2943                 # 不误打 keyframes
    y = (out / "config/robot-C1/localizer/superlio-reloc.yaml").read_text()
    assert "api_key: ***" in y and "keyframe_count: 5" in y
    assert not list(out.rglob("*.key"))


def test_full_maps_take_point_clouds(world, monkeypatch):
    _, out = _run(world, monkeypatch, "--maps", "full")
    assert (out / "maps/robot-C1/main/20261202-2/map.pcd").read_bytes() == b"PCDDATA"


def test_unreachable_robot_is_reported_not_hidden(world, monkeypatch):
    rc, out = _run(world, monkeypatch, ssh="dead")
    assert rc == 2
    m = json.loads((out / "manifest.json").read_text())
    why = {x["item"]: x["why"] for x in m["missing"]}
    assert "robot-C1" in why and "连不上" in why["robot-C1"]
    assert "clock/robot-C1" in why
    assert (out / "logs/laptop").is_dir()                                   # 本机的照收


def test_does_not_overwrite_an_existing_pack(world, monkeypatch):
    _run(world, monkeypatch)
    with pytest.raises(SystemExit):
        _run(world, monkeypatch)


def test_verify_catches_changed_files(world, monkeypatch):
    _, out = _run(world, monkeypatch)
    (out / "config/robot-C1/lidars.json").write_text("{}")
    assert E.verify([str(out)]) == 1


def test_events_file_is_copied(world, monkeypatch):
    ev = world["tmp"] / "ev.json"
    ev.write_text(json.dumps({"events": [{"at": "2026-12-03T08:31", "what": "设位置被拒"}]}))
    _, out = _run(world, monkeypatch, "--events", str(ev))
    assert json.loads((out / "events.json").read_text())["events"][0]["what"] == "设位置被拒"
    items = {x["item"] for x in json.loads((out / "manifest.json").read_text())["missing"]}
    assert "events.json" not in items


def test_site_bundle_with_token(world, monkeypatch):
    seen: dict[str, str] = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["path"] = self.path
            seen["auth"] = self.headers.get("Authorization", "")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"BUNDLE")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tok = world["tmp"] / "tok"
    tok.write_text("abc123\n")
    try:
        _, out = _run(world, monkeypatch, "--site-url", f"http://127.0.0.1:{srv.server_port}",
                      "--site-token-file", str(tok))
    finally:
        srv.shutdown()
    assert (out / "logs/site/support-bundle.tar.gz").read_bytes() == b"BUNDLE"
    assert seen["auth"] == "Bearer abc123"
    q = urllib.parse.parse_qs(urllib.parse.urlparse(seen["path"]).query)
    assert q["robot"] == ["C1"]
    span = int(q["to"][0]) - int(q["from"][0])
    assert span == (3600 + 2 * E.PAD_S) * 1000
    m = json.loads((out / "manifest.json").read_text())
    assert "abc123" not in json.dumps(m)


def _tar(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in entries.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def test_untar_refuses_unsafe_and_secret_paths(tmp_path):
    c = E.Collect(tmp_path, 0, 1)
    c.untar(_tar({"../evil": b"x", "/abs": b"x", "./config/r/tls/robot.key": b"k",
                  "./config/r/ok.json": b"{}"}), "r")
    assert (tmp_path / "config/r/ok.json").is_file()
    assert not (tmp_path.parent / "evil").exists()
    assert not list(tmp_path.rglob("*.key"))
    assert len(c.dropped) == 3


def test_parse_time():
    assert E.parse_time("1764750000") == 1764750000
    assert E.parse_time("1764750000000") == 1764750000
    assert E.parse_time("2026-12-03T08:00:00+08:00") == E.parse_time("2026-12-03T00:00:00+00:00")


def test_robot_units_match_agent():
    from nexwar_agent.ops import OUR_UNITS
    assert tuple(E.ROBOT_UNITS) == tuple(OUR_UNITS)


def test_insecure_tls_only_for_localhost():
    with pytest.raises(SystemExit):
        E.tls_context("https://10.0.0.5:8443", None, True)
    E.tls_context("https://127.0.0.1:8443", None, True)


# ------------------------------------------------------------ SF7(开发阶段 4)

SECRET_RTSP_PW = "rtspPw-9Q2"
SECRET_NUM_PIN = 482913


def test_sf7_rtsp_url_password_and_numeric_pin_are_redacted(world, monkeypatch):
    """热像 RTSP 地址里带口令;JSON 里的数字 PIN 不带引号 —— 以前都会原样进包。"""
    root = world["root"]
    (root / "etc/nexwar/thermal.json").write_text(json.dumps(
        {"url": f"rtsp://admin:{SECRET_RTSP_PW}@192.168.1.64:554/ch1", "device_pin": SECRET_NUM_PIN,
         "fps": 25}))
    (root / "etc/nexwar/env").write_text(
        f"THERMAL_URL=rtsp://admin:{SECRET_RTSP_PW}@10.0.0.9/s\nDEVICE_PIN=1\n")
    _exe(world["bin"] / "journalctl",
         'case "$*" in *-u\\ nexwar_agent*) '
         f'echo "2026-12-03T08:31:00 open rtsp://admin:{SECRET_RTSP_PW}@10.0.0.9/s '
         f'pin={SECRET_NUM_PIN}";; '
         '*--list-boots*) echo " 0 abc";; *) echo "line";; esac')
    _, out = _run(world, monkeypatch)
    text = _all_text(out)
    assert SECRET_RTSP_PW not in text and str(SECRET_NUM_PIN) not in text
    th = json.loads((out / "config/robot-C1/thermal.json").read_text())
    assert th["url"].startswith("rtsp://***:***@192.168.1.64") and th["device_pin"] == "***"
    assert th["fps"] == 25                                   # 不误打普通数字
    assert "rtsp://***:***@" in (out / "logs/robot-C1/nexwar_agent.log").read_text()


def test_sf7_service_with_no_log_lines_is_missing_not_complete(world, monkeypatch):
    """journal 只回「-- No entries --」(服务没跑、日志被轮转、12-03 那样 journal 丢了):记缺。"""
    _, out = _run(world, monkeypatch)
    m = json.loads((out / "manifest.json").read_text())
    items = {x["item"]: x["why"] for x in m["missing"]}
    assert "logs/robot-C1/nexwar_agent.log" in items and "一条日志都没有" in \
        items["logs/robot-C1/nexwar_agent.log"]
    assert "logs/robot-C1/nexwar_localizer.log" not in items       # 有真日志的不算缺


# ---- DEV-42 SF7 补充:嵌套 / 编码的 URL、日志里的明文(合成假机密,不是真口令)----
SECRET_NEST = "nestPW-6Q1"
SECRET_ESC = "escPW-8T4"
SECRET_PCT = "pctPW-2K7"
SECRET_BASIC_RAW = "admin:basicPW-5R2"
SECRET_JLOG = "jlogPW-9W3"
SECRET_PWD = "pwdQ-4V8"


def _sf7_more(world):
    import base64
    b64 = base64.b64encode(SECRET_BASIC_RAW.encode()).decode()
    lines = [
        f"open http://gw.local/?u=rtsp://admin:{SECRET_NEST}@10.0.0.9/s",       # 嵌套 URL
        f'cfg {{"url": "rtsp:\\/\\/admin:{SECRET_ESC}@10.0.0.9\\/s"}}',          # JSON 转义的斜杠
        f"redirect=rtsp%3A%2F%2Fadmin%3A{SECRET_PCT}%40cam.local%2Fs",       # 百分号编码
        f"Authorization: Basic {b64}",                                           # Basic 认证
        f'resp {{"user": "ops", "password": "{SECRET_JLOG}"}}',                  # 日志里的 JSON
        f"GET /api?user=ops&pwd={SECRET_PWD}&x=1",                               # 查询参数
    ]
    body = "; ".join(f'echo \'{ln}\'' for ln in lines)
    _exe(world["bin"] / "journalctl",
         'case "$*" in *-u\\ nexwar_agent*) ' + body + ';; '
         '*--list-boots*) echo " 0 abc";; *) echo "line";; esac')
    (world["root"] / "etc/nexwar/cam.json").write_text(
        '{"url": "rtsp:\\/\\/admin:' + SECRET_ESC + '@10.0.0.9\\/s", "fps": 25}')
    return b64


def test_sf7_nested_and_encoded_urls_and_log_plaintext_are_redacted(world, monkeypatch):
    b64 = _sf7_more(world)
    _, out = _run(world, monkeypatch)
    text = _all_text(out)
    for s in (SECRET_NEST, SECRET_ESC, SECRET_PCT, SECRET_JLOG, SECRET_PWD, b64):
        assert s not in text, s
    log = (out / "logs/robot-C1/nexwar_agent.log").read_text()
    assert "rtsp://***:***@10.0.0.9" in log and "%3A%2F%2F***%3A***%40" in log
    m = json.loads((out / "manifest.json").read_text())
    assert m["shareable"] is True and not m["redaction_residue"]
    assert json.loads((out / "config/robot-C1/cam.json").read_text())["fps"] == 25


def test_sf7_secret_value_that_survives_redaction_makes_pack_not_shareable(world, monkeypatch):
    """打码规则管不到的形式(二次编码、随手写进日志的口令):机器上已知的机密值还在包里
    → 整包标不可外发,只列文件名和行号,不列值。"""
    root = world["root"]
    (root / "etc/nexwar/env").write_text(f"NEXWAR_SITE=10.0.0.1\nCAM_PASS={SECRET_NEST}\n")
    _exe(world["bin"] / "journalctl",
         'case "$*" in *-u\\ nexwar_agent*) '
         f'echo "debug: camera login ok with {SECRET_NEST} (double %25{SECRET_NEST})";; '
         '*--list-boots*) echo " 0 abc";; *) echo "line";; esac')
    rc, out = _run(world, monkeypatch)
    m = json.loads((out / "manifest.json").read_text())
    assert m["shareable"] is False and rc == 3
    hits = m["redaction_residue"]
    assert any(h["path"].endswith("nexwar_agent.log") for h in hits)
    assert SECRET_NEST not in json.dumps(m)                  # manifest 本身不带值


def test_sf7_residual_url_credentials_pattern_makes_pack_not_shareable(tmp_path):
    """桌面这头最后一道:打码以后还剩「scheme://用户:口令@」这类格式(不管值是不是已知)→ 不可外发。"""
    d = tmp_path / "p"
    (d / "logs").mkdir(parents=True)
    (d / "logs/a.log").write_text("x ftp://bob:leftover@h/ y\nok rtsp://***:***@h\n")
    (d / "logs/b.log").write_text("Authorization: Basic Ym9iOmxlZnRvdmVy\n")
    hits = E.residue_scan(d)
    kinds = {(h["path"], h["kind"]) for h in hits}
    assert ("logs/a.log", "url_userinfo") in kinds and ("logs/b.log", "basic_auth") in kinds
    assert all("leftover" not in json.dumps(h) for h in hits)
    assert not [h for h in hits if h["line"] == 2 and h["path"] == "logs/a.log"]
