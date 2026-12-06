"""真 Mosquitto 的测试夹具(W00c1)。找 broker 的顺序:环境变量 ``NEXWAR_MOSQUITTO`` → PATH 里的
``mosquitto`` → ``/usr/sbin/mosquitto``;都没有就跳过真 broker 测试。起在临时目录与空闲端口上,
站点 CA、A/B 两台狗的证书包、站点服务证书都现签。"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

import nexwar_site.modes as _modes
from nexwar_site.broker_conf import BrokerPaths, render_acl, render_conf
from nexwar_site.ca import RobotBundle, SiteCA

SITE = "estate-1"
NOW = 1_800_000_000_000


def find_mosquitto() -> str | None:
    env = os.environ.get("NEXWAR_MOSQUITTO")
    if env:
        return env if Path(env).is_file() else None
    return shutil.which("mosquitto") or (
        "/usr/sbin/mosquitto" if Path("/usr/sbin/mosquitto").is_file() else None)


def no_mosquitto(why: str) -> None:
    """找不到 broker 时:平时跳过;``NEXWAR_REQUIRE_MOSQUITTO=1``(CI 集成层、发行闸)判失败 ——
    SF8(开发阶段 4):装了 mosquitto 的那一层不许因为没找到它就静悄悄地全跳过。"""
    if os.environ.get("NEXWAR_REQUIRE_MOSQUITTO") == "1":
        pytest.fail(f"NEXWAR_REQUIRE_MOSQUITTO=1 但找不到 mosquitto:{why}", pytrace=False)
    pytest.skip(why)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Broker:
    exe: str
    root: Path
    port: int
    ca: SiteCA
    server_crt: Path
    server_key: Path
    robots: dict[str, RobotBundle]
    proc: subprocess.Popen | None = None

    @property
    def url(self) -> str:
        return f"mqtts://127.0.0.1:{self.port}"

    @property
    def conf(self) -> Path:
        return self.root / "mosquitto.conf"

    @property
    def log(self) -> Path:
        return self.root / "mosquitto.log"

    def start(self) -> None:
        with open(self.log, "ab") as out:
            self.proc = subprocess.Popen([self.exe, "-c", str(self.conf)], stdout=out,
                                         stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("mosquitto 起不来:\n" + self.log.read_text())
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("mosquitto 10 s 内没开端口:\n" + self.log.read_text())

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def restart(self) -> None:
        self.stop()
        self.start()

    def site_tls(self) -> dict[str, str]:
        return {"tls_ca": str(self.ca.ca_cert), "tls_cert": str(self.server_crt),
                "tls_key": str(self.server_key)}

    def robot_tls(self, robot_id: str) -> dict[str, str]:
        d = self.robots[robot_id].dir
        return {"tls_ca": str(d / "ca.crt"), "tls_cert": str(d / "robot.crt"),
                "tls_key": str(d / "robot.key")}


def make_broker(root: Path, robots=("A", "B")) -> Broker:
    exe = find_mosquitto()
    if exe is None:
        no_mosquitto("没有 mosquitto(设 NEXWAR_MOSQUITTO 或 apt install mosquitto),"
                     "跳过真 broker 测试")
    ca = SiteCA(root / "ca")
    ca.init(SITE)
    crt, key = ca.issue_server(["localhost", "127.0.0.1"])
    bundles = {r: ca.issue_robot(r, days=30, now_ms=NOW) for r in robots}
    port = free_port()
    acl = root / "acl"
    acl.write_text(render_acl(SITE))
    b = Broker(exe=exe, root=root, port=port, ca=ca, server_crt=crt, server_key=key,
               robots=bundles)
    b.conf.write_text(render_conf(port=port, bind="127.0.0.1", paths=BrokerPaths(
        cafile=ca.ca_cert, certfile=crt, keyfile=key, crlfile=ca.crl, aclfile=acl)))
    return b


@pytest.fixture
def broker(tmp_path):
    b = make_broker(tmp_path)
    b.start()
    yield b
    b.stop()


class 同钟钟差:
    """进程内测试台子用的钟差估计(W09h):台子里狗跟站点用**同一个钟**(假钟或墙钟),钟差本来就是 0。
    真的估计器在这种台子里要攒几条遥测(狗慢的方向 10 条)才算「知道」,而 W09h 起不知道就不派 —— 每条
    派单的测试都得先等 10 s。这里:估计器说不知道就当 0,**有样本照真的算**(钟差大的测试照样拒)。
    钟差本身怎么判(零样本、样本不够、样本过期)在 ``test_site_temporal.py`` 里用真的估计器测。"""

    def __init__(self, real) -> None:
        self.real = real

    def note(self, robot_id, dog_ms, received_ms) -> None:
        self.real.note(robot_id, dog_ms, received_ms)

    def skew_s(self, robot_id):
        got = self.real.skew_s(robot_id)
        return 0.0 if got is None else got

    @property
    def _samples(self):
        return self.real._samples


def 同钟(dispatcher) -> None:
    """把派遣器的钟差估计换成 :class:`同钟钟差`。"""
    dispatcher._skew = 同钟钟差(dispatcher._skew)


def 真钟差(dispatcher) -> None:
    """换回真的估计器(测时间权威本身用)。"""
    s = dispatcher._skew
    if isinstance(s, 同钟钟差):
        dispatcher._skew = s.real


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "new_site_unset: 新站点从「还未布防」起(用户 11-27),不换成老约定")
    config.addinivalue_line(
        "markers", "real_disk: 起飞前存储检查量宿主机真实磁盘(不换成测试替身)")


@pytest.fixture(autouse=True)
def _new_site_armed(request, monkeypatch):
    """用户 11-27:新站点从「还未布防」起。测别的功能的测试都假设站点在布防 —— 默认照老约定;
    测这条本身的带 ``new_site_unset`` 标记。"""
    if request.node.get_closest_marker("new_site_unset") is None:
        monkeypatch.setattr(_modes, "NEW_SITE_SET_BY", "")


# ---------------------------------------------------------------- 定位实施 Phase 3(T22)
# 生产只有「未标定」的误差界,签不出生产运动许可(机器人自主不许动,这是预期)。
# 这里的站点测试把真代理拉起来派任务,测的是许可之上的行为:换成测试替身(定位可信时说已标定)。
# 只在测试进程里;生产代码里没有能换它的配置。同 packages/robot-agent/tests/conftest.py。


class _测试用已标定:
    def bound(self, anchor, odom_ok):
        from nexwar_agent import motion_permit
        b = motion_permit.Uncalibrated().bound(anchor, odom_ok)
        if b.source == "unknown":
            return b
        return motion_permit.ErrorBound("calibrated", b.position_m, b.yaw_rad, applicable=True)


@pytest.fixture(autouse=True)
def _测试误差界(monkeypatch):
    try:
        from nexwar_agent import motion_permit
    except ImportError:                                  # 没装代理包的环境:用不着
        return
    monkeypatch.setattr(motion_permit, "PRODUCTION_BOUNDS", _测试用已标定())


# ---------------------------------------------------------------- 定位实施 Phase 4(独立核对)
# 人给的位置只当先验,提交前要独立核对(生产拿点云套图)。站点测试的仿真没有感知点云:换成测试替身
# 「一律核过」。同 packages/robot-agent/tests/conftest.py。


class _测试用一律核过:
    def __init__(self, rt):
        self.rt = rt

    async def verify(self, pose):
        from nexwar_agent.prior_verify import Verification
        return Verification(True, "测试替身:一律核过")


@pytest.fixture(autouse=True)
def _测试核对(monkeypatch):
    try:
        from nexwar_agent import prior_verify
    except ImportError:
        return
    monkeypatch.setattr(prior_verify, "PRODUCTION", _测试用一律核过)
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", lambda pose: (True, "测试替身"))


# ------------------------------------------------------------ 定位实施 Phase 5:安全余量参数
# 生产全部未标定(签不出许可)。测许可之上的行为时换成一份「已标定」的测试替身,上限给得宽(不改变原有
# 行为);测余量本身的用例用 ``生产余量`` 换回生产那一份。

def 测试用余量():
    from nexwar_agent.safety_margin import PARAMS, MarginModel, Param
    v = {"swept_half_width_m": 0.3, "heading_lever_m": 0.5, "map_error_m": 0.0,
         "perception_error_m": 0.0, "stop_latency_s": 0.2, "brake_decel_mps2": 2.0,
         "max_speed_mps": 3.0, "max_yaw_rate_rps": 3.0, "front_margin_m": 0.0,
         "yaw_decel_rps2": 3.0}
    assert set(v) == set(PARAMS)
    # require_space=False:测许可之上行为的用例大多没装近场感知(没有空间证据);生产那一份必须有
    # (评审 P5-I1,测余量本身的用例按生产要求测)
    return MarginModel({k: Param(x, True, "测试替身") for k, x in v.items()}, require_space=False)


@pytest.fixture(autouse=True)
def _测试余量(monkeypatch):
    from nexwar_agent import safety_margin
    monkeypatch.setattr(safety_margin, "PRODUCTION_MARGIN", 测试用余量())


@pytest.fixture
def 生产余量(monkeypatch):
    from nexwar_agent import safety_margin
    monkeypatch.setattr(safety_margin, "PRODUCTION_MARGIN",
                        safety_margin.MarginModel({k: safety_margin.Param()
                                                   for k in safety_margin.PARAMS}))



# ---- 测试隔离 T-ISO-1(用户 12-05):集成测试不读宿主机的盘 -------------------------------------
# 台式机根分区到 90% 时,代理起飞前的存储检查(生产判据,正确)拒绝所有任务,站点派单测试成片失败,
# 测的不是代码。这里只把测试里**默认**的盘读数换成「一半已用」;要测盘满的用例自己传 ``disk_usage``,
# 不受影响。生产默认值仍是 ``shutil.disk_usage``(``test_T_ISO_1_生产默认仍读真盘`` 守着)。

def _半满(_path):
    return (10**12, 5 * 10**11, 5 * 10**11)


@pytest.fixture(autouse=True)
def _测试隔离_宿主磁盘(monkeypatch):
    from nexwar_agent import outbox, recording
    for fn in (outbox.Outbox.__init__, recording.Recorder.__init__):
        kw = dict(fn.__kwdefaults__ or {})
        if kw.get("disk_usage") is not None:
            kw["disk_usage"] = _半满
            monkeypatch.setattr(fn, "__kwdefaults__", kw)


@pytest.fixture(autouse=True)
def _测试隔离_故障锁存文件(monkeypatch):
    """SF4 阶段 4:生产上锁存文件不存在 = 锁着(要人确认一次)。测试的 store_dir 都是新建的空目录,
    默认按「没锁」起;生产行为由 test_sf4_latch_persist 显式改回 latch 再测,
    源码默认值由守卫测试核对。"""
    from nexwar_agent import fault_latch
    monkeypatch.setattr(fault_latch, "MISSING_POLICY", "clean")
    # D53:测试里的假定位器大都不带源端采样身份;生产值(True)由 test_d53_* 的守卫测试核对
    from nexwar_agent import motion_permit
    monkeypatch.setattr(motion_permit, "REQUIRE_SRC_PROOF", False)


# -------------------------------------------- 起飞前存储检查:测试用的盘(导航研究 12-05)
# 站点测试把真代理拉起来派任务,起飞前检查会量**宿主机**的盘(``shutil.disk_usage``)。开发机盘用到
# 90% 时 92 个站点测试一起失败,同一份代码换台机器结果不同
# (研究 CI-1:注入 50% 全过、注入 95% 全挂)。
# 这里换成固定的「盘还空」;测低空间拒绝的用 ``盘用量`` 设比例;
# 要量真盘的带 ``real_disk`` 标记。
# 生产代码不变:起飞前检查照旧量真盘。

_DISK_TOTAL = 256 * 2**30


def _fake_disk(ratio: float):
    import collections
    usage = collections.namedtuple("usage", "total used free")
    used = int(_DISK_TOTAL * ratio)
    return lambda path: usage(_DISK_TOTAL, used, _DISK_TOTAL - used)


@pytest.fixture(autouse=True)
def _测试盘(request, monkeypatch):
    if request.node.get_closest_marker("real_disk") is not None:
        return
    try:
        from nexwar_agent.engine import preflight
    except ImportError:                                  # 没装代理包的环境:用不着
        return
    from types import SimpleNamespace
    monkeypatch.setattr(preflight, "shutil", SimpleNamespace(disk_usage=_fake_disk(0.5)))


@pytest.fixture
def 盘用量(monkeypatch):
    """``盘用量(0.95)``:起飞前检查看到的盘用了这么多(测低空间拒绝)。"""
    from types import SimpleNamespace

    from nexwar_agent.engine import preflight

    def set_ratio(ratio: float) -> None:
        monkeypatch.setattr(preflight, "shutil", SimpleNamespace(disk_usage=_fake_disk(ratio)))
    return set_ratio
