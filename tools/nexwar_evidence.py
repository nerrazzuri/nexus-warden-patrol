#!/usr/bin/env python3
"""现场证据包(nav-foundation P0-B,规范 §7):一条命令把一次 POC / 现场日的证据收成一个可移植的包,
让没去过现场的工程师拿到就能调查。

只用标准库,笔记本上直接 ``python3 tools/nexwar_evidence.py collect …`` 跑(不用装我们的包)。

收什么(包的目录):

- ``logs/<机器人|site|laptop>/``:各服务这段时间的 journal、内核日志;站点的诊断包(站点 API 打的,
  里面有站点日志、机器人传上来的日志、轨迹、各种记录)放 ``logs/site/support-bundle.tar.gz``;
- ``config/<…>/``:运行参数、阈值、标定(``/etc/nexwar`` 里的非机密文件、定位器的 Super-LIO 参数文件);
- ``versions/<…>/``:装的版本(``/opt/nexwar/current`` 指向哪、ROS 包)、服务状态、开机记录;
- ``network/<…>/``:网卡、路由、Wi-Fi、Tailscale、NetworkManager / wpa / tailscaled 日志;
- ``maps/<机器人>/``:机器人上的地图(默认只拿小文件:json、yaml、pgm、pbm;``--maps full`` 带点云);
- ``raw_bags/``:录包清单(``--bags copy`` 才真拷,很大);
- ``ground_truth/``:放人工测的参考点、已知位姿、现场视频(工具建空目录和说明,人往里放);
- ``events.json``:故障时间、现象、操作员动作(``--events`` 给了就拷进来,没给建模板);
- ``manifest.json``:每个文件的大小与 SHA-256、各设备的时钟偏差、时间段、**缺了什么、为什么缺**、
  打码了哪些。

三条硬要求(用户 12-03):

1. **时间能对齐**:量每台设备跟笔记本的钟差(取往返最短的那次),写进 manifest;按机器人自己的钟去取
   它的日志。
2. **缺了就说缺了**:每一项取不到都记进 ``missing``,有缺项时 ``complete`` 为假、
   命令退出码 2。
3. **不碍事、不带机密**:机器人上用 ``nice``/``ionice`` 跑、只读;``/etc/nexwar/tls``、``*.key``、令牌
   文件不拿;键名像密码 / PIN / 密钥 / 令牌的值、日志里的 ``Bearer``/``token=``/``password=``
   在**机器人上**就打码(机密不离开机器人);站点密码只在内存里用来换令牌。
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

TOOL_VERSION = "1"
#: 时间段前后各多拿这么久(秒):现场记的时刻常差几分钟。
PAD_S = 600

#: 各角色要拿 journal 的服务(机器人的跟 ``robot-agent/ops.py`` 的 ``OUR_UNITS`` 一致,测试核)。
ROBOT_UNITS = ("nexwar_agent", "nexwar_localizer", "nexwar_obstacles", "nexwar_persons",
               "nexwar_lidar_merge", "nexwar_nav2", "nexwar_sidecar", "nexwar_zenohd",
               "nexwar_bind")
SITE_UNITS = ("nexwar_site", "nexwar_mosquitto")
#: 每个角色都拿的系统服务(对时、远程、网络)。
SYSTEM_UNITS = ("ssh", "chrony", "systemd-timesyncd", "wg-quick@nexwar", "tailscaled",
                "NetworkManager", "wpa_supplicant")

#: 在被采集的那台机器上跑的脚本(机器人经 ssh,本机直接跑),见脚本开头的说明。
COLLECT_SH = (Path(__file__).resolve().parent / "nexwar_evidence_collect.sh").read_text()

#: DEV-42 SF7:打完码以后还像凭据的格式(桌面这头最后一道;值不管是不是已知)。
#: 命中一条整包就「不可外发」。
#: 已经打成 *** 的不算。
RESIDUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("url_userinfo", re.compile(
        r"[A-Za-z][A-Za-z0-9+.-]*://(?!\*\*\*:\*\*\*@)[^/@\s\"'\\:]+:[^/@\s\"'\\]+@")),
    ("url_userinfo_escaped", re.compile(
        r":\\/\\/(?!\*\*\*:\*\*\*@)[^/@\s\"'\\:]+:[^/@\s\"'\\]+@")),
    ("url_userinfo_pct", re.compile(
        r"%3A%2F%2F(?!\*\*\*%3A)[^%\s\"'&/]+%3A[^\s\"'&/]+?%40", re.I)),
    ("basic_auth", re.compile(r"\bbasic\s+(?!\*\*\*)[A-Za-z0-9+/]{8,}={0,2}", re.I)),
    ("kv_secret", re.compile(
        r"\b(?:password|passwd|pwd|secret|psk)\b\"?\s*[:=]\s*\"?(?!\*\*\*)[^\s\"&,;]{4,}", re.I)),
)
#: 不扫的(二进制、点云、录包)
RESIDUE_SKIP_SUFFIX = (".pcd", ".mcap", ".db3", ".bin", ".png", ".jpg", ".gz", ".pgm", ".pbm",
                       ".mm", ".npz", ".npy", ".bt")


def residue_scan(root: Path) -> list[dict[str, Any]]:
    """打完码的包里还剩像凭据的东西:回 ``[{path, line, kind}]``(不带值)。"""
    hits: list[dict[str, Any]] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name == "manifest.json" or p.suffix.lower() in RESIDUE_SKIP_SUFFIX:
            continue
        if p.parent.name == "redaction":
            continue
        data = p.read_bytes()
        if b"\0" in data[:4096]:
            continue
        rel = str(p.relative_to(root))
        for i, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            for kind, rx in RESIDUE_PATTERNS:
                if rx.search(line):
                    hits.append({"path": rel, "line": i, "kind": kind})
    return hits


def residue_from_machines(root: Path) -> list[dict[str, Any]]:
    """各机器自己核的「已知机密值还在」(``redaction/<角色>.residue.tsv``)。"""
    hits: list[dict[str, Any]] = []
    d = root / "redaction"
    for f in sorted(d.glob("*.residue.tsv")) if d.is_dir() else []:
        for ln in f.read_text(errors="replace").splitlines():
            parts = ln.split("\t")
            if len(parts) == 3 and parts[1].isdigit():
                hits.append({"path": parts[0], "line": int(parts[1]), "kind": parts[2]})
    return hits


#: 绝不进包的(打码之外再挡一道):解出来的路径里有这些就扔掉并记进 manifest。
FORBIDDEN_PARTS = ("tls/", ".key", "sidecar.token", "persons.key", "/bind/", "id_rsa", "id_ed25519",
                   "key.properties", "factory.key", "release.key")


class Collect:
    """一次采集:往 ``out`` 里放东西,记缺项、打码、时钟。"""

    def __init__(self, out: Path, since: float, until: float) -> None:
        self.out = out
        self.since, self.until = since, until
        self.missing: list[dict[str, str]] = []
        self.clocks: dict[str, Any] = {}
        self.dropped: list[str] = []
        self.notes: list[str] = []

    def miss(self, item: str, why: str) -> None:
        self.missing.append({"item": item, "why": why[:300]})

    # ------------------------------------------------------------ 机器(机器人、站点主机、本机)

    def clock_offset(self, runner: Sequence[str], role: str, samples: int = 3) -> float | None:
        """那台机器的钟 − 本机的钟(秒):取往返最短的那次,中点对齐。"""
        best: tuple[float, float] | None = None
        for _ in range(samples):
            t0 = time.time()
            try:
                r = subprocess.run([*runner, "date +%s.%N"], capture_output=True, text=True,
                                   timeout=20)
            except (OSError, subprocess.TimeoutExpired) as exc:
                self.miss(f"clock/{role}", f"量不了钟差:{exc}")
                return None
            t1 = time.time()
            try:
                remote = float(r.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                self.miss(f"clock/{role}", f"量不了钟差:{(r.stderr or r.stdout).strip()[:200]}")
                return None
            rtt = t1 - t0
            off = remote - (t0 + t1) / 2
            if best is None or rtt < best[1]:
                best = (off, rtt)
        assert best is not None
        self.clocks[role] = {"offset_s": round(best[0], 4), "rtt_s": round(best[1], 4),
                             "note": f"{role} 的钟 − 笔记本的钟"}
        return best[0]

    def machine(self, role: str, runner: Sequence[str], units: Sequence[str], *,
                want_pcd: bool) -> bool:
        """在那台机器上跑 :data:`COLLECT_SH`,解进包里。``runner`` 是能执行一条 shell 命令的前缀
        (``ssh … host`` 或本机的 ``bash -c``)。"""
        off = self.clock_offset(runner, role)
        if off is None:
            self.miss(role, "连不上,这台机器的东西一样都没拿到")
            return False
        since, until = int(self.since + off), int(self.until + off) + 1
        cmd = (f"nice -n 19 bash -s -- {shlex.quote(role)} {since} {until} "
               f"{1 if want_pcd else 0} {shlex.quote(' '.join(units))}")
        try:
            r = subprocess.run([*runner, cmd], input=COLLECT_SH.encode(), capture_output=True,
                               timeout=1800)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.miss(role, f"采集脚本没跑完:{exc}")
            return False
        if r.returncode != 0 or not r.stdout:
            err = r.stderr.decode(errors="replace")[:300]
            self.miss(role, f"采集脚本退出 {r.returncode}:{err}")
            return False
        self.untar(r.stdout, role)
        tsv = self.out / "missing.tsv"
        if tsv.is_file():
            for line in tsv.read_text(errors="replace").splitlines():
                item, _, why = line.partition("\t")
                if item:
                    self.miss(item, why)
            tsv.unlink()
        return True

    def untar(self, blob: bytes, role: str) -> None:
        """安全地解:不许绝对路径、``..``、链接、设备;机密路径扔掉。"""
        root = self.out.resolve()
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            for m in tf.getmembers():
                name = m.name.lstrip("./") if m.name.startswith("./") else m.name
                if not name or name == ".":
                    continue
                if name.startswith("/") or ".." in Path(name).parts:
                    self.dropped.append(f"{role}:{name}(路径不安全)")
                    continue
                if any(p in "/" + name for p in FORBIDDEN_PARTS):
                    self.dropped.append(f"{role}:{name}(机密文件)")
                    continue
                dest = (root / name).resolve()
                if root not in dest.parents and dest != root:
                    self.dropped.append(f"{role}:{name}(路径不安全)")
                    continue
                if m.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                elif m.isfile():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(m)
                    assert src is not None
                    if name == "missing.tsv" and dest.exists():
                        with dest.open("ab") as fh:
                            fh.write(src.read())
                    else:
                        with dest.open("wb") as fh:
                            shutil.copyfileobj(src, fh)
                else:
                    self.dropped.append(f"{role}:{name}(不是普通文件)")

    # ------------------------------------------------------------ 站点诊断包

    def site_bundle(self, url: str, *, token: str, robot: str | None, ctx: ssl.SSLContext) -> None:
        q = {"from": str(int(self.since * 1000)), "to": str(int(self.until * 1000))}
        if robot:
            q["robot"] = robot
        req = urllib.request.Request(f"{url.rstrip('/')}/api/support-bundle?"
                                     f"{urllib.parse.urlencode(q)}",
                                     headers={"Authorization": f"Bearer {token}"})
        dest = self.out / "logs" / "site" / "support-bundle.tar.gz"
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=300) as r:
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("wb") as fh:
                    shutil.copyfileobj(r, fh)
        except Exception as exc:  # noqa: BLE001 —— 取不到就记缺,别的照收
            self.miss("logs/site/support-bundle.tar.gz", f"站点诊断包取不到:{exc}")

    # ------------------------------------------------------------ 录包

    def copy_bags(self, ssh: Sequence[str], target: str, role: str, bwlimit_kbps: int) -> None:
        """按清单拷这段时间里动过的录包(rsync,能续传、限速)。"""
        tsv = self.out / "raw_bags" / role / "bags.tsv"
        if not tsv.is_file():
            self.miss(f"raw_bags/{role}", "没有录包清单,拷不了")
            return
        rsh = " ".join(shlex.quote(a) for a in [*ssh, "-o", "BatchMode=yes"])
        for line in tsv.read_text().splitlines():
            path, _size, mtime = (line.split("\t") + ["", "", "0"])[:3]
            if not path or float(mtime or 0) < self.since - 86400:
                continue                                  # 前一天以前的不拷
            dest = self.out / "raw_bags" / role / Path(path).name
            r = subprocess.run(["rsync", "-a", "--partial", f"--bwlimit={bwlimit_kbps}", "-e", rsh,
                                f"{target}:{path}/", f"{dest}/"], capture_output=True, text=True)
            if r.returncode != 0:
                self.miss(f"raw_bags/{role}/{Path(path).name}", f"rsync 退出 {r.returncode}:"
                          f"{r.stderr[:200]}")

    # ------------------------------------------------------------ 收尾

    def skeleton(self, events: Path | None) -> None:
        gt = self.out / "ground_truth"
        gt.mkdir(parents=True, exist_ok=True)
        readme = gt / "README.md"
        if not readme.exists():
            readme.write_text(
                "# 真值\n\n放这里：人工测量的参考点（地图坐标或经纬度）、"
                "已知位姿（机器人停在哪、朝哪）、现场视频与照片。"
                "每个文件在 events.json 里写清是什么时刻、什么地方。\n")
        ev = self.out / "events.json"
        if events is not None:
            try:
                json.loads(events.read_text())
                shutil.copyfile(events, ev)
            except (OSError, ValueError) as exc:
                self.miss("events.json", f"给的事件文件读不了或不是 JSON:{exc}")
        if not ev.exists():
            ev.write_text(json.dumps({
                "_说明": "现场的人填：每件事一条。时间用笔记本的钟（ISO 格式）。",
                "events": [{"at": "", "where": "", "robot": "", "what": "", "operator_action": "",
                            "result": ""}],
            }, ensure_ascii=False, indent=2) + "\n")
            self.miss("events.json", "没给事件记录:建了模板,要人填")

    def manifest(self, args: dict[str, Any]) -> dict[str, Any]:
        residue = residue_from_machines(self.out) + residue_scan(self.out)
        files = []
        for p in sorted(self.out.rglob("*")):
            if not p.is_file() or p.name == "manifest.json":
                continue
            h = hashlib.sha256()
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            files.append({"path": str(p.relative_to(self.out)), "bytes": p.stat().st_size,
                          "sha256": h.hexdigest()})
        m = {
            "tool": "nexwar_evidence", "tool_version": TOOL_VERSION,
            "collected_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "window": {"since": _iso(self.since), "until": _iso(self.until),
                       "clock": "笔记本的钟;各机器按 clocks 里的偏差换算后取"},
            "clocks": self.clocks,
            "args": args,
            "complete": not self.missing,
            # DEV-42 SF7:没法可靠打码的包不外发 —— 有一条残留就 False(只列文件、行号、类型,不列值)
            "shareable": not residue,
            "redaction_residue": residue,
            "missing": self.missing,
            "dropped_for_safety": self.dropped,
            "redaction": "机器上打码:键名含 PIN/PASS/KEY/TOKEN/SECRET/PSK 的值、"
                         "Bearer/token=/password=/psk= 后面的值、日志里长十六进制串只留前 8 位;"
                         "tls/、*.key、令牌文件不拿",
            "notes": self.notes,
            "files": files,
        }
        (self.out / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n")
        return m


def _iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")


def parse_time(s: str) -> float:
    """``2026-12-03 08:30``(笔记本本地时间)、带时区的 ISO,或 Unix 秒 / 毫秒。"""
    s = s.strip()
    if s.isdigit():
        v = float(s)
        return v / 1000 if v > 1e11 else v
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.astimezone()
    return d.timestamp()


def ssh_runner(target: str, ssh_cmd: str, port: int | None) -> list[str]:
    base = shlex.split(ssh_cmd)
    opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"] if Path(base[0]).name == "ssh" else []
    if port:
        opts += ["-p", str(port)]
    return [*base, *opts, target]


def site_token(url: str, user: str | None, token_file: Path | None,
               ctx: ssl.SSLContext) -> str | None:
    if token_file is not None:
        return token_file.read_text().strip()
    if not user:
        return None
    pw = getpass.getpass(f"站点 {user} 的密码(只用来换令牌,不落盘):")
    body = json.dumps({"name": user, "password": pw}).encode()
    req = urllib.request.Request(f"{url.rstrip('/')}/api/login", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
        return str(json.loads(r.read())["token"])


def tls_context(url: str, ca: Path | None, insecure_local: bool) -> ssl.SSLContext:
    if ca is not None:
        ctx = ssl.create_default_context(cafile=str(ca))
        ctx.check_hostname = False                      # 站点证书按 IP / 本地名签,只认这张 CA
        return ctx
    host = urllib.parse.urlparse(url).hostname or ""
    if insecure_local:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise SystemExit("--site-insecure-local 只许连本机(127.0.0.1 / localhost)")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


def collect(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="nexwar_evidence collect", description=__doc__.split("\n")[0])
    p.add_argument("--since", required=True,
                   help="开始(笔记本本地时间 '2026-12-03 08:00',或 Unix 秒/毫秒)")
    p.add_argument("--until", required=True, help="结束")
    p.add_argument("--pad", type=int, default=PAD_S, help="前后各多拿几秒(默认 600)")
    p.add_argument("--out", type=Path, required=True, help="证据包目录(不存在就建;已有东西不覆盖)")
    p.add_argument("--robot-ssh", action="append", default=[],
                   help="机器人:编号=user@host(可给多台),例 C40221=robot@100.64.1.2")
    p.add_argument("--site-ssh", help="站点主机不在本机时:user@host(在本机就不给,按本机采)")
    p.add_argument("--no-local", action="store_true", help="不采本机(笔记本)")
    p.add_argument("--site-url", help="站点地址,例 https://127.0.0.1:8443(给了才取站点诊断包)")
    p.add_argument("--site-user", help="站点管理员账号(密码交互输入)")
    p.add_argument("--site-token-file", type=Path, help="或者给令牌文件")
    p.add_argument("--site-ca", type=Path, help="站点 CA 证书(推荐)")
    p.add_argument("--site-insecure-local", action="store_true", help="连本机站点时不验证书")
    p.add_argument("--maps", choices=("meta", "full"), default="meta", help="full = 带点云")
    p.add_argument("--bags", choices=("list", "copy"), default="list", help="copy = 真拷录包(很大)")
    p.add_argument("--bwlimit", type=int, default=20000, help="拷录包限速 KB/s(默认 20000)")
    p.add_argument("--events", type=Path, help="现场事件记录 JSON")
    p.add_argument("--ssh-cmd", default="ssh", help=argparse.SUPPRESS)       # 测试替身
    p.add_argument("--local-cmd", default="bash -c", help=argparse.SUPPRESS)  # 测试替身
    a = p.parse_args(argv)

    since, until = parse_time(a.since) - a.pad, parse_time(a.until) + a.pad
    if until <= since:
        raise SystemExit("--until 要晚于 --since")
    out: Path = a.out
    out.mkdir(parents=True, exist_ok=True)
    if (out / "manifest.json").exists():
        raise SystemExit(f"{out} 里已经有一个证据包了:换个目录(证据不覆盖)")
    c = Collect(out, since, until)
    want_pcd = a.maps == "full"

    robots: list[tuple[str, str]] = []
    for spec in a.robot_ssh:
        rid, sep, target = spec.partition("=")
        if not sep or not rid or not target:
            raise SystemExit(f"--robot-ssh 要写成 编号=user@host:{spec}")
        robots.append((rid, target))
    for rid, target in robots:
        c.machine(f"robot-{rid}", ssh_runner(target, a.ssh_cmd, None),
                  ROBOT_UNITS + SYSTEM_UNITS, want_pcd=want_pcd)
        if a.bags == "copy":
            c.copy_bags(shlex.split(a.ssh_cmd), target, f"robot-{rid}", a.bwlimit)
    if a.site_ssh:
        c.machine("site", ssh_runner(a.site_ssh, a.ssh_cmd, None), SITE_UNITS + SYSTEM_UNITS,
                  want_pcd=False)
    if not a.no_local:
        units = SYSTEM_UNITS if a.site_ssh else SITE_UNITS + SYSTEM_UNITS
        c.machine("laptop", shlex.split(a.local_cmd), units, want_pcd=False)
    if not robots:
        c.notes.append("没给 --robot-ssh:机器人上的东西没采(只有站点诊断包里机器人传上来的日志)")
    if a.site_url:
        ctx = tls_context(a.site_url, a.site_ca, a.site_insecure_local)
        try:
            tok = site_token(a.site_url, a.site_user, a.site_token_file, ctx)
        except Exception as exc:  # noqa: BLE001
            tok = None
            c.miss("logs/site/support-bundle.tar.gz", f"站点登录失败:{exc}")
        if tok:
            c.site_bundle(a.site_url, token=tok, robot=robots[0][0] if len(robots) == 1 else None,
                          ctx=ctx)
        elif not any(m["item"] == "logs/site/support-bundle.tar.gz" for m in c.missing):
            c.miss("logs/site/support-bundle.tar.gz", "没给 --site-user / --site-token-file")
    else:
        c.miss("logs/site/support-bundle.tar.gz", "没给 --site-url:站点诊断包没取")
    c.skeleton(a.events)
    args = {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(a).items()
            if k not in ("site_token_file", "ssh_cmd", "local_cmd")}
    m = c.manifest(args)
    print(f"证据包:{out}({len(m['files'])} 个文件)")
    for role, ck in c.clocks.items():
        print(f"  钟差 {role}:{ck['offset_s']:+.3f} s(往返 {ck['rtt_s']:.3f} s)")
    if m["dropped_for_safety"]:
        print(f"  为安全扔掉 {len(m['dropped_for_safety'])} 个文件(见 manifest)")
    if not m["shareable"]:
        print(f"不可外发:打完码还有 {len(m['redaction_residue'])} 处像机密(manifest.json 的 "
              "redaction_residue 里有文件和行号)。只在本机看,不要发给外部。")
        for x in m["redaction_residue"][:20]:
            print(f"  - {x['path']}:{x['line']}({x['kind']})")
        return 3
    if m["complete"]:
        print("齐了。")
        return 0
    print(f"不齐:缺 {len(m['missing'])} 项(manifest.json 的 missing 里有原因):")
    for x in m["missing"][:40]:
        print(f"  - {x['item']}:{x['why']}")
    return 2


def verify(argv: Sequence[str] | None = None) -> int:
    """按 manifest 核一遍:文件在不在、大小和 SHA-256 对不对。"""
    p = argparse.ArgumentParser(prog="nexwar_evidence verify")
    p.add_argument("dir", type=Path)
    a = p.parse_args(argv)
    m = json.loads((a.dir / "manifest.json").read_text())
    bad = []
    for f in m["files"]:
        q = a.dir / f["path"]
        if not q.is_file():
            bad.append(f"少了 {f['path']}")
            continue
        h = hashlib.sha256(q.read_bytes()).hexdigest()
        if h != f["sha256"] or q.stat().st_size != f["bytes"]:
            bad.append(f"变了 {f['path']}")
    for x in bad:
        print(x)
    print("核对通过" if not bad else f"{len(bad)} 处不对")
    if not m.get("complete"):
        print(f"(采的时候就不齐:缺 {len(m.get('missing', []))} 项)")
    return 0 if not bad else 1


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("collect", "verify"):
        print("用法:nexwar_evidence.py collect … | verify <目录>", file=sys.stderr)
        return 64
    return collect(argv[1:]) if argv[0] == "collect" else verify(argv[1:])


if __name__ == "__main__":
    os.umask(0o077)                                     # 证据包只给自己看
    sys.exit(main())
