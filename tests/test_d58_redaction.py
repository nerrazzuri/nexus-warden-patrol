"""D58 SF7 独立反例回归:研究线 25 种泄漏形式(R59,``p5-sf7-handoff-D58.md``)在**当前**打码块上复测。

全部是假标记(``FAKE<id>``),不放真实机密。打码块从 ``tools/nexwar_evidence_collect.sh`` 里按研究线
同样的边界(``K='(pin|`` 到 ``red -name 'env'`` 那一行)截出来原样跑。

| 要求 | 测试 |
|---|---|
| 25 种形式都打掉 | ``test_25种形式_都打掉`` |
| 不过度打码(keyframes、普通数字、普通 type) | ``test_对照_不该打的不打`` |
| 结构打码失败 → 整包不可外发,不靠猜 | ``test_结构打码跑不了_整包不可外发`` |
| 端到端:真实收集范围里的数组、下一行值、PEM、YAML 列表 | ``test_端到端_*`` |
| 报告本身不带值 | 每条端到端都核 manifest |
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tests.test_evidence import _exe, _run, world  # noqa: F401 - world 是夹具

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "nexwar_evidence_collect.sh"

#: (编号, 文件名, 内容) —— 研究线 25 种形式的重建(措辞不同,形式相同)
CASES = [
    ("j1", "cfg.json", '{"password": "FAKEj1"}'),
    ("j2", "cfg2.json", '{"pin": 1234FAKEj2}'),
    ("j3", "cameras.json", '{"url": "rtsp://admin:FAKEj3@10.0.0.5:554/s1"}'),
    ("j4", "cfg4.json", '{"auth": {"value": "FAKEj4", "type": "token"}}'),
    ("j5", "cfg5.json", '{"wifi": {"psk": "FAKEj5"}}'),
    ("j6", "cfg6.json", '{"api_key":"FAKEj6"}'),
    ("j7", "cfg7.json", '{\n  "password":\n    "FAKEj7"\n}'),
    ("j8", "cfg8.json", '{"secrets": ["FAKEj8"]}'),
    ("j9", "cfg9.json", '{"headers": {"Authorization": "Basic FAKEj9"}}'),
    ("l1", "agent.log", "connecting rtsp://admin:FAKEl1@cam/stream"),
    ("l2", "agent2.log", "Authorization: Bearer FAKEl2"),
    ("l3", "agent3.log", "login password=FAKEl3 ok"),
    ("l4", "agent4.log", "GET /api?access_token=FAKEl4&x=1"),
    ("l5", "agent5.log", 'payload {"password": "FAKEl5"}'),
    ("l6", "agent6.log", "-----BEGIN PRIVATE KEY-----\nFAKEl6\n-----END PRIVATE KEY-----"),
    ("l7", "agent7.txt", "wifi psk: FAKEl7"),
    ("l8", "agent8.log", "PIN code FAKEl8 accepted"),
    ("y1", "cfg.yaml", "password: FAKEy1"),
    ("y2", "cfg2.yaml", "db:\n  url: postgres://u:FAKEy2@h/db"),
    ("y3", "cfg3.yml", 'token: "FAKEy3"'),
    ("y4", "cfg4.yaml", "secrets:\n  - FAKEy4"),
    ("e1", "env", "ROBOT_PASSWORD=FAKEe1"),
    ("e2", "env2", "ROBOT_PASSWORD=FAKEe2"),
    ("c1", "app.conf", "password = FAKEc1"),
    ("c2", "app.ini", "[db]\npass=FAKEc2"),
]


def _block() -> str:
    s = SCRIPT.read_text()
    a = s.index("K='(pin|")
    b = s.index("\n", s.index("red -name 'env'"))
    return s[a:b]


def _redact(d: Path, path_env: str | None = None) -> None:
    env = dict(os.environ)
    if path_env is not None:
        env["PATH"] = path_env
    subprocess.run(["bash", "-c", f'S="{d}"; ROLE=t\n' + _block()], check=True, env=env,
                   timeout=60)


def test_25种形式_都打掉(tmp_path):
    assert len(CASES) == 25
    for _, f, body in CASES:
        (tmp_path / f).write_text(body + "\n")
    _redact(tmp_path)
    leaked = [i for i, f, _ in CASES if f"FAKE{i}" in (tmp_path / f).read_text()]
    assert leaked == []
    res = tmp_path / "redaction/t.structural.residue.tsv"
    # j2 本身不是合法 JSON:值已经被打掉,但结构打码解析不了 → 照样记一条(整包不可外发)
    assert "cfg2.json\t0\tjson_unparsed" in res.read_text()


def test_对照_不该打的不打(tmp_path):
    (tmp_path / "build.json").write_text(
        '{"keyframes": 2943, "fps": 25, "type": "lidar", "value": 7, "map_id": "main"}')
    (tmp_path / "frames.yaml").write_text("keyframe_count: 5\nspin: true\nitems:\n  - a\n")
    (tmp_path / "agent.log").write_text("pinned map main; keyframes 2943; spinning 0.3 rad/s\n")
    _redact(tmp_path)
    b = json.loads((tmp_path / "build.json").read_text())
    assert b == {"keyframes": 2943, "fps": 25, "type": "lidar", "value": 7, "map_id": "main"}
    want = "keyframe_count: 5\nspin: true\nitems:\n  - a\n"
    assert (tmp_path / "frames.yaml").read_text() == want
    assert "keyframes 2943" in (tmp_path / "agent.log").read_text()


def test_结构打码跑不了_整包不可外发(tmp_path):
    fb = tmp_path / "fb"
    fb.mkdir()
    _exe(fb / "python3", "exit 1")
    d = tmp_path / "p"
    d.mkdir()
    (d / "cfg.json").write_text('{"a": 1}')
    _redact(d, path_env=f"{fb}:{os.environ['PATH']}")
    assert "structural_failed" in (d / "redaction/t.structural.residue.tsv").read_text()


def test_端到端_数组_下一行_PEM_YAML列表_打掉且可外发(world, monkeypatch):  # noqa: F811
    root = world["root"]
    (root / "etc/nexwar/creds.json").write_text(
        '{\n "password":\n   "FAKEe2e1",\n "secrets": ["FAKEe2e2"], "fps": 25}')
    (root / "tmp/nexwar_localizer/x.yaml").write_text("tokens:\n  - FAKEe2e3\nrate: 10\n")
    _exe(world["bin"] / "journalctl",
         'case "$*" in *-u\\ nexwar_agent*) echo "-----BEGIN RSA PRIVATE KEY-----"; '
         'echo FAKEe2e4; echo "-----END RSA PRIVATE KEY-----"; echo "PIN is FAKEe2e5";; '
         '*--list-boots*) echo " 0 abc";; *) echo "line";; esac')
    rc, out = _run(world, monkeypatch)
    text = "\n".join(p.read_bytes().decode("utf-8", "replace")
                     for p in out.rglob("*") if p.is_file())
    for i in range(1, 6):
        assert f"FAKEe2e{i}" not in text, i
    m = json.loads((out / "manifest.json").read_text())
    assert m["shareable"] is True, m["redaction_residue"]
    assert json.loads((out / "config/robot-C1/creds.json").read_text())["fps"] == 25


def test_端到端_结构打码失败_不可外发_报告不带值(world, monkeypatch):  # noqa: F811
    _exe(world["bin"] / "python3", "exit 1")
    (world["root"] / "etc/nexwar/creds.json").write_text('{"secrets": ["FAKEe2e6"]}')
    rc, out = _run(world, monkeypatch)
    m = json.loads((out / "manifest.json").read_text())
    assert rc == 3 and m["shareable"] is False
    assert any(h["kind"] == "structural_failed" for h in m["redaction_residue"])
    assert "FAKEe2e6" not in json.dumps(m)


def test_残留_打码规则管不到的_已知值原文出现就不可外发(world, monkeypatch):  # noqa: F811
    """随手写进日志的口令不在任何打码规则里;机器上已知的值以原文出现会被核出 → 不可外发。
    编码过的(base64 等)连这一道也过不了:**残留,不宣称能打**。"""
    root = world["root"]
    (root / "etc/nexwar/env").write_text("CAM_PASS=FAKEenc77\n")
    _exe(world["bin"] / "journalctl",
         'case "$*" in *-u\\ nexwar_agent*) echo "login FAKEenc77 ok";; '
         '*--list-boots*) echo " 0 abc";; *) echo "line";; esac')
    rc, out = _run(world, monkeypatch)
    m = json.loads((out / "manifest.json").read_text())
    assert rc == 3 and m["shareable"] is False and "FAKEenc77" not in json.dumps(m)
