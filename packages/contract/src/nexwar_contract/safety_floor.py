"""D90(第 7A.1 阶段):**不可降级的安全底线** —— 独立部署器 + 启动检查。隔离原型,不改系统。

D80 的应用内账本挡不住根本不读它的旧软件。这里把「最低安全契约版本」挪到应用**外面**:

- :class:`ReleaseManifest`:一次发布 = 组件(agent / localizer / site …)各自的版本和文件摘要 +
  安全契约版本 + 兼容矩阵 + 有效期,用发布密钥 Ed25519 签(可信根 = 钉死的公钥)。
- :class:`Deployer`:签名 / 完整性 → 不低于底线 → 兼容矩阵 → 要求停稳 → 装到备用槽 → 写「待确认」→
  切换。断电留下的「待确认」由下一次启动检查收尾(确认或回滚)。底线只升不降。
- :func:`boot_check`:每次启动由独立边界跑(不是被检查的程序自己):已装文件摘要跟已确认清单一致、
  签名对、契约 ≥ 底线、兼容、账本计数没倒退(跟站点记的计数比)、锁存还在 → 才许自主;
  否则 ``autonomy=False`` 带原因。业务 / 算法可以回到**兼容**版本;没有安全兼容的回滚就停用自主。
- :func:`site_admits`:站点只给带有效启动检查结果、契约 ≥ 车队底线的机器人派任务;旧软件不报这个
  字段 → 隔离(逐台升级时没升级的也一样)。

**这是软件原型**:不声称抵御 root、也挡不住有人直接运行旧二进制且不连站点。真正的防线要
厂家 Secure Boot / 硬件单调计数 / 可信存储 —— 可行性待审(BLOCKED),GPL 安装信息义务待审。
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from nexwar_contract import ed25519

SCHEMA = "nexwar.release/1"


def _canon(d: Any) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def file_digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@dataclass(frozen=True)
class ReleaseManifest:
    release_id: str
    seq: int                                    # 发布序号(单调)
    safety_contract: int                        # 安全契约版本
    components: dict[str, dict[str, str]]       # 名字 → {"version", "file", "sha256"}
    compat: dict[str, list[str]]                # 名字 → 允许搭配的其他组件版本("name@ver")
    not_after: float                            # 清单有效期(墙钟秒;过期不许**新装**)
    sig: str = ""
    schema: str = SCHEMA

    def body(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("sig")
        return d

    def signed(self, seed: bytes) -> ReleaseManifest:
        return ReleaseManifest(**{**self.body(), "sig": base64.b64encode(
            ed25519.sign(seed, _canon(self.body()))).decode()})

    def verify(self, pub: bytes) -> bool:
        try:
            return ed25519.verify(pub, _canon(self.body()), base64.b64decode(self.sig))
        except (ValueError, TypeError):
            return False

    @staticmethod
    def load(p: Path) -> ReleaseManifest:
        return ReleaseManifest(**json.loads(p.read_text()))

    def dump(self, p: Path) -> None:
        p.write_text(json.dumps({**self.body(), "sig": self.sig}, ensure_ascii=False, indent=1))


def compat_why(m: ReleaseManifest, others: dict[str, str] | None = None) -> str:
    """组件之间(以及跟外部组件,如站点)两两要在兼容矩阵里。空串 = 兼容。"""
    have = {k: v["version"] for k, v in m.components.items()} | (others or {})
    for name, allow in m.compat.items():
        for o, ver in have.items():
            if o == name:
                continue
            if any(a.split("@")[0] == o for a in allow) and f"{o}@{ver}" not in allow:
                return f"{name} 不兼容 {o}@{ver}"
    return ""


@dataclass
class FloorStore:
    """底线状态:独立于应用数据的目录(原型用普通文件;真要防回滚需要可信存储 —— BLOCKED)。"""
    root: Path

    def _p(self) -> Path:
        return self.root / "floor.json"

    def read(self) -> dict[str, Any]:
        if not self._p().exists():
            return {"min_contract": 0, "min_seq": 0, "ledger": 0, "latches": [], "audit": []}
        return json.loads(self._p().read_text())

    def write(self, s: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self._p().with_suffix(".tmp")
        tmp.write_text(json.dumps(s, ensure_ascii=False))
        tmp.replace(self._p())                  # 原子换名:断电不留半个文件

    def raise_floor(self, contract: int, seq: int, why: str) -> None:
        s = self.read()
        s["min_contract"] = max(s["min_contract"], contract)    # 只升不降
        s["min_seq"] = max(s["min_seq"], seq)
        s["ledger"] += 1
        s["audit"].append({"kind": "floor", "contract": s["min_contract"], "seq": s["min_seq"],
                           "why": why})
        self.write(s)


@dataclass
class Deployer:
    """独立部署器:槽 A / B;``current`` 指向已确认的槽,``pending`` = 切过去还没确认。"""
    root: Path
    trust_pub: bytes
    floor: FloorStore
    now: Any
    audit: list[dict[str, Any]] = field(default_factory=list)

    def _slot(self, name: str) -> Path:
        return self.root / "slots" / name

    def _state(self) -> dict[str, Any]:
        p = self.root / "state.json"
        return json.loads(p.read_text()) if p.exists() else {"current": None, "pending": None}

    def _set_state(self, s: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / "state.tmp"
        tmp.write_text(json.dumps(s))
        tmp.replace(self.root / "state.json")

    def _no(self, why: str) -> str:
        self.audit.append({"kind": "refused", "why": why})
        return why

    def install(self, m: ReleaseManifest, src: Path, *, still: bool,
                others: dict[str, str] | None = None, crash_after: str | None = None) -> str:
        """装一个发布。空串 = 已切换、待启动检查确认;否则拒的原因(什么都没改)。
        ``crash_after``:测试用,模拟在某一步之后断电。"""
        if not m.verify(self.trust_pub):
            return self._no("签名不对(不是可信根签的,或者清单被改过)")
        if self.now() > m.not_after:
            return self._no("清单过期:不许新装")
        f = self.floor.read()
        if m.safety_contract < f["min_contract"] or m.seq < f["min_seq"]:
            return self._no(f"低于安全底线(契约 {m.safety_contract} < {f['min_contract']} "
                            f"或序号 {m.seq} < {f['min_seq']})")
        for name, c in m.components.items():
            p = src / c["file"]
            if not p.exists() or file_digest(p) != c["sha256"]:
                return self._no(f"{name} 文件摘要不对 / 缺文件")
        why = compat_why(m, others)
        if why:
            return self._no(f"兼容矩阵不过:{why}")
        if not still:
            return self._no("没有停稳证据:不升级")
        st = self._state()
        tgt = "B" if st["current"] == "A" else "A"
        d = self._slot(tgt)
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        for c in m.components.values():
            shutil.copy2(src / c["file"], d / c["file"])
        if crash_after == "copy":
            return "crash"
        m.dump(d / "manifest.json")
        self._set_state({"current": st["current"], "pending": tgt})
        if crash_after == "switch":
            return "crash"
        self.audit.append({"kind": "switched", "slot": tgt, "release": m.release_id})
        return ""


@dataclass(frozen=True)
class BootVerdict:
    autonomy: bool
    slot: str | None
    release: str | None
    safety_contract: int
    reasons: tuple[str, ...]
    rolled_back: bool = False
    ledger: int = 0

    def attestation(self) -> dict[str, Any]:
        """报给站点的字段(Hello 里带)。原型没签名:机器人上的私钥挡不住 root(BLOCKED)。"""
        return {"boot_check": "nexwar.bootcheck/1", "autonomy": self.autonomy,
                "safety_contract": self.safety_contract, "release": self.release,
                "ledger": self.ledger}


def _slot_ok(dep: Deployer, slot: str | None, others: dict[str, str] | None) -> tuple[list[str],
                                                                                    Any]:
    if slot is None:
        return ["没有已确认的安装"], None
    d = dep._slot(slot)
    try:
        m = ReleaseManifest.load(d / "manifest.json")
    except (OSError, ValueError, TypeError):
        return [f"槽 {slot} 清单读不了"], None
    why = []
    if not m.verify(dep.trust_pub):
        why.append("已装清单签名不对")
    for name, c in m.components.items():
        p = d / c["file"]
        if not p.exists() or file_digest(p) != c["sha256"]:
            why.append(f"{name} 已装文件跟清单不一致(被绕过部署器改过)")
    f = dep.floor.read()
    if m.safety_contract < f["min_contract"]:
        why.append(f"安全契约 {m.safety_contract} 低于底线 {f['min_contract']}")
    c = compat_why(m, others)
    if c:
        why.append(f"兼容矩阵不过:{c}")
    return why, m


def boot_check(dep: Deployer, *, site_ledger: int | None,
               others: dict[str, str] | None = None) -> BootVerdict:
    """独立启动检查。``site_ledger``:站点记得的这台机器人的底线账本计数(连不上站点给 None →
    不许自主:没法排除旧备份)。"""
    st = dep._state()
    notes: list[str] = []
    rolled = False
    if st.get("pending"):
        why, m = _slot_ok(dep, st["pending"], others)
        if not why:
            dep.floor.raise_floor(m.safety_contract, m.seq, f"确认 {m.release_id}")
            st = {"current": st["pending"], "pending": None}
            dep.audit.append({"kind": "committed", "slot": st["current"]})
        else:
            dep.audit.append({"kind": "rollback", "slot": st["pending"], "why": why})
            st = {"current": st["current"], "pending": None}
            rolled = True
            notes.append("新装的没通过,回到上一个槽:" + ";".join(why))
        dep._set_state(st)
    block, m = _slot_ok(dep, st["current"], others)      # 回滚目标也要过底线,不然停用自主
    f = dep.floor.read()
    if site_ledger is None:
        block.append("连不上站点:没法排除旧备份覆盖,不许自主")
    elif f["ledger"] < site_ledger:
        block.append(f"底线账本倒退({f['ledger']} < 站点记的 {site_ledger}):像是旧备份覆盖")
    if f["latches"]:
        block.append(f"故障锁存还在:{f['latches']}")
    return BootVerdict(not block, st["current"], m.release_id if m else None,
                       m.safety_contract if m else 0, tuple(block + notes), rolled, f["ledger"])


def site_admits(hello: dict[str, Any], fleet_floor: int) -> str:
    """站点派任务前:空串 = 可以派;否则隔离原因。旧软件不报启动检查 → 隔离。"""
    a = hello.get("boot_check") if isinstance(hello, dict) else None
    if not isinstance(a, dict) or a.get("boot_check") != "nexwar.bootcheck/1":
        return "没有启动检查结果(旧软件或绕过了部署器):隔离,不派任务"
    if not a.get("autonomy"):
        return "启动检查不许自主"
    sc = a.get("safety_contract")
    if not isinstance(sc, int) or sc < fleet_floor:
        return f"安全契约 {sc} 低于车队底线 {fleet_floor}:隔离"
    return ""
