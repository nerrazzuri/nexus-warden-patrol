"""Phase 6 P1:建图终点先验、局部地面高度、姿态初值(V0.2.1 §7.1、§7.2-3、§9.2、§9.3)。
参数都是暂定的;这里测的是接口、换算和每个失败分支。"""

import math

import numpy as np
import pytest
from nexwar_localizer import initprior as ip

from nexwar_contract.errors import ContractError
from nexwar_contract.locbridge import HUMAN_PRIOR_M

END = ip.MapEnd(map_id="m", map_version="1", x=3.0, y=4.0, yaw=0.5, stamp=1000.0,
                boot_id="b1", odom_session="s1", odom=(10.0, 0.0, 0.0))


def _prior(**kw):
    args = dict(map_ref=("m", "1"), boot_id="b1", odom_session="s1",
                odom_now=(10.05, 0.0, 0.01), scan_score=0.9, now=2000.0)
    args.update(kw)
    return ip.mapend_prior(END, **args)


def test_建图终点_三条都满足_只给小范围先验_没有可信这个选项():
    p = _prior()
    assert p.kind == "mapend" and p.radius_m == ip.R_MAPEND_M < HUMAN_PRIOR_M
    assert (p.x, p.y, p.yaw) == (3.0, 4.0, 0.5)
    assert set(ip.PriorChoice.__dataclass_fields__) == {"kind", "x", "y", "yaw", "radius_m",
                                                         "why"}, "先验没有「可信」字段"


@pytest.mark.parametrize("kw,frag", [
    ({"boot_id": "b2"}, "重启"),
    ({"boot_id": None}, "重启"),
    ({"odom_session": "s2"}, "重置"),
    ({"odom_now": None}, "拿不到当前运控里程"),
    ({"odom_now": (math.nan, 0.0, 0.0)}, "拿不到当前运控里程"),
    ({"odom_now": (10.5, 0.0, 0.0)}, "走了"),
    ({"odom_now": (10.0, 0.0, 0.5)}, "转了"),
    ({"scan_score": None}, "没跟建图最后一帧比上"),
    ({"scan_score": math.inf}, "没跟建图最后一帧比上"),
    ({"scan_score": 0.3}, "不一致"),
    ({"now": 999.0}, "太旧"),
    ({"now": 1000.0 + ip.MAPEND_MAX_AGE_S + 1}, "太旧"),
])
def test_建图终点_任一条不满足或拿不到_降为人点的(kw, frag):
    p = _prior(**kw)
    assert p.kind == "human" and p.radius_m == HUMAN_PRIOR_M and frag in p.why


def test_建图终点_图对不上或没有记录_不提供():
    assert _prior(map_ref=("m", "2")).kind == "none"
    assert ip.mapend_prior(None, map_ref=("m", "1"), boot_id="b1", odom_session="s1",
                           odom_now=(0, 0, 0), scan_score=1.0, now=0.0).kind == "none"


def test_建图终点_来自轨迹最后一个_存取往返_坏记录拒():
    e = ip.mapend_from_traj([(0, 0, 0), (3.0, 4.0, 0.5)], map_id="m", map_version="1",
                            stamp=1000.0, boot_id="b1", odom_session="s1", odom=(10, 0, 0))
    assert e == END
    assert ip.MapEnd.from_json(e.to_json()) == e
    with pytest.raises(ContractError):
        ip.mapend_from_traj([], map_id="m", map_version="1", stamp=0, boot_id="b",
                            odom_session="s", odom=(0, 0, 0))
    with pytest.raises(ContractError):
        ip.mapend_from_traj([(math.nan, 0, 0)], map_id="m", map_version="1", stamp=0,
                            boot_id="b", odom_session="s", odom=(0, 0, 0))
    with pytest.raises(ContractError):
        ip.MapEnd.from_json({"version": 1, "map_id": "m"})


def _layer():
    # 4×4,格子 1 m;(1,1) 空洞;(2,1) 是路沿(比邻格高 0.3);(1,2) 两层
    z = [[0.0, 0.0, 0.0, 0.0],
         [0.0, None, 0.3, 0.0],
         [0.0, 0.0, 0.0, 0.0],
         [None, None, None, None]]
    return ip.GroundLayer(lo=(0.0, 0.0), cell=1.0, z=tuple(tuple(r) for r in z),
                          alt={(1, 2): (3.0,)})


def test_地面高度_正常格_空洞_路沿_多层_出图_没有层():
    L = _layer()
    g = ip.ground_at(L, 0.5, 0.5)
    assert g.heights == (0.0,) and g.why == "" and g.sigma_m == ip.GROUND_SIGMA_M
    g = ip.ground_at(L, 1.5, 1.5)
    assert "空洞" in g.why and g.sigma_m == ip.GROUND_HOLE_SIGMA_M and 0.0 in g.heights
    g = ip.ground_at(L, 2.5, 1.5)
    assert "路沿" in g.why and set(g.heights) == {0.3, 0.0}
    g = ip.ground_at(L, 1.5, 2.5)
    assert "多层" in g.why and 3.0 in g.heights
    assert ip.ground_at(L, -1.0, 0.5).heights == ()
    assert ip.ground_at(None, 0.5, 0.5).why == "地图没有地面高度层"
    assert ip.ground_at(L, math.nan, 0.5).heights == ()
    L2 = ip.GroundLayer(lo=(0.0, 0.0), cell=1.0, z=((None, None), (None, None)))
    assert ip.ground_at(L2, 0.5, 0.5).heights == ()
    assert ip.GroundLayer.from_json(L.to_json()) == L


def test_地面层_从建图的_Ground_导出():
    from nexwar_localizer import grid
    t = np.array([[x, 0.0, 0.5] for x in np.arange(0.0, 5.0, 0.1)])
    pts = np.array([[x, y, 0.0] for x in np.arange(-1, 6, 0.1) for y in np.arange(-2, 2, 0.1)])
    gr = grid._Ground(t, 0.5, 1.0, pts)
    L = ip.GroundLayer.from_ground(gr)
    g = ip.ground_at(L, 2.0, 0.0)
    assert g.heights and abs(g.heights[0]) < 0.05


def test_姿态_取IMU_拿不到太旧非有限倾得离谱都退回站正了():
    assert ip.attitude((0.05, -0.02), 0.1) == ip.Attitude(0.05, -0.02, "")
    for rp, age in ((None, 0.1), ((0.0, 0.0), None), ((0.0, 0.0), 5.0),
                    ((math.nan, 0.0), 0.1), ((1.0, 0.0), 0.1)):
        a = ip.attitude(rp, age)
        assert (a.roll, a.pitch) == (0.0, 0.0) and a.why


def test_初值高度_地面加离地高_俯仰修正_没地面退回平均高度():
    g = ip.GroundAt((1.0,), ip.GROUND_SIGMA_M, "")
    h = ip.init_height(g, clearance=0.5, sensor_in_base=(0.3, 0.0), sensor_z_in_base=0.2,
                       att=ip.Attitude(0.0, 0.0, ""), mean_height=9.0)
    assert h.heights == (1.5,) and not h.fallback
    # 抬头 0.1 rad:前面的雷达抬高 sin(0.1)×0.3
    h = ip.init_height(g, clearance=0.5, sensor_in_base=(0.3, 0.0), sensor_z_in_base=0.0,
                       att=ip.Attitude(0.0, -0.1, ""), mean_height=9.0)
    assert h.heights[0] == pytest.approx(1.5 + math.sin(0.1) * 0.3)
    h = ip.init_height(ip.GroundAt((), 0.0, "出了地面层的范围"), clearance=0.5,
                       sensor_in_base=(0.3, 0.0), sensor_z_in_base=0.2,
                       att=ip.Attitude(0.0, 0.0, ""), mean_height=9.0)
    assert h.fallback and h.heights == (9.0,) and h.sigma_m == ip.GROUND_HOLE_SIGMA_M
    h = ip.init_height(g, clearance=0.5, sensor_in_base=(0.0, 0.0), sensor_z_in_base=0.2,
                       att=ip.Attitude(0.0, 0.0, "没有 IMU 姿态"), mean_height=9.0)
    assert h.sigma_m == ip.GROUND_HOLE_SIGMA_M and "IMU" in h.why
