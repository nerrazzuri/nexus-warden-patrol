"""D59 三维几何接口(隔离原型):状态语义、派生量、作废 / 过期、研究数据适配、调试输出、不接生产。"""
from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest

from nexwar_agent import geom3d as G


def _frame(state, height, *, session=3, map_ref=("m", "1"), stamp=10.0, res=0.05, ttl=1.0):
    state = np.asarray(state, np.uint8)
    h = np.asarray(height, np.float32)
    return G.GeomFrame(frame_id="odom", stamp_s=stamp, map_ref=map_ref, loc_session=session,
                       res_m=res, origin_xy=(0.0, 0.0), state=state, height=h,
                       upper=np.full(state.shape, 0.3, np.float32), ttl_s=ttl)


def _flat(n=10, z=0.0):
    return _frame(np.full((n, n), G.OBSERVED), np.full((n, n), z))


# ------------------------------------------------------------ 校验、状态语义


def test_校验_形状_状态值_已观测要有高度():
    with pytest.raises(ValueError):
        _frame(np.zeros((3, 3)), np.zeros((3, 4)))
    with pytest.raises(ValueError):
        _frame(np.full((3, 3), 5), np.zeros((3, 3)))
    with pytest.raises(ValueError):
        _frame(np.full((3, 3), G.OBSERVED), np.full((3, 3), np.nan))
    with pytest.raises(ValueError):
        _frame(np.zeros((3, 3)), np.zeros((3, 3)), res=0.0)


def test_状态_没观测_只有上界_高度一律NaN_上界只在UB格():
    st = np.array([[G.UNOBSERVED, G.UPPER_BOUND], [G.OBSERVED, G.OBSERVED]])
    f = _frame(st, [[1.0, 2.0], [0.1, 0.1]])
    assert np.isnan(f.height[0, 0]) and np.isnan(f.height[0, 1])
    assert f.height[1, 0] == pytest.approx(0.1)
    assert np.isnan(f.upper[0, 0]) and np.isnan(f.upper[1, 0])
    assert f.upper[0, 1] == pytest.approx(0.3)
    for a in (f.step_m, f.slope_deg, f.rough_m):
        assert np.isnan(a[0, 0]) and np.isnan(a[0, 1])
    assert f.confidence[0, 0] == 0 and f.confidence[0, 1] == 0


@pytest.mark.parametrize("s", [G.UNOBSERVED, G.UPPER_BOUND])
def test_不确定和没观测_永远不算能走_也不算不能走(s):
    st = np.full((10, 10), G.OBSERVED)
    st[5, 5] = s
    f = _frame(st, np.zeros((10, 10)))
    assert G.traversable(f, 5 * 0.05 + 0.01, 5 * 0.05 + 0.01) is None
    assert G.traversable(f, -1.0, 0.0) is None, "出界 = 不知道"


# ------------------------------------------------------------ 派生量


def test_派生_平地能走_0点15台阶的边上落差够大_不能走():
    f = _flat()
    assert G.traversable(f, 0.22, 0.22) is True
    h = np.zeros((10, 10))
    h[5:, :] = 0.15
    f = _frame(np.full((10, 10), G.OBSERVED), h)
    assert f.step_m[4, 3] == pytest.approx(0.15, abs=1e-5) and f.step_m[1, 1] == pytest.approx(0)
    assert G.traversable(f, 4 * 0.05 + 0.01, 3 * 0.05 + 0.01) is False
    assert G.traversable(f, 1 * 0.05 + 0.01, 1 * 0.05 + 0.01) is True


def test_派生_邻格没观测不算进去_置信度是已观测比例():
    st = np.full((5, 5), G.OBSERVED)
    st[2, 3] = G.UNOBSERVED
    h = np.zeros((5, 5))
    h[2, 3] = 9.0                                      # 没观测的格子里有垃圾值:不许影响
    f = _frame(st, h)
    assert f.step_m[2, 2] == pytest.approx(0) and f.confidence[2, 2] == pytest.approx(8 / 9)
    assert f.confidence[0, 0] == pytest.approx(4 / 9), "边角邻格少"


# ------------------------------------------------------------ 作废、过期


def test_重定位_会话变了整帧作废_旧会话的帧不收():
    s = G.GeomStore()
    s.set_localization(3, ("m", "1"))
    assert s.put(_flat()) and s.get(10.5) is not None
    s.set_localization(4, ("m", "1"))
    assert s.get(10.5) is None and s.dropped["invalidated"] == 1
    assert not s.put(_flat()), "旧会话(3)算的帧不收"
    assert s.put(_frame(np.full((3, 3), G.OBSERVED), np.zeros((3, 3)), session=4, stamp=11.0))


def test_换图_作废_别的图的帧不收():
    s = G.GeomStore()
    s.set_localization(3, ("m", "1"))
    s.put(_flat())
    s.set_localization(3, ("m", "2"))
    assert s.get(10.2) is None and not s.put(_flat())


def test_过期不给_旧帧不顶新帧_钟往回跳不给():
    s = G.GeomStore()
    s.set_localization(3, ("m", "1"))
    s.put(_flat())
    assert s.get(10.9) is not None and s.get(11.2) is None
    assert not s.put(_frame(np.full((3, 3), G.OBSERVED), np.zeros((3, 3)), stamp=9.0))
    assert s.get(9.0) is None


def test_没有定位会话_什么都不收():
    s = G.GeomStore()
    assert not s.put(_flat())


# ------------------------------------------------------------ 研究数据(E04)适配、调试输出


def _fake_npz(tmp_path: Path) -> Path:
    n = 20
    valid = np.zeros((n, n), bool)
    valid[:, :10] = True
    ub = np.zeros((n, n), bool)
    ub[:, 10:12] = True
    elev = np.zeros((n, n), np.float32)
    elev[10:, :10] = 0.2
    elev[:, 10:12] = 0.5
    p = tmp_path / "review_A.npz"
    np.savez_compressed(p, t_0=np.float64(100.0), emc_valid_0=valid, emc_ub_0=ub, emc_elev_0=elev,
                        emc_trav_0=np.ones((n, n), np.float32),
                        emc_xy0_0=np.array([1.0, 2.0, 0.04]),
                        t_1=np.float64(100.1), emc_valid_1=valid, emc_ub_1=ub, emc_elev_1=elev,
                        emc_trav_1=np.ones((n, n), np.float32),
                        emc_xy0_1=np.array([1.0, 2.0, 0.04]))
    return p


def test_研究数据_状态按上游读_CNN不读_原点按中心换算(tmp_path):
    d = np.load(_fake_npz(tmp_path))
    f = G.from_emc_review(d, 0)
    assert f.proxy and "E04" in f.source and f.frame_id == "world"
    assert f.res_m == pytest.approx(0.04) and f.origin_xy == pytest.approx((1.0 - 0.4, 2.0 - 0.4))
    assert (f.state[:, :10] == G.OBSERVED).all() and (f.state[:, 10:12] == G.UPPER_BOUND).all()
    assert (f.state[:, 12:] == G.UNOBSERVED).all()
    assert np.isnan(f.height[0, 11]) and f.upper[0, 11] == pytest.approx(0.5)
    assert f.step_m[9, 5] == pytest.approx(0.2, abs=1e-5)


def test_调试输出_每帧一行摘要加一张图(tmp_path):
    out = tmp_path / "o"
    assert G.main([str(_fake_npz(tmp_path)), str(out), "--every", "1"]) == 0
    rows = (out / "geom3d.jsonl").read_text().splitlines()
    assert len(rows) == 2
    import json
    r = json.loads(rows[0])
    assert r["share"]["observed"] == pytest.approx(0.5)
    assert r["share"]["upper_bound"] == pytest.approx(0.1)
    assert r["p95"]["step_m"] == pytest.approx(0.2, abs=1e-3) and r["proxy"] is True
    img = (out / "frame_0000.pgm").read_bytes()
    assert img.startswith(b"P5 20 20 255\n") and len(img) == len(b"P5 20 20 255\n") + 400


# ------------------------------------------------------------ 不接生产


def test_隔离_生产代码不引用_模块不引用守卫和许可():
    src = Path(G.__file__).parent
    users = [p.name for p in src.rglob("*.py")
             if p.name != "geom3d.py" and "geom3d" in p.read_text(encoding="utf-8")]
    assert users == [], users
    tree = ast.parse(Path(G.__file__).read_text(encoding="utf-8"))
    mods = {getattr(n, "module", None) or n.names[0].name
            for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert not any(m and m.startswith("nexwar_") for m in mods), mods


def test_不确定永远不清障_接口里没有判空的函数():
    names = {n for n in dir(G) if not n.startswith("_")}
    assert not any(k in n.lower() for n in names for k in ("clear", "free", "authorize", "permit"))
