"""D90 不可降级安全底线(隔离原型):部署器 + 启动检查 + 站点准入。正例 + 指令要求的负例。"""
from __future__ import annotations

import shutil

import pytest

from nexwar_contract import ed25519
from nexwar_contract.safety_floor import (
    Deployer,
    FloorStore,
    ReleaseManifest,
    boot_check,
    file_digest,
    site_admits,
)

NOW = 1_800_000_000.0


def _rel(tmp, seed, rid, seq, contract, ver, *, compat=None, not_after=NOW + 86400):
    src = tmp / f"src-{rid}"
    src.mkdir()
    comps = {}
    for name in ("agent", "localizer"):
        f = src / f"{name}.bin"
        f.write_text(f"{name} {ver}")
        comps[name] = {"version": ver, "file": f.name, "sha256": file_digest(f)}
    m = ReleaseManifest(rid, seq, contract, comps, compat or {}, not_after).signed(seed)
    return m, src


@pytest.fixture
def env(tmp_path):
    seed = ed25519.new_seed()
    dep = Deployer(tmp_path / "dep", ed25519.public_key(seed), FloorStore(tmp_path / "floor"),
                   now=lambda: NOW)
    return tmp_path, seed, dep


def _up(dep, m, src, ledger=None, **kw):
    assert dep.install(m, src, still=True, **kw) == ""
    v = boot_check(dep, site_ledger=dep.floor.read()["ledger"] if ledger is None else ledger)
    return v


def test_正例_装_确认_底线上升_站点准入(env):
    tmp, seed, dep = env
    m, src = _rel(tmp, seed, "r1", 1, 5, "1.0")
    v = _up(dep, m, src)
    assert v.autonomy and v.release == "r1" and v.safety_contract == 5
    assert dep.floor.read()["min_contract"] == 5
    assert site_admits({"boot_check": v.attestation()}, fleet_floor=5) == ""


def test_坏签名_改过的清单_别的密钥_都拒(env):
    tmp, seed, dep = env
    m, src = _rel(tmp, seed, "r1", 1, 5, "1.0")
    bad = ReleaseManifest(**{**m.body(), "safety_contract": 9, "sig": m.sig})
    assert "签名" in dep.install(bad, src, still=True)
    other = ReleaseManifest(**m.body()).signed(ed25519.new_seed())
    assert "签名" in dep.install(other, src, still=True)


def test_文件被换_过期清单_没停稳_都拒(env):
    tmp, seed, dep = env
    m, src = _rel(tmp, seed, "r1", 1, 5, "1.0")
    (src / "agent.bin").write_text("evil")
    assert "摘要" in dep.install(m, src, still=True)
    m2, src2 = _rel(tmp, seed, "r2", 1, 5, "1.0", not_after=NOW - 1)
    assert "过期" in dep.install(m2, src2, still=True)
    m3, src3 = _rel(tmp, seed, "r3", 1, 5, "1.0")
    assert "停稳" in dep.install(m3, src3, still=False)


def test_低版本_底线只升不降(env):
    tmp, seed, dep = env
    m, src = _rel(tmp, seed, "r2", 2, 6, "2.0")
    assert _up(dep, m, src).autonomy
    old, osrc = _rel(tmp, seed, "r1", 1, 5, "1.0")
    assert "底线" in dep.install(old, osrc, still=True)
    # 业务回到兼容版本可以:契约不低于底线、序号不倒退的新发布
    ok, okd = _rel(tmp, seed, "r3", 3, 6, "1.9")
    assert _up(dep, ok, okd).autonomy


def test_兼容矩阵_混合版本拒(env):
    tmp, seed, dep = env
    m, src = _rel(tmp, seed, "r1", 1, 5, "1.0",
                  compat={"agent": ["localizer@1.0", "site@3.1"]})
    assert "兼容" in dep.install(m, src, still=True, others={"site": "2.9"})
    assert dep.install(m, src, still=True, others={"site": "3.1"}) == ""


@pytest.mark.parametrize("at", ["copy", "switch"])
def test_断电_部分升级_启动检查收尾_不丢自主也不装半个(env, at):
    tmp, seed, dep = env
    m1, s1 = _rel(tmp, seed, "r1", 1, 5, "1.0")
    assert _up(dep, m1, s1).autonomy
    m2, s2 = _rel(tmp, seed, "r2", 2, 6, "2.0")
    assert dep.install(m2, s2, still=True, crash_after=at) == "crash"
    v = boot_check(dep, site_ledger=dep.floor.read()["ledger"])
    if at == "copy":                                     # 还没切:照旧跑 r1
        assert v.autonomy and v.release == "r1"
    else:                                                # 切了没确认:启动检查确认 r2
        assert v.autonomy and v.release == "r2"


def test_切过去的新槽坏了_回滚到上一个_上一个过底线才许自主(env):
    tmp, seed, dep = env
    m1, s1 = _rel(tmp, seed, "r1", 1, 5, "1.0")
    assert _up(dep, m1, s1).autonomy
    m2, s2 = _rel(tmp, seed, "r2", 2, 6, "2.0")
    assert dep.install(m2, s2, still=True, crash_after="switch") == "crash"
    (dep._slot(dep._state()["pending"]) / "agent.bin").write_text("坏了")
    v = boot_check(dep, site_ledger=dep.floor.read()["ledger"])
    assert v.rolled_back and v.release == "r1" and v.autonomy
    # 上一个槽也低于底线(别处已经把底线升到 6):回滚了也停用自主
    dep.floor.raise_floor(6, 2, "车队底线")
    v2 = boot_check(dep, site_ledger=dep.floor.read()["ledger"])
    assert not v2.autonomy and any("底线" in r for r in v2.reasons)


def test_旧备份覆盖底线文件_账本倒退_不许自主(env):
    tmp, seed, dep = env
    m1, s1 = _rel(tmp, seed, "r1", 1, 5, "1.0")
    assert _up(dep, m1, s1).autonomy
    backup = tmp / "floor-backup"
    shutil.copytree(dep.floor.root, backup)
    m2, s2 = _rel(tmp, seed, "r2", 2, 6, "2.0")
    v = _up(dep, m2, s2)
    site_ledger = v.ledger                                # 站点记下了
    shutil.rmtree(dep.floor.root)
    shutil.copytree(backup, dep.floor.root)               # 旧备份盖回去
    v2 = boot_check(dep, site_ledger=site_ledger)
    assert not v2.autonomy and any("倒退" in r for r in v2.reasons)
    assert not boot_check(dep, site_ledger=None).autonomy  # 连不上站点:不许


def test_锁存被旧备份清不掉_锁存在就不许自主(env):
    tmp, seed, dep = env
    m1, s1 = _rel(tmp, seed, "r1", 1, 5, "1.0")
    assert _up(dep, m1, s1).autonomy
    s = dep.floor.read()
    s["latches"].append("runaway@T1")
    s["ledger"] += 1
    dep.floor.write(s)
    v = boot_check(dep, site_ledger=s["ledger"])
    assert not v.autonomy and any("锁存" in r for r in v.reasons)


def test_绕过部署器直接换已装文件_启动检查发现(env):
    tmp, seed, dep = env
    m1, s1 = _rel(tmp, seed, "r1", 1, 5, "1.0")
    assert _up(dep, m1, s1).autonomy
    (dep._slot(dep._state()["current"]) / "localizer.bin").write_text("old localizer 0.9")
    v = boot_check(dep, site_ledger=dep.floor.read()["ledger"])
    assert not v.autonomy and any("绕过" in r for r in v.reasons)


@pytest.mark.parametrize("hello, why", [
    ({}, "旧软件"),                                                    # 旧软件不报启动检查
    ({"boot_check": {"boot_check": "nexwar.bootcheck/1", "autonomy": False,
                     "safety_contract": 6}}, "不许自主"),
    ({"boot_check": {"boot_check": "nexwar.bootcheck/1", "autonomy": True,
                     "safety_contract": 5}}, "低于车队底线"),               # 逐台升级:没升的隔离
])
def test_站点准入_旧软件_不许自主_没升级的都隔离(hello, why):
    assert why in site_admits(hello, fleet_floor=6)
