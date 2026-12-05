"""T-ISO-1(用户 12-05):测试换掉的只是测试里的默认盘读数,生产代码的默认值仍读真盘。"""
from __future__ import annotations

import ast
import inspect
import shutil

from nexwar_agent import outbox, recording


def _default_src(cls: type) -> str:
    """源码里 ``disk_usage`` 参数的默认值表达式(夹具改的是运行时默认值,源码不受影响)。"""
    fn = ast.parse(inspect.getsource(cls).lstrip()).body[0]
    init = next(n for n in fn.body if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    a = init.args
    for arg, d in zip(a.kwonlyargs, a.kw_defaults, strict=True):
        if arg.arg == "disk_usage":
            return ast.unparse(d)
    raise AssertionError("没有 disk_usage 参数")


def test_T_ISO_1_生产默认仍读真盘():
    assert _default_src(outbox.Outbox) == "shutil.disk_usage"
    assert _default_src(recording.Recorder) == "shutil.disk_usage"
    assert outbox.shutil is shutil and recording.shutil is shutil


def test_T_ISO_1_测试里默认是一半已用_盘满的判据另有用例():
    assert outbox.Outbox.__init__.__kwdefaults__["disk_usage"]("/")[1] * 2 == 10**12
