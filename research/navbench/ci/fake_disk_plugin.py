"""Research-only pytest plugin (NOT in the repo's test tree): replace shutil.disk_usage with a fixed
answer so the storage preflight sees a controlled disk instead of the host disk.

NAVBENCH_FAKE_DISK_USED = used ratio (e.g. 0.5 or 0.95); total fixed at 256 GiB.
Loaded with ``-p fake_disk_plugin`` and PYTHONPATH pointing here. Patches the shutil module attribute,
so every caller that does ``shutil.disk_usage(...)`` at call time sees it (callers that captured the
function as a default argument at import time do not -- those are the injectable ones already).
"""
import collections
import os
import shutil

import pytest

_Usage = collections.namedtuple("usage", "total used free")
_REAL = shutil.disk_usage


def _fake(path):
    ratio = float(os.environ.get("NAVBENCH_FAKE_DISK_USED", "0.5"))
    total = 256 * 2**30
    used = int(total * ratio)
    return _Usage(total, used, total - used)


@pytest.fixture(autouse=True)
def _navbench_fake_disk(monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", _fake)
    yield


def pytest_report_header(config):
    return f"navbench fake disk: used={os.environ.get('NAVBENCH_FAKE_DISK_USED', '0.5')} (shutil.disk_usage patched)"
