"""全仓测试共用的会话开头检查:子进程加载的是不是这份检出的代码(``tools/import_provenance.py``)。

很多测试起 ``sys.executable -m nexwar_…`` 子进程;解释器里的可编辑安装要是指向别的检出(worktree 里
用主目录的 venv 就是这样),子进程测的是别处的代码,测试绿了也不说明这份代码对。错版本 → 直接中止。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parent / "tools" / "import_provenance.py"


def pytest_sessionstart(session: pytest.Session) -> None:
    if hasattr(session.config, "workerinput"):       # xdist 工作进程:主进程查过了
        return
    spec = importlib.util.spec_from_file_location("import_provenance", _TOOL)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    problems = mod.check()
    if problems:
        pytest.exit("子进程会加载别处的代码(错版本,测试结果不算数):\n  " + "\n  ".join(problems)
                    + "\n在这份检出里重新 pip install -e(见 ci.yml),或用指向它的 venv。",
                    returncode=3)
