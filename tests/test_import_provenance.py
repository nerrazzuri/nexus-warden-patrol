"""CI 子进程版本检查(Phase 6 P1):子进程实际加载的源码必须是本检出;故意让它加载「别处的 master」
必须被抓出来(反例)。根目录 conftest 在会话开始时跑同一个检查,错版本直接中止。"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("import_provenance",
                                               ROOT / "tools" / "import_provenance.py")
P = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(P)


def test_本次测试的子进程加载的是本检出():
    found = P.probe()
    assert found["nexwar_agent"].startswith(str(ROOT)), found
    assert P.verify(found) == []


def _假master(tmp: Path, body: str) -> Path:
    pkg = tmp / "master" / "packages" / "robot-agent" / "src" / "nexwar_agent"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(body, encoding="utf-8")
    return pkg.parent


def test_反例_子进程误加载别处的_master_必须报错版本(tmp_path):
    src = _假master(tmp_path, '"""别处的 master"""\n')
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(src), *filter(None, [os.environ.get("PYTHONPATH")])])}
    found = P.probe(sys.executable, env)
    assert found["nexwar_agent"].startswith(str(src))
    bad = P.verify(found)
    assert len(bad) == 1 and "nexwar_agent" in bad[0] and "不在本检出" in bad[0]
    assert "内容与本检出不同" in bad[0]


def test_反例_内容碰巧一样也算错版本(tmp_path):
    mine = (ROOT / "packages" / "robot-agent" / "src" / "nexwar_agent" / "__init__.py").read_text(
        encoding="utf-8")
    src = _假master(tmp_path, mine)
    bad = P.verify({"nexwar_agent": str(src / "nexwar_agent" / "__init__.py")})
    assert len(bad) == 1 and "内容与本检出相同" in bad[0]


def test_没装的包不算错版本():
    assert P.verify({"nexwar_sim": "ERR ModuleNotFoundError: No module named 'x'"}) == []
