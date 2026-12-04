"""子进程加载的是不是**这份检出**的代码(Phase 6 P1「CI 子进程版本检查」)。

测试里大量 ``sys.executable -m nexwar_agent.main`` 这类子进程;它们按解释器的 ``sys.path`` 找包。
开发机的 venv 是可编辑安装,``.pth`` 指向**装的那份**检出(多半是主目录):在 worktree 里跑测试,
测的是 worktree,子进程跑的却是主目录的代码 —— 测试绿了也不说明这份代码对。

:func:`probe` 用给定的解释器和环境起一个子进程,打出每个包实际加载的文件;:func:`verify` 核对:
文件必须在本检出里;不在的报出来,并比对它跟本检出同名文件的 sha256(源码指纹:内容相同 / 不同)。
有一个不在就是错版本 —— 内容碰巧相同也算错(下一次改动就不同了)。
根目录 ``conftest.py`` 在测试会话开始时调它,错版本直接中止整次测试。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: 本仓库的顶层包(packages/*/src 与 src 下)。
PACKAGES = ("nexwar_contract", "nexwar_localizer", "nexwar_agent", "nexwar_site",
            "nexwar_adapter_sim", "nexwar_adapter_d1max", "nexwar_patrol", "nexwar_sim")
_PROBE = (
    "import importlib, json, sys\n"
    "out = {}\n"
    "for m in sys.argv[1:]:\n"
    "    try:\n"
    "        out[m] = importlib.import_module(m).__file__\n"
    "    except Exception as e:\n"
    "        out[m] = 'ERR ' + type(e).__name__ + ': ' + str(e)[:200]\n"
    "print(json.dumps(out))\n"
)


def probe(python: str = sys.executable, env: Mapping[str, str] | None = None,
          packages: Sequence[str] = PACKAGES, cwd: Path | None = None) -> dict[str, str]:
    """子进程里 import 每个包,回 ``{包: __file__ 或 'ERR …'}``。``cwd`` 默认用根目录之外的地方,
    免得当前目录本身把检出塞进 ``sys.path``(那样掩盖了子进程平时的真实情况)。"""
    r = subprocess.run([python, "-c", _PROBE, *packages], env=dict(env or os.environ),
                       cwd=str(cwd or Path("/")), capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"探测子进程失败:{r.stderr[-500:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify(found: Mapping[str, str], root: Path = ROOT) -> list[str]:
    """回问题清单(空 = 全部来自本检出且内容一致)。import 不了的包不算错版本(某些组没装它)。"""
    root = root.resolve()
    bad = []
    for mod, f in found.items():
        if f is None or f.startswith("ERR "):
            continue
        p = Path(f).resolve()
        if p.is_relative_to(root):
            continue
        # 检出外的:按包内相对路径找本检出的同名文件,比源码指纹,说清错版本有多严重
        top = mod.split(".")[0]
        parts = p.parts
        inner = Path(*parts[parts.index(top):]) if top in parts else Path(p.name)
        mine = [c for c in (root / "src" / inner, *(d / inner for d in root.glob("packages/*/src")))
                if c.is_file()]
        same = "本检出里没有这个文件" if not mine else (
            "内容与本检出相同" if _sha(p) == _sha(mine[0]) else "内容与本检出不同")
        bad.append(f"{mod} 加载自 {p},不在本检出 {root} 里({same})")
    return bad


def check(python: str = sys.executable, env: Mapping[str, str] | None = None,
          root: Path = ROOT) -> list[str]:
    return verify(probe(python, env), root)


if __name__ == "__main__":
    probs = check()
    print("\n".join(probs) or f"ok:子进程加载的都是 {ROOT}")
    sys.exit(1 if probs else 0)
