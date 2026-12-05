"""SF8 开发阶段 4:CI 隔离的守卫。

- 真 broker 测试找不到 mosquitto 时一律走 ``conftest.no_mosquitto``:集成层设
  ``NEXWAR_REQUIRE_MOSQUITTO=1`` 时判失败,不会全跳过还显示绿;
- CI 集成层确实设了这个变量;
- 起飞前存储检查在测试里用受控的盘(研究 CI-1),生产代码照旧量真盘。
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]


def test_真broker测试不直接写skip_都走no_mosquitto():
    bad = []
    for f in sorted(HERE.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr == "skip" and node.args \
                    and isinstance(node.args[0], ast.Constant) \
                    and "mosquitto" in str(node.args[0].value).lower():
                bad.append(f"{f.name}:{node.lineno}")
    assert not bad, f"直接 pytest.skip 了 mosquitto,改用 no_mosquitto:{bad}"


def test_CI集成层要求mosquitto():
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    job = ci.split("\n  integration:", 1)[1]
    assert 'NEXWAR_REQUIRE_MOSQUITTO: "1"' in job.split("\n  desktop:", 1)[0]


def test_要求mosquitto时找不到就失败_不跳过(tmp_path):
    t = tmp_path / "test_x.py"
    t.write_text("from conftest import no_mosquitto\n\ndef test_a():\n    no_mosquitto('x')\n")
    (tmp_path / "conftest.py").write_text(
        "import os, pytest\n" + _helper_src())
    env = {**os.environ, "NEXWAR_REQUIRE_MOSQUITTO": "1"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(t)],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "1 failed" in r.stdout, r.stdout
    env.pop("NEXWAR_REQUIRE_MOSQUITTO")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(t)],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "1 skipped" in r.stdout, r.stdout


def _helper_src() -> str:
    tree = ast.parse((HERE / "conftest.py").read_text(encoding="utf-8"))
    [fn] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "no_mosquitto"]
    return ast.get_source_segment((HERE / "conftest.py").read_text(encoding="utf-8"), fn) + "\n"


@pytest.mark.real_disk
def test_生产起飞前检查仍量真盘():
    import shutil

    from nexwar_agent.engine import preflight
    assert preflight.shutil is shutil
