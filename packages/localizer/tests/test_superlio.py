"""Super-LIO 建图前端(工单 21):位姿 → 雷达轨迹、关键帧、出图要的中间文件。"""

from __future__ import annotations

import json
import math
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from nexwar_localizer import superlio as S


def _yaw_q(yaw: float) -> tuple[float, float, float, float]:
    return (0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2))


def _line(n: int = 100, dt: float = 0.1, v: float = 0.5) -> list[S.Pose]:
    """IMU 沿 x 匀速走,朝向不变。"""
    return [(1000.0 + k * dt, (k * dt * v, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)) for k in range(n)]


def test_随版本带的参数文件_外参是旋转矩阵_雷达在IMU前上方几厘米():
    R, t = S.extrinsic(S.DEFAULT_CONFIG)
    det = np.linalg.det(np.array(R))
    assert abs(det - 1) < 1e-3
    assert np.allclose(np.array(R) @ np.array(R).T, np.eye(3), atol=1e-3)
    assert 0 < np.linalg.norm(t) < 0.2


def test_外参不是12个数_说清楚哪不对(tmp_path):
    f = tmp_path / "x.yaml"
    f.write_text("lio.extrinsic.lidar_imu: [0, 0, 0, 1, 0, 0]\n")
    with pytest.raises(S.SuperLioError, match="12 个数"):
        S.extrinsic(f)
    f.write_text("lio.extrinsic.lidar_imu: [0,0,0, 2,0,0, 0,1,0, 0,0,1]\n")
    with pytest.raises(S.SuperLioError, match="旋转矩阵"):
        S.extrinsic(f)


def test_IMU位姿乘外参_得雷达位姿():
    """/lio/odom 发的是 IMU 位姿(源码 ROSWrapper::pub_odom 用 state.p/state.R):
    雷达 = T_wi·T_il。"""
    R_il = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
    p, R = S.lidar_pose((1.0, 2.0, 0.0), _yaw_q(math.pi / 2), R_il, (0.1, 0.0, 0.05))
    assert np.allclose(p, (1.0, 2.1, 0.05))                     # IMU 转了 90°:外参的 x 变成 y
    assert np.allclose(R, [[-1, 0, 0], [0, -1, 0], [0, 0, 1]])


def test_插值_两头之外和断档里的不给():
    poses = _line(10)
    p, q = S.pose_at(poses, 1000.05)
    assert p[0] == pytest.approx(0.025)
    assert S.pose_at(poses, 999.0) is None
    gap = [poses[0], (poses[0][0] + 1.0, (0.5, 0, 0), (0, 0, 0, 1))]
    assert S.pose_at(gap, poses[0][0] + 0.5) is None


def test_清洗_丢非有限值_离谱值_时间倒退():
    raw = [(2.0, (0, 0, 0), (0, 0, 0, 2.0)), (1.0, (0, 0, 0), (0, 0, 0, 1)),
           (3.0, (math.nan, 0, 0), (0, 0, 0, 1)), (4.0, (1e6, 0, 0), (0, 0, 0, 1)),
           (2.0, (5, 0, 0), (0, 0, 0, 1)), (5.0, (0, 0, 0), (0, 0, 0, 0))]
    got = S.clean(raw)
    assert [r[0] for r in got] == [1.0, 2.0]
    assert got[1][2] == (0.0, 0.0, 0.0, 1.0)                 # 归一化了


def test_关键帧_隔030米取一帧_点按距离裁_轨迹每帧都有(tmp_path):
    poses = _line(100)                                        # 0.5 m/s,9.9 s,4.95 m
    pts = np.array([[5.0, 0, 0]] * 800 + [[0.2, 0, 0]] * 100 + [[100.0, 0, 0]] * 100)
    clouds = [(1000.0 + k * 0.1, None) for k in range(98)]
    n = S.make_keyframes(poses, clouds, tmp_path, [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                         (0, 0, 0), lambda _: pts)
    assert n["scans"] == 98 and n["traj"] == 98
    assert 15 <= n["keyframes"] <= 17                          # 4.85 m / 0.3 m
    lines = (tmp_path / "kf/index.txt").read_text().split("\n")
    first = lines[0].split()
    assert len(first) == 15 and first[-1] == "00000.bin"
    assert np.fromfile(tmp_path / "kf/00000.bin", "<f4").size == 800 * 3   # 0.2 m、100 m 的裁掉
    tum = (tmp_path / "traj.tum").read_text().splitlines()
    t0, x0 = (float(c) for c in tum[0].split()[:2])
    assert x0 == pytest.approx(0.025)                          # 取在扫描中间时刻(头 + 0.05 s)
    vx = float(lines[1].split()[8])
    assert vx == pytest.approx(0.5, abs=0.01)                  # 雷达系的线速度


def test_转弯也取关键帧():
    poses = [(k * 0.1, (0.0, 0.0, 0.0), _yaw_q(math.radians(2 * k))) for k in range(60)]
    clouds = [(k * 0.1, None) for k in range(59)]
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        n = S.make_keyframes(poses, clouds, Path(d), np.eye(3).tolist(), (0, 0, 0),
                             lambda _: np.ones((600, 3)) * 3)
    assert 10 <= n["keyframes"] <= 13                          # 116° / 10°


def test_质量_首尾相距_最大单步():
    q = S.quality(_line(100))
    assert q["path_m"] == pytest.approx(4.95, abs=0.06)
    assert q["start_end_m"] == pytest.approx(4.95)
    assert q["max_step_m"] == pytest.approx(0.05)
    assert q["same_place_dz_p95"] == 0.0, "只走一趟:没有同一处经过两次"


def test_质量_同一处隔30秒以上又经过_记高度差():
    """11-18 出图自动检查:去程回程同一处(水平 0.5 m 内、隔 30 s 以上)高度对不上 = 上下歪了
    (Top Glove 没摆平时东头差 1.2 m;四个合格的包 p95 最多 0.115 m)。"""
    out = [(1000.0 + k * 0.1, (k * 0.05, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)) for k in range(400)]
    back = [(1040.0 + k * 0.1, (20.0 - k * 0.05, 0.0, 0.4), (0.0, 0.0, 0.0, 1.0))
            for k in range(400)]
    q = S.quality(out + back)
    assert q["same_place_dz_p95"] == pytest.approx(0.4, abs=0.01)


class _Run:
    def __init__(self, rc: int = 0) -> None:
        self.rc = rc
        self.cmds: list[list[str]] = []

    def __call__(self, cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        self.cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, self.rc)


def test_出中间文件_kf2sm_再sm2mm_记下前端和质量(tmp_path):
    run = _Run()
    clouds = [(1000.0 + k * 0.1, None) for k in range(98)]
    info = S.prepare(tmp_path / "w", Path("bag"), _line(100), cfg=S.DEFAULT_CONFIG,
                     root=Path("/opt/x"), prior_pipeline=Path("/p.yaml"), run=run,
                     clouds=clouds, xyz_of=lambda _: np.ones((900, 3)) * 4, source="live")
    assert run.cmds[0] == ["/opt/x/bin/kf2sm", str(tmp_path / "w/kf"),
                           str(tmp_path / "w/map.simplemap")]
    assert run.cmds[1][0] == "sm2mm" and "/p.yaml" in run.cmds[1]
    assert not (tmp_path / "w/kf").exists()                    # 关键帧几百 MB,用完删
    assert (tmp_path / "w/traj.tum").is_file()
    saved = json.loads((tmp_path / "w/mola.json").read_text())
    assert saved["builder"] == "super-lio" and saved["source"] == "live"
    assert saved["quality"] == info["quality"] and saved["keyframes"] >= 15


def test_轨迹突跳_跟丢了不出图(tmp_path):
    poses = _line(100)
    poses[50] = (poses[50][0], (9.0, 0.0, 0.0), poses[50][2])
    run = _Run()
    with pytest.raises(S.SuperLioError, match="突跳"):
        S.prepare(tmp_path, Path("bag"), poses, cfg=S.DEFAULT_CONFIG, prior_pipeline=Path("p"),
                  run=run, clouds=[], xyz_of=lambda _: None)
    assert run.cmds == []


def test_位姿太少_工具失败_都说清楚(tmp_path):
    with pytest.raises(S.SuperLioError, match="只给了 5 个位姿"):
        S.prepare(tmp_path, Path("b"), _line(5), cfg=S.DEFAULT_CONFIG, prior_pipeline=Path("p"),
                  clouds=[], xyz_of=lambda _: None)
    with pytest.raises(S.SuperLioError, match="关键帧转 simplemap失败"):
        S.prepare(tmp_path, Path("b"), _line(100), cfg=S.DEFAULT_CONFIG,
                  prior_pipeline=Path("p"), run=_Run(1),
                  clouds=[(1000.0 + k * 0.1, None) for k in range(98)],
                  xyz_of=lambda _: np.ones((900, 3)) * 4)


def test_边走边建_发的话题全改到建图命名空间下_不跟竞品和定位器串():
    a = S.node_args(Path("/c.yaml"), ns_remap=True)
    assert a[:3] == ["--ros-args", "--params-file", "/c.yaml"]
    remaps = [a[i + 1] for i, x in enumerate(a) if x == "-r"]
    assert "/lio/odom:=/nexwar_mapping/lio/odom" in remaps
    assert len(remaps) == len(S.PUBLISHED)
    assert "lio.ros.lidar_topic:=/front_lidar" in a and "lio.map.save_map:=false" in a
    assert "-r" not in S.node_args(Path("/c.yaml"), ns_remap=False)
    assert S.LIVE_TOPIC == "/nexwar_mapping/lio/odom"


def test_现场参数优先(tmp_path, monkeypatch):
    site = tmp_path / "superlio.yaml"
    monkeypatch.setattr(S, "SITE_CONFIG", site)
    assert S.config_path() == S.DEFAULT_CONFIG
    site.write_text("x")
    assert S.config_path() == site


def test_没装_起不来_说先编(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(S, "ROOT", tmp_path)
    assert S.main(["live"]) == 2
    assert "nexwar_superlio_build" in capsys.readouterr().out


def test_装好了才算装好(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "ROOT", tmp_path)
    assert not S.installed()
    for f in (".ok", "install/setup.bash", "bin/kf2sm"):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("")
    assert S.installed()
    assert S.node_exe() == tmp_path / "install/super_lio/lib/super_lio/super_lio_node"


def _fake_front(monkeypatch, tmp_path, *, live: bool):
    from nexwar_localizer import build
    monkeypatch.setattr(S, "ROOT", tmp_path / "root")
    for f in (".ok", "install/setup.bash", "bin/kf2sm"):
        (tmp_path / "root" / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "root" / f).write_text("")
    seen: dict[str, object] = {}

    def read_odom(bag, topic):
        seen.setdefault("read", []).append((Path(bag).name, topic))
        if topic == S.LIVE_TOPIC and not live:
            raise S.SuperLioError("没有")
        return _line(100)

    def run_offline(bag, work, *, cfg):
        seen["offline"] = cfg
        return work / "lio_bag"

    def prepare(work, bag, poses, **kw):
        seen["prepare"] = (kw["source"], kw["prior_pipeline"], len(poses))
        return {"quality": S.quality(poses), "keyframes": 16, "prepare_s": 1.0}

    monkeypatch.setattr(S, "read_odom", read_odom)
    monkeypatch.setattr(S, "run_offline", run_offline)
    monkeypatch.setattr(S, "prepare", prepare)
    monkeypatch.setattr(S, "bag_imu", lambda bag, topic=S.IMU_TOPIC: [])
    monkeypatch.setattr(build, "_plugin", lambda: [])
    return seen


def test_建图命令_录包里有边走边建的位姿就直接用(tmp_path, monkeypatch):
    from nexwar_localizer import build, tools
    seen = _fake_front(monkeypatch, tmp_path, live=True)
    t = tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=True)
    assert seen["read"] == [("bag1", S.LIVE_TOPIC)] and "offline" not in seen
    assert seen["prepare"] == ("live", build.PRIOR_PIPELINE, 100)
    assert set(t) == {"superlio_s", "prepare_s"}


def test_建图命令_老包没有位姿_回放重算_边走边建的没有就报错(tmp_path, monkeypatch):
    from nexwar_localizer import tools
    seen = _fake_front(monkeypatch, tmp_path, live=False)
    tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=False)
    assert seen["read"][-1] == ("lio_bag", "/lio/odom") and seen["prepare"][0] == "replay"
    with pytest.raises(S.SuperLioError):
        tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=True)


def test_现场1104_录包里的位姿是定位模式下的_要能强制回放重算(tmp_path, monkeypatch):
    """11-04 广场:录包时机器人上的定位器在旧图上定位,录进来的 Super-LIO 位姿不是建图轨迹。"""
    from nexwar_localizer import tools
    seen = _fake_front(monkeypatch, tmp_path, live=True)
    tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=False, replay=True)
    assert ("bag1", S.LIVE_TOPIC) not in seen["read"] and "offline" in seen
    assert seen["prepare"][0] == "replay"


def test_建图命令_强制回放和用录下的位姿不能一起开(tmp_path, capsys):
    from nexwar_localizer import tools
    with pytest.raises(SystemExit):
        tools.main(["build", "--bag", str(tmp_path), "--out", str(tmp_path / "o"),
                    "--front", "superlio", "--reuse", "--replay"])
    assert "not allowed with" in capsys.readouterr().err


def test_建图命令_没装Super_LIO_说先编(tmp_path, monkeypatch):
    from nexwar_localizer import tools
    monkeypatch.setattr(S, "ROOT", tmp_path)
    with pytest.raises(S.SuperLioError, match="nexwar_superlio_build"):
        tools._superlio_front(tmp_path / "b", tmp_path / "w", reuse=False)


def test_外参的9个数按列读_跟Super_LIO一样(tmp_path):
    """Super-LIO 用 ``M3 __R(r_data.data())`` 读(Eigen 默认列优先)。按行读差一个转置,前雷达
    朝下的 +X 会被当成朝上,出来的图是镜像的(11-02 商场 v2 包实跑,打包时手性检查拦下)。"""
    f = tmp_path / "x.yaml"
    f.write_text("lio.extrinsic.lidar_imu: [0, 0, 0,  0, 1, 0,  -1, 0, 0,  0, 0, 1]\n")
    R, _ = S.extrinsic(f)
    assert np.allclose(R, [[0, -1, 0], [1, 0, 0], [0, 0, 1]])


def test_随版本带的外参_雷达X朝下_对应IMU的负Y():
    """Airy 装法:雷达 +X 朝下(单帧里地面在 +X 0.5 m);IMU 的 +Y 朝上(Super-LIO 按重力摆正)。"""
    R, _ = S.extrinsic(S.DEFAULT_CONFIG)
    assert R[1][0] < -0.99


def test_位姿断档里走的路_挨得很近的位姿_都不算突跳():
    """台式机录位姿丢帧:1.8 s 没位姿、走了 1.58 m(0.87 m/s)不是跟丢。"""
    poses = _line(100)
    gap = poses[:50] + [(r[0] + 1.7, (r[1][0] + 0.85, 0.0, 0.0), r[2]) for r in poses[50:]]
    q = S.quality(gap)
    assert q["max_jump_m"] == 0 and q["gaps"] == 1
    S.check(q)
    # 两个位姿只隔 5 ms、差 1.5 cm(v2 包里真有):算速度 3 m/s,不是跳
    close = poses[:50] + [(poses[49][0] + 0.005, (poses[49][1][0] + 0.015, 0.0, 0.0),
                           poses[49][2])] + [(r[0] + 0.05, r[1], r[2]) for r in poses[50:]]
    S.check(S.quality(close))
    poses[50] = (poses[50][0], (9.0, 0.0, 0.0), poses[50][2])
    with pytest.raises(S.SuperLioError, match="突跳"):
        S.check(S.quality(poses))


# ---------------------------------------------------------------- 外审 W67-1
def test_外审_停进程组_组长退了组里剩下的也收掉(tmp_path):
    """组长(exec 的 sleep)收到 SIGINT 退了,忽略 SIGINT 的子进程还在:要一起收掉。"""
    import os
    p = subprocess.Popen(["bash", "-c", "(trap '' INT; sleep 300) & exec sleep 300"],
                         start_new_session=True)
    time.sleep(0.5)
    S._stop(p, grace_s=5)
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.killpg(p.pid, 0)


def test_外审_回放时节点或录包提前退了_说哪个和日志(tmp_path):
    dead = subprocess.Popen(["true"])
    dead.wait()
    alive = subprocess.Popen(["sleep", "30"])
    try:
        with pytest.raises(S.SuperLioError, match="Super-LIO.*提前退出.*n.log"):
            S._check_alive([("Super-LIO", dead, tmp_path / "n.log"),
                            ("录位姿", alive, tmp_path / "r.log")])
        S._check_alive([("录位姿", alive, tmp_path / "r.log")])
    finally:
        alive.kill()


def test_外审_位姿只盖住开头一段_不出残缺的图(tmp_path):
    clouds = [(1000.0 + k * 0.1, None) for k in range(1000)]          # 100 s 点云
    with pytest.raises(S.SuperLioError, match="位姿只覆盖"):
        S.prepare(tmp_path, Path("b"), _line(100), cfg=S.DEFAULT_CONFIG,  # 位姿只有前 10 s
                  prior_pipeline=Path("p"), run=_Run(), clouds=clouds,
                  xyz_of=lambda _: np.ones((900, 3)) * 4)


def test_外审_竖直方向一帧跳10米也算突跳():
    poses = _line(100)
    t, p, q = poses[50]
    poses[50] = (t, (p[0], p[1], 10.0), q)
    with pytest.raises(S.SuperLioError, match="突跳"):
        S.check(S.quality(poses))


def test_外审_外参旋转部分要正交_不能带缩放(tmp_path):
    f = tmp_path / "x.yaml"
    f.write_text("lio.extrinsic.lidar_imu: [0,0,0, 2,0,0, 0,0.5,0, 0,0,1]\n")
    with pytest.raises(S.SuperLioError, match="旋转矩阵"):
        S.extrinsic(f)
    f.write_text("lio.extrinsic.lidar_imu: [0,0,nan, 1,0,0, 0,1,0, 0,0,1]\n")
    with pytest.raises(S.SuperLioError):
        S.extrinsic(f)


def _walk() -> tuple[list[S.Pose], list[tuple[float, int]]]:
    """边走边转(取关键帧两条规则都碰到),中间位姿断档 0.8 s(那几帧没位姿)。"""
    poses = []
    for k in range(200):
        t = 2000.0 + k * 0.1
        if 2080.0 < t < 2080.8:
            continue
        poses.append((t + 0.1, (k * 0.04, 0.01 * k, 0.0), _yaw_q(math.radians(1.5 * k))))
    clouds = [(2000.0 + k * 0.1, k) for k in range(198)]
    return poses, clouds


def _cloud(k: int) -> np.ndarray:
    rng = np.random.default_rng(k)
    return rng.uniform(-6, 6, (900, 3))


def _files(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*"))
            if p.is_file()}


def test_W75_边走边存关键帧_位姿晚到_出的文件跟录完再取的逐字节一样(tmp_path):
    poses, clouds = _walk()
    R, t = [[0, -1, 0], [1, 0, 0], [0, 0, 1]], (0.1, 0.0, 0.05)
    want = S.make_keyframes(poses, clouds, tmp_path / "a", R, t, _cloud)
    live = S.LiveKeyframes(S.Keyframer(tmp_path / "b", R, t, _cloud))
    decoded = []
    live.k.xyz_of = lambda k: decoded.append(k) or _cloud(k)
    pi = 0
    for ts, k in clouds:                     # 位姿比点云晚 0.15 s 到(Super-LIO 算完一帧才发)
        while pi < len(poses) and poses[pi][0] <= ts - 0.05:
            live.on_pose(*poses[pi])
            pi += 1
        live.on_scan(ts, k)
    for p in poses[pi:]:
        live.on_pose(*p)
    got = live.close()
    assert got == want
    assert _files(tmp_path / "b") == _files(tmp_path / "a")
    assert len(decoded) == want["keyframes"], "只解关键帧那几帧(一帧原始点云 4.5 MB)"


def test_W75_边走边存_关键帧每存一个就落盘_文件先写成点开头的再改名(tmp_path):
    poses, clouds = _walk()
    live = S.LiveKeyframes(S.Keyframer(tmp_path, np.eye(3).tolist(), (0, 0, 0), _cloud))
    for p in poses[:40]:
        live.on_pose(*p)
    for ts, k in clouds[:30]:
        live.on_scan(ts, k)
    names = sorted(p.name for p in (tmp_path / "kf").iterdir())
    assert "00000.bin" in names and not [n for n in names if n.startswith(".")]
    rows = (tmp_path / "kf/index.txt").read_text().splitlines()
    assert len(rows) == len([n for n in names if n.endswith(".bin")]), "索引跟着写,进程没了也留着"


def test_W75_关键帧按体素降采样_裁剪和点数门槛照旧在降采样之前(tmp_path):
    poses = _line(30)
    pts = np.vstack([np.array([[5.0, 0, 0]] * 800), [[0.2, 0, 0]] * 100])
    n = S.make_keyframes(poses, [(1000.0, None)], tmp_path, np.eye(3).tolist(), (0, 0, 0),
                         lambda _: pts, voxel=0.05)
    assert n["keyframes"] == 1
    assert np.fromfile(tmp_path / "kf/00000.bin", "<f4").size == 3, "800 个同一点留一个"


def test_W75_位姿一直不来_等够了按没位姿算_不一直攒着原始点云(tmp_path):
    live = S.LiveKeyframes(S.Keyframer(tmp_path, np.eye(3).tolist(), (0, 0, 0), _cloud),
                           wait_s=1.0)
    for k in range(40):
        live.on_scan(3000.0 + k * 0.1, k)
    assert len(live.pending) <= 11
    assert live.close()["traj"] == 0


def test_W75_边走边存_收到的位姿另记一份_建完把关用(tmp_path):
    live = S.LiveKeyframes(S.Keyframer(tmp_path, np.eye(3).tolist(), (0, 0, 0), _cloud),
                           log=tmp_path / "lio.tum")
    for p in _line(5):
        live.on_pose(*p)
    live.on_pose(1000.2, (float("nan"), 0, 0), (0, 0, 0, 1))      # 坏的、时间倒退的不记
    live.close()
    assert S.read_tum_poses(tmp_path / "lio.tum") == S.clean(_line(5))


def _live_dir(d: Path, poses: list[S.Pose], scans: int = 98) -> dict:
    live = S.LiveKeyframes(S.Keyframer(d, np.eye(3).tolist(), (0, 0, 0),
                                       lambda _: np.ones((900, 3)) * 4), log=d / "lio.tum")
    for p in poses:
        live.on_pose(*p)
    for k in range(scans):
        live.on_scan(1000.0 + k * 0.1, None)
    n = live.close()
    (d / S.LIVE_FILE).write_text(json.dumps({**n, "clock_offset_s": 0.01, "odom": []}))
    return n


def test_W75_用边走边存的关键帧出中间文件_不读录包(tmp_path):
    kd = tmp_path / "kf-live"
    n = _live_dir(kd, _line(100))
    run = _Run()
    info = S.prepare_live(tmp_path / "w", kd, cfg=S.DEFAULT_CONFIG, root=Path("/opt/x"),
                          prior_pipeline=Path("/p.yaml"), run=run)
    assert run.cmds[0] == ["/opt/x/bin/kf2sm", str(kd / "kf"), str(tmp_path / "w/map.simplemap")]
    assert run.cmds[1][0] == "sm2mm" and "/p.yaml" in run.cmds[1]
    assert (tmp_path / "w/traj.tum").read_text() == (kd / "traj.tum").read_text()
    saved = json.loads((tmp_path / "w/mola.json").read_text())
    assert saved["source"] == "live-kf"
    assert saved["keyframes"] == n["keyframes"] == info["keyframes"]
    assert saved["quality"] == S.quality(_line(100))
    assert (kd / "kf").is_dir(), "关键帧是站点那份的原料:不在这儿删"


def test_W75_边走边存的没收尾_或者轨迹突跳_都不出图_说清楚(tmp_path):
    kd = tmp_path / "kf-live"
    _live_dir(kd, _line(100))
    (kd / S.LIVE_FILE).unlink()
    with pytest.raises(S.SuperLioError, match="没收尾"):
        S.prepare_live(tmp_path / "w", kd, cfg=S.DEFAULT_CONFIG, prior_pipeline=Path("p"),
                       run=_Run())
    poses = _line(100)
    poses[50] = (poses[50][0], (9.0, 0.0, 0.0), poses[50][2])
    _live_dir(kd, poses)
    with pytest.raises(S.SuperLioError, match="突跳"):
        S.prepare_live(tmp_path / "w", kd, cfg=S.DEFAULT_CONFIG, prior_pipeline=Path("p"),
                       run=_Run())
    _live_dir(kd, _line(100)[:30])                  # 位姿只盖住开头 3 秒
    with pytest.raises(S.SuperLioError, match="覆盖"):
        S.prepare_live(tmp_path / "w", kd, cfg=S.DEFAULT_CONFIG, prior_pipeline=Path("p"),
                       run=_Run())


def test_W75_建图命令_有边走边存的关键帧就用_不读录包(tmp_path, monkeypatch):
    from nexwar_localizer import tools
    seen = _fake_front(monkeypatch, tmp_path, live=True)
    monkeypatch.setattr(S, "prepare_live", lambda work, kd, **kw: seen.setdefault(
        "live", (kd, kw["prior_pipeline"])) and {"quality": S.quality(_line(100)),
                                                  "keyframes": 16, "prepare_s": 0.5})
    t = tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=True,
                              keyframes=tmp_path / "kd")
    assert seen["live"][0] == tmp_path / "kd"
    assert "read" not in seen and "prepare" not in seen, "录包一帧都不读"
    assert t["prepare_s"] == 0.5


def test_W75_建图命令_边走边存的不全_退回读录包_原因记下(tmp_path, monkeypatch):
    from nexwar_localizer import tools

    def bad(*a, **kw):
        raise S.SuperLioError("边走边存的关键帧没收尾")
    seen = _fake_front(monkeypatch, tmp_path, live=True)
    monkeypatch.setattr(S, "prepare_live", bad)
    t = tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=True,
                              keyframes=tmp_path / "kd")
    assert seen["prepare"][0].startswith("live") and "没收尾" in seen["prepare"][0], \
        "build.json 的 mola.source 写着为什么没用边走边存的"
    assert set(t) == {"superlio_s", "prepare_s"}


# ---------------------------------------------------------------- Top Glove 11-17:后雷达也进图
def test_TG1117_给了后雷达外参_只拿去打栅格射线_点云和关键帧照旧只用前雷达(tmp_path, monkeypatch):
    """Top Glove 11-17:Super-LIO 建图只读 /front_lidar,后雷达看到的那一半没进图。
    笔记本核 v6:后雷达的点进了点云,地面被抬高 10–30 cm(外参只对上 59%),底图起波纹、
    主通道冒障碍和路沿。改成后雷达只拿去打栅格的射线(清空地),点云、关键帧、路沿、底图
    照旧只用前雷达。"""
    from nexwar_localizer import build, tools
    got: dict[str, object] = {}
    monkeypatch.setattr(tools, "_superlio_front",
                        lambda bag, work, **kw: got.update(front=kw) or {})
    monkeypatch.setattr(tools, "_loop_closure", lambda s: None)

    def package(work, out, **kw):
        got["read_scans"] = kw.get("read_scans")
        got["extra"] = kw.get("read_extra_rays")
        (out).mkdir(parents=True, exist_ok=True)
        (out / "build.json").write_text("{}")
        return []

    monkeypatch.setattr(build, "package", package)
    lid = tmp_path / "lidars.json"
    lid.write_text(json.dumps({"version": 1, "T_front_rear": np.eye(4).tolist(),
                               "calibrated": True}))
    assert tools.main(["build", "--bag", str(tmp_path), "--out", str(tmp_path / "o"),
                       "--front", "superlio", "--rear-lidars", str(lid)]) == 0
    assert "rear" not in got["front"], "关键帧照旧只用前雷达"
    assert got["read_scans"] is None, "栅格的主射线照旧是前雷达(不合并,v7 合并帧慢 8 倍)"
    assert got["extra"] is not None, "后雷达是另一批射线"


def test_TG1117_建图命令_后雷达外参没标定就拒_不悄悄用几何初值(tmp_path, capsys):
    from nexwar_localizer import tools
    assert tools.main(["build", "--bag", str(tmp_path), "--out", str(tmp_path / "o"),
                       "--front", "superlio", "--rear-lidars", str(tmp_path / "none.json")]) == 2
    assert "没标定" in capsys.readouterr().out


# ---------------------------------------------------------------- Top Glove 11-17:按重力摆平
def _drifted(n: int = 1200, dt: float = 0.1, v: float = 0.6, deg: float = 4.0):
    """平地上沿 x 直走 120 s;估出来的姿态俯仰从 0 漂到 ``deg``,位移跟着转(z 一路爬)。IMU 量的是真的
    比力(机身真是平的:一直是 +Z 的 9.81),加一点走路的抖动。回(估出来的位姿, IMU)。"""
    rng = np.random.default_rng(5)
    poses, p = [], np.zeros(3)
    for k in range(n):
        t = 1000.0 + k * dt
        a = math.radians(deg) * k / (n - 1)
        q = (0.0, math.sin(-a / 2), 0.0, math.cos(-a / 2))          # 绕 y 转 -a:往前抬头
        if k:
            R = np.array(S.quat_to_mat(q))
            p = p + R @ np.array([v * dt, 0.0, 0.0])
        poses.append((t, tuple(p), q))
    imu = [(1000.0 + k * 0.01, *(np.array([0.0, 0.0, 9.81]) + rng.normal(0, 0.5, 3)))
           for k in range(n * 10)]
    return poses, imu


def test_TG1117_姿态漂了4度_按IMU重力摆平_高度回到平的_姿态回正():
    """Top Glove 11-17(笔记本核):Super-LIO 俯仰 / 横滚漂了约 4°,轨迹东头「高 1.2 m」是假的,
    先验 3D 图西头歪了。每 20 s 拿 IMU 的比力按轨迹转到世界系取平均 = 那段的「上」,
    把轨迹逐段转正。"""
    poses, imu = _drifted()
    z0 = max(p[1][2] for p in poses) - min(p[1][2] for p in poses)
    assert z0 > 2.0, "漂了 4°、走 72 m:z 爬了两米多"
    out, info = S.level(poses, imu)
    assert info["applied"] and 3.0 < info["max_deg"] < 5.0, info
    z = [p[1][2] for p in out]
    assert max(z) - min(z) < 0.2, f"摆平后高低差 {max(z) - min(z):.2f} m"
    assert abs(out[-1][1][0] - 0.6 * 0.1 * 1199) < 0.5, "往前走的距离不变"
    up = np.array(S.quat_to_mat(out[-1][2])) @ np.array([0.0, 0.0, 1.0])
    assert math.degrees(math.acos(min(1.0, up[2]))) < 0.5, "最后的姿态回正"
    assert [p[0] for p in out] == [p[0] for p in poses]


def _rows(path: Path, cols: int = 8) -> np.ndarray:
    return np.array([[float(c) for c in ln.split()[:cols]]
                     for ln in path.read_text().splitlines()])


def _live_drifted(kd: Path, *, with_imu: bool = True) -> tuple[list[S.Pose], list, list]:
    """现场边走边存(W75):漂了 4° 的那一趟,位姿、点云、IMU 都按到的顺序喂;``with_imu`` 关掉 = 老版本
    预览(不记 IMU)。外参跟机器人上一样取参数文件里的。"""
    poses, imu = _drifted()
    clouds = [(1000.0 + k * 0.1, k) for k in range(1198)]
    R, t = S.extrinsic(S.DEFAULT_CONFIG)
    live = S.LiveKeyframes(S.Keyframer(kd, R, t, _cloud, voxel=S.KF_VOXEL_M), log=kd / "lio.tum",
                           imu_log=kd / S.IMU_FILE if with_imu else None)
    ii = 0
    for p, (ts, k) in zip(poses, clouds + [(None, None)] * 2, strict=False):
        while ii < len(imu) and imu[ii][0] <= p[0]:
            live.on_imu(*imu[ii])
            ii += 1
        live.on_pose(*p)
        if ts is not None:
            live.on_scan(ts, k)
    n = live.close()
    (kd / S.LIVE_FILE).write_text(json.dumps({**n, "clock_offset_s": 0.0, "odom": []}))
    return poses, imu, clouds


def test_现场关键帧_IMU另记一份_最多每秒100条(tmp_path):
    live = S.LiveKeyframes(S.Keyframer(tmp_path, np.eye(3).tolist(), (0, 0, 0), _cloud),
                           imu_log=tmp_path / S.IMU_FILE)
    for k in range(400):                                     # 200 Hz 来 2 s
        live.on_imu(1000.0 + k * 0.005, 0.1, 0.2, 9.8)
    live.close()
    rows = _rows(tmp_path / S.IMU_FILE, 4)
    assert 190 <= len(rows) <= 201 and np.allclose(rows[0], [1000.0, 0.1, 0.2, 9.8])


def test_现场关键帧_漂了4度_打包时按记下的IMU摆平_跟录包那条路一样(tmp_path):
    """11-18:站点上从边走边存的关键帧打包(客户自己建图走的这条)原来不摆平 —— Top Glove 那种场地
    客户自己建出来还是歪 4°。打包时拿记下的 IMU 摆平,关键帧和轨迹的位姿按摆平后的重写,点云不动。"""
    kd = tmp_path / "kf-live"
    poses, imu, clouds = _live_drifted(kd)
    R, t = S.extrinsic(S.DEFAULT_CONFIG)
    lv_poses, _ = S.level(S.clean(poses), S.read_imu(kd / S.IMU_FILE))
    S.make_keyframes(lv_poses, clouds, tmp_path / "want", R, t, _cloud)
    run = _Run()
    info = S.prepare_live(tmp_path / "w", kd, cfg=S.DEFAULT_CONFIG, root=Path("/opt/x"),
                          prior_pipeline=Path("/p.yaml"), run=run)
    assert run.cmds[0][1] == str(tmp_path / "w/kf"), "摆平了:用改过位姿的那份关键帧"
    traj, want = _rows(tmp_path / "w/traj.tum"), _rows(tmp_path / "want/traj.tum")
    assert traj.shape == want.shape and np.abs(traj - want).max() < 1e-5
    got = _rows(tmp_path / "w/kf/index.txt")                 # 取哪几帧照现场取的,位姿对上
    at = {round(r[0], 6): r for r in want}
    assert np.abs(np.array([at[round(r[0], 6)] for r in got]) - got).max() < 1e-5
    names = [ln.split()[-1] for ln in (tmp_path / "w/kf/index.txt").read_text().splitlines()]
    assert all((tmp_path / "w/kf" / nm).read_bytes() == (kd / "kf" / nm).read_bytes()
               for nm in names)
    assert _rows(kd / "kf/index.txt").shape == got.shape and \
        np.abs(_rows(kd / "kf/index.txt") - got).max() > 0.5, "站点那份原料不改"
    saved = json.loads((tmp_path / "w/mola.json").read_text())
    assert saved["level"]["applied"] and 3.0 < saved["level"]["max_deg"] < 5.0
    z = got[:, 3]
    assert z.max() - z.min() < 0.3, f"摆平后关键帧高低差 {z.max() - z.min():.2f} m"
    assert info["quality"] == saved["quality"]


def test_回归台_从录包模拟现场的关键帧目录_跟机器人上存的逐字节一样(tmp_path):
    """回归台(11-18)要验客户走的那条打包路:录包 + Super-LIO 位姿 → 跟机器人边走边存一样的目录。"""
    kd = tmp_path / "robot"
    poses, imu, clouds = _live_drifted(kd)
    n = S.live_from_bag(poses, clouds, imu, tmp_path / "sim", cfg=S.DEFAULT_CONFIG,
                        xyz_of=_cloud)
    want = {k: v for k, v in _files(kd).items() if k != S.LIVE_FILE}
    got = _files(tmp_path / "sim")
    assert {k: v for k, v in got.items() if k != S.LIVE_FILE} == want
    live = json.loads(got[S.LIVE_FILE])
    assert live["keyframes"] == n["keyframes"] == json.loads(_files(kd)[S.LIVE_FILE])["keyframes"]
    S.prepare_live(tmp_path / "w", tmp_path / "sim", cfg=S.DEFAULT_CONFIG, root=Path("/opt/x"),
                   prior_pipeline=Path("/p.yaml"), run=_Run())


def test_现场关键帧_老版本没记IMU_照旧打包_写明没摆平(tmp_path):
    kd = tmp_path / "kf-live"
    _live_drifted(kd, with_imu=False)
    run = _Run()
    S.prepare_live(tmp_path / "w", kd, cfg=S.DEFAULT_CONFIG, root=Path("/opt/x"),
                   prior_pipeline=Path("/p.yaml"), run=run)
    assert run.cmds[0][1] == str(kd / "kf")
    saved = json.loads((tmp_path / "w/mola.json").read_text())
    assert saved["level"]["applied"] is False and "IMU" in saved["level"]["why"]


def test_TG1117_没漂_摆平不改():
    poses, imu = _drifted(deg=0.0)
    out, info = S.level(poses, imu)
    assert info["max_deg"] < 0.5
    assert np.allclose([p[1] for p in out], [p[1] for p in poses], atol=0.05)


def test_TG1117_IMU不够或者偏得离谱_不摆平_写明为什么():
    poses, imu = _drifted()
    out, info = S.level(poses, imu[:20])
    assert not info["applied"] and "IMU" in info["why"] and out == poses
    tilted = [(t, ax, ay + 3.0, az) for t, ax, ay, az in imu]          # 偏了约 17°:IMU 有问题
    out, info = S.level(poses, tilted)
    assert not info["applied"] and "°" in info["why"] and out == poses


def test_TG1117_建图命令_拿录包里的IMU摆平再出关键帧_记进mola_json(tmp_path, monkeypatch):
    from nexwar_localizer import tools
    seen = _fake_front(monkeypatch, tmp_path, live=True)
    got: dict[str, object] = {}
    _, imu = _drifted()
    monkeypatch.setattr(S, "bag_imu",
                        lambda bag, topic=S.IMU_TOPIC: got.update(bag=Path(bag).name) or imu)

    def prepare(work, bag, poses, **kw):
        got["level"] = kw.get("level")
        return {"quality": S.quality(poses), "keyframes": 3, "prepare_s": 1.0}

    monkeypatch.setattr(S, "prepare", prepare)
    tools._superlio_front(tmp_path / "bag1", tmp_path / "w", reuse=True)
    assert got["bag"] == "bag1" and seen["read"] == [("bag1", S.LIVE_TOPIC)]
    assert got["level"] is not None and "applied" in got["level"]


def _out_and_back(bias_g=(-0.0147, 0.0, 0.0016), drift_deg=3.5, tilt0_deg=0.95, tail_yaws=()):
    """笔记本 11-17 v11:往东走 150 s,掉头往西走 150 s(北移 8 m),地是平的。估出来的姿态:
    起步就偏 ``tilt0_deg``(绕 y),最后 80 s 再漂到 ``drift_deg``。IMU(z 朝上)量真比力 +
    水平零偏 ``bias_g``(单位 g)。回(估出来的位姿, IMU, 每个位姿的真 x)。"""
    rng = np.random.default_rng(7)
    dt, v, g = 0.1, 0.6, 9.81
    poses, imu, true_x = [], [], []
    p_est = np.zeros(3)
    x_true = np.zeros(3)
    n = 3000
    for k in range(n):
        t = 1000.0 + k * dt
        yaw = 0.0 if k < n // 2 else math.pi
        if tail_yaws and k >= n - 800:                     # 最后 80 s 换成别处没走过的朝向
            yaw = tail_yaws[min(len(tail_yaws) - 1, (k - (n - 800)) * len(tail_yaws) // 800)]
        extra = max(0.0, (t - (1000.0 + n * dt - 80.0)) / 80.0) * (drift_deg - tilt0_deg)
        a = math.radians(tilt0_deg + extra)
        D = np.array(S.quat_to_mat((0.0, math.sin(-a / 2), 0.0, math.cos(-a / 2))))
        Rt = np.array(S.quat_to_mat((0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2))))
        if k == n // 2:
            step_true = np.array([0.0, 8.0, 0.0])
        elif k:
            step_true = Rt @ np.array([v * dt, 0.0, 0.0])
        else:
            step_true = np.zeros(3)
        x_true = x_true + step_true
        p_est = p_est + D @ step_true
        poses.append((t, tuple(p_est), S.mat_to_quat((D @ Rt).tolist())))
        true_x.append(x_true[0])
        for j in range(10):
            f = Rt.T @ np.array([0.0, 0.0, g]) + g * np.array(bias_g) + rng.normal(0, 0.5, 3)
            imu.append((t + j * 0.01, *f))
    return poses, imu, np.array(true_x)


def test_TG1117_v11_IMU有水平零偏_去程回程不被摆到不同高度():
    """笔记本核 v11:加速度计约 0.84° 水平零偏没扣,去程回程朝向相反 → 纠成相反方向,同一个 x 处
    回程比去程低 0.3–0.5 m、中段先验图摆出 y 向坡。先按「上 = 常量 + R·零偏」估零偏再扣。"""
    poses, imu, tx = _out_and_back()
    out, info = S.level(poses, imu)
    assert info["applied"] and 0.6 < info["bias_deg"] < 1.1, info
    z = np.array([p[1][2] for p in out])
    half = len(out) // 2
    worst = 0.0
    for x in (10.0, 40.0, 70.0):
        i = int(np.argmin(np.abs(tx[:half] - x)))
        j = half + int(np.argmin(np.abs(tx[half:] - x)))
        worst = max(worst, abs(z[i] - z[j]))
    # 这份是从段边界起线性慢漂:漂的头两段平均只偏 0.32°、0.96°,不过门槛,用常量,差 0.30 m
    # (不摆平 0.67)。真数据里没漂的段也到 0.96°(Top Glove 第 16 段,逐段纠了西头反而低 0.27 m;
    # 商场 Super-LIO 重跑 0.71–0.83°)—— 这么慢的开头跟噪声分不开,按真数据取舍(台式机 11-18)
    assert worst < 0.35, f"同一个 x 去程回程高低差 {worst:.2f} m"
    assert max(z) - min(z) < 0.4, f"摆平后高低差 {max(z) - min(z):.2f} m"  # 同上,慢漂的开头



def test_TG1117_v12_漂的那几段朝向别处没有_零偏不被漂移带偏():
    """笔记本核 v12:西头漂的 6 段朝向(-94°、-137°)只在漂的时候出现,先全量最小二乘,零偏把漂移
    「解释」掉(估成 1.47°,应约 0.84°),按离群也剔不掉,结果纠反、回程比去程高 0.45–0.7 m。
    要先找一致的大多数(RANSAC):16 段对 6 段。"""
    rng = np.random.default_rng(3)
    g = np.array([math.radians(0.95), 0.0, 1.0])
    b = np.array([-0.0147, 0.0016])                     # IMU 系 x、y(z 朝上)
    wrong = b + np.array([-0.045, 0.02])                # 漂的那几段差了约 2.8°,「看起来像」零偏
    U, M = [], []
    for yaw in [0.0, math.pi] * 8 + [math.radians(-94)] * 3 + [math.radians(-137)] * 3:
        R = np.array(S.quat_to_mat((0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2))))
        bb = b if len(U) < 16 else wrong
        U.append(g + R[:, :2] @ bb + rng.normal(0, math.radians(0.2), 3))
        M.append(R[:, :2])
    est, why = S._imu_bias(np.array(U), np.array(M))
    assert why == "" and np.linalg.norm(est - b) < math.radians(0.15), (est, why)


def test_TG1117_v13_真数据22段_零偏约0点9度_没漂的16段用同一个纠正_漂的6段逐段纠():
    """笔记本 11-17 导出的 Top Glove 那包每 20 s 一段(按 :func:`superlio.level` 的算法,IMU y 轴
    朝上)。核 v13:零偏对了(0.90°),但「前后各一段平均」把纠正量摊开、滞后,去程回程差 0.12–0.27 m、
    西头压过头 0.5 m。偏离常量重力不到 1° 的段都用常量纠,只有漂了的段逐段纠(笔记本模拟:两条线差
    ≤0.10 m、西头 -0.23 正好对上真高)。"""
    d = np.load(Path(__file__).parent / "data" / "level-windows-1117.npz")
    flat = [i for i in range(3) if i != int(d["up_axis"])]
    C, b, why, const = S._window_ups(d["U"], d["M"][:, :, flat])
    assert why == "" and 0.75 < math.degrees(float(np.linalg.norm(b))) < 1.0, (b, why)
    # 第 16 段偏 0.85°,从高度看不是漂(笔记本核 v14:它也逐段纠时西头回程 -0.48,真高 -0.21;
    # 用常量时模拟 -0.23)—— 挨着漂的段不再另算,按门槛判
    assert const[:16].all() and not const[16:].any(), const
    tilt = [math.degrees(math.acos(c[2] / np.linalg.norm(c))) for c in C]
    assert max(tilt[:16]) - min(tilt[:16]) < 1e-9, "没漂的段纠正一样"
    assert min(tilt[16:]) > 2.0, tilt


def test_商场1102_平地20段_偏0点7度的两段不当漂_全用同一个常量纠():
    """台式机 11-18 拿商场 mall3 的包核平地(Super-LIO 按现在的配置回放):20 段中位 0.20°,
    门槛按「3 倍中位、不低于 0.5°」算出 0.61°,第 6、7 段 0.71–0.72° 被当漂逐段纠,同一处去程回程
    高度差 0.055 → 0.081 m(最大 0.069 → 0.126)。门槛下限抬到 0.8°(固定 1° 不行:合成的慢漂
    第二段 0.96° 就认不出来):20 段全用常量,差 0.047 m。"""
    d = np.load(Path(__file__).parent / "data" / "level-windows-mall3.npz")
    flat = [i for i in range(3) if i != int(d["up_axis"])]
    C, b, why, const = S._window_ups(d["U"], d["M"][:, :, flat])
    assert why == "" and const.all(), const


def test_商场1102_重跑SuperLIO_同两段偏到0点83度_还是不当漂():
    """台式机 11-18 回归台:同一个商场包 Super-LIO 每回放一遍,第 6、7 段偏 0.71 / 0.77 / 0.83°
    不等(中位都约 0.2°),下限 0.8° 压不住第三遍。没漂的段 Top Glove 到 0.96°、真漂的 2.04° 以上 ——
    门槛固定在中间。"""
    d = np.load(Path(__file__).parent / "data" / "level-windows-mall3-rerun.npz")
    flat = [i for i in range(3) if i != int(d["up_axis"])]
    C, b, why, const = S._window_ups(d["U"], d["M"][:, :, flat])
    assert why == "" and const.all(), const


def test_后雷达_每存一个前雷达关键帧顺手存时刻最近的一帧_配不上的不存_前雷达的文件不变(tmp_path):
    """11-18 Top Glove:站点那条路只有前雷达,平面图空地比录包那条少 19 %。后雷达的帧跟着关键帧存在
    同一个 kf/ 里(旧站点收件照收),另记 rear.txt;前雷达的关键帧、索引、轨迹一个字节不变。"""
    poses, clouds = _walk()
    R, t = [[0, -1, 0], [1, 0, 0], [0, 0, 1]], (0.1, 0.0, 0.05)

    def run(d: Path, rear: bool) -> dict:
        live = S.LiveKeyframes(S.Keyframer(d, R, t, _cloud))
        pi = 0
        for ts, k in clouds:
            if rear and not 100 <= k < 120:   # 后雷达比前雷达晚 0.03 s;第 100–119 帧那段丢了
                live.on_rear(ts + 0.03, 1000 + k)
            while pi < len(poses) and poses[pi][0] <= ts - 0.05:
                live.on_pose(*poses[pi])
                pi += 1
            live.on_scan(ts, k)
        for p in poses[pi:]:
            live.on_pose(*p)
        return live.close()

    plain, both = run(tmp_path / "a", False), run(tmp_path / "b", True)
    assert {k: v for k, v in both.items() if k != "rear_keyframes"} == plain
    fa, fb = _files(tmp_path / "a"), _files(tmp_path / "b")
    assert {k: v for k, v in fb.items() if not k.startswith(("kf/r", "kf/rear"))} == fa
    kf_t = [float(r.split()[0]) for r in (tmp_path / "b/kf/index.txt").read_text().splitlines()]
    rows = [r.split() for r in (tmp_path / "b/kf/rear.txt").read_text().splitlines()]
    assert 0 < len(rows) == both["rear_keyframes"] < len(kf_t), "配不上的那段不存"
    for i, (st, name) in enumerate(rows):
        assert name == f"r{i:05d}.bin" and (tmp_path / "b/kf" / name).is_file()
        assert min(abs(float(st) - k) for k in kf_t) <= S.REAR_MATCH_S
        assert not 2010.0 <= float(st) < 2012.0


def test_后雷达_录包模拟机器人_外参抄进关键帧目录(tmp_path):
    poses, clouds = _walk()
    lj = tmp_path / "lidars.json"
    lj.write_text('{"version": 1}')
    kd = tmp_path / "kd"
    n = S.live_from_bag(poses, clouds, [], kd, cfg=S.DEFAULT_CONFIG, xyz_of=_cloud,
                        rear=[(ts + 0.02, k) for ts, k in clouds], rear_lidars=lj)
    assert n["rear_keyframes"] == n["keyframes"]
    assert (kd / S.REAR_LIDARS).read_text() == '{"version": 1}'
    assert json.loads((kd / S.LIVE_FILE).read_text())["rear_keyframes"] == n["rear_keyframes"]


def test_后雷达关键帧按10厘米降采样_前雷达还是5厘米(tmp_path):
    """用户 11-21:后雷达只拿去打栅格射线清空地,按 10 cm 存(Top Glove 往站点传 414 → 约 270 MB);
    前雷达的关键帧照旧 5 cm(点云、路沿、底图都用它)。"""
    g = np.arange(0.0, 2.0, 0.025)
    # 2.5 cm 一格的一片(在量程里)
    dense = np.array([(3.0 + x, y, 0.5) for x in g for y in g], float)
    k = S.Keyframer(tmp_path, np.eye(3).tolist(), (0.0, 0.0, 0.0), lambda m: dense,
                    voxel=S.KF_VOXEL_M)
    k.rear(10.0, "r")
    k._save_rear(10.0)
    got = np.fromfile(tmp_path / "kf" / "r00000.bin", "<f4").reshape(-1, 3)
    assert S.REAR_KF_VOXEL_M == 0.10 and S.KF_VOXEL_M == 0.05
    # 2 m × 2 m:10 cm 一格约 400 个点(5 cm 时约 1600)
    assert 300 <= len(got) <= 500, len(got)


def test_用户1205_手动离线回放_换隔离域并用大共享内存段(tmp_path):
    """E00:本机 UDP 下 2.2 MB 点云只收到三到五成;离线回放改走 64 MB 共享内存段(实测 846/846)。"""
    big = lambda: S.OFFLINE_SHM_NEED                                        # noqa: E731
    e = S.offline_env({"PATH": "/usr/bin"}, tmp_path, free=big)
    assert e["ROS_DOMAIN_ID"] == S.OFFLINE_ENV["ROS_DOMAIN_ID"]
    xml = Path(e["FASTRTPS_DEFAULT_PROFILES_FILE"])
    assert xml.parent == tmp_path and "<segment_size>67108864</segment_size>" in xml.read_text()
    assert "<address>127.0.0.1</address>" in xml.read_text()
    assert json.loads((tmp_path / S.TRANSPORT_FILE).read_text())["transport"] == "shm-64MB"
    mine = S.offline_env({"FASTRTPS_DEFAULT_PROFILES_FILE": "/x.xml"}, tmp_path, free=big)
    assert mine["FASTRTPS_DEFAULT_PROFILES_FILE"] == "/x.xml"
    assert json.loads((tmp_path / S.TRANSPORT_FILE).read_text())["transport"] == "caller"


def test_用户1205_建图编排给了域_域不动但也补传输配置(tmp_path):
    """M01:编排的环境(域 93 + localhost-only,没传输配置)半速建图只处理了 81% 的帧;
    M02 补上传输配置 98.8%。"""
    orch = {"ROS_DOMAIN_ID": "77", "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp",
            "ROS_LOCALHOST_ONLY": "1"}
    e = S.offline_env(dict(orch), tmp_path, free=lambda: S.OFFLINE_SHM_NEED)
    assert {k: e[k] for k in orch} == orch, "域、RMW、localhost-only 原样"
    assert Path(e["FASTRTPS_DEFAULT_PROFILES_FILE"]).is_file()
    assert json.loads((tmp_path / S.TRANSPORT_FILE).read_text())["domain"] == "77"


def test_用户1205_共享内存不够或不是FastDDS_照旧默认传输_写明原因(tmp_path):
    e = S.offline_env({"ROS_DOMAIN_ID": "93"}, tmp_path, free=lambda: 100 << 20)
    assert "FASTRTPS_DEFAULT_PROFILES_FILE" not in e
    note = json.loads((tmp_path / S.TRANSPORT_FILE).read_text())
    assert note["transport"] == "default" and "100 MB" in note["why"]
    z = S.offline_env({"ROS_DOMAIN_ID": "24", "RMW_IMPLEMENTATION": "rmw_zenoh_cpp"}, tmp_path,
                      free=lambda: S.OFFLINE_SHM_NEED)
    assert "FASTRTPS_DEFAULT_PROFILES_FILE" not in z
    assert "zenoh" in json.loads((tmp_path / S.TRANSPORT_FILE).read_text())["why"]


def test_用户1205_回放完补帧数_从录包元数据读(tmp_path):
    bag, out = tmp_path / "bag", tmp_path / "out"
    bag.mkdir()
    out.mkdir()
    (bag / "metadata.yaml").write_text(
        "rosbag2_bagfile_information:\n  topics_with_message_count:\n    - topic_metadata:\n"
        f"        name: {S.LIDAR_TOPIC}\n        type: sensor_msgs/msg/PointCloud2\n"
        "        serialization_format: cdr\n        offered_qos_profiles: \"x\"\n"
        "      message_count: 3591\n    - topic_metadata:\n        name: /front_lidar/imu\n"
        "      message_count: 72663\n")
    (out / "metadata.yaml").write_text("    - topic_metadata:\n        name: /lio/odom\n"
                                       "      message_count: 2947\n")
    (tmp_path / S.TRANSPORT_FILE).write_text('{"transport": "default"}')
    note = S.note_frames(tmp_path, bag, out)
    assert note["frames"] == {"lidar": 3591, "odom": 2947, "ratio": 0.8207,
                              "min_ratio": S.REPLAY_MIN_FRAME_RATIO}
    assert S.frames_verdict(note).startswith("待复核")       # 用户 12-05:不悄悄当正式基线
    assert S.frames_verdict({"frames": {"ratio": 0.998}}) == "ok"
    assert note["transport"] == "default"
