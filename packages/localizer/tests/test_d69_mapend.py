"""D69:建图终点写出 / 读回、先验失效反例。期望:失效反例**全**不给终点先验;有效先验也只是
先验(``verify_required``),提交照样要核对。参数暂定、未标定;没接生产运行路径。"""
from __future__ import annotations

import json

import pytest
from nexwar_localizer import initprior as ip
from nexwar_localizer import mapend as me

from nexwar_contract.locbridge import HUMAN_PRIOR_M

SIG = (3.0, 5.5, 8.0, 2.2, 12.0, 6.0)
END = ip.MapEnd(map_id="m", map_version="1", x=3.0, y=4.0, yaw=0.5, stamp=1000.0,
                boot_id="b1", odom_session="s1", odom=(10.0, 0.0, 0.0))
REC = me.MapEndRecord(end=END, map_digest="d" * 64, mapping_session="map-run-7",
                      last_scan_ns=1_000_000_000_123, last_scan_sig=SIG)


def _layer(alt=None, steep=False, hole=False):
    z = [[0.0] * 10 for _ in range(10)]
    if steep:
        z[4][3] = 0.4
    if hole:
        z[4][3] = None
    return ip.GroundLayer(lo=(0.0, 0.0), cell=1.0, z=tuple(tuple(r) for r in z),
                          alt=alt or {})


def _p(**kw):
    a = dict(map_ref=("m", "1"), map_digest="d" * 64, boot_id="b1", odom_session="s1",
             odom_now=(10.05, 0.0, 0.01), odom_continuous=True, lifted_since=False,
             scan_sig_now=SIG, now=2000.0, ground=_layer())
    a.update(kw)
    return me.mapend_prior_checked(a.pop("rec", REC), **a)


# ------------------------------------------------------------ 写出 / 读回


def test_写出读回_一样(tmp_path):
    me.write_mapend(tmp_path, REC)
    got, why = me.read_mapend(tmp_path)
    assert why == "" and got == REC
    assert not (tmp_path / (me.FILE_NAME + ".tmp")).exists()


def test_读回_没有_坏了_被改_截断_旧版本_都不提供(tmp_path):
    assert me.read_mapend(tmp_path) == (None, "没有建图终点记录")
    p = me.write_mapend(tmp_path, REC)
    doc = json.loads(p.read_text())
    doc["body"]["end"]["x"] = 30.0                          # 被改过:校验不对
    p.write_text(json.dumps(doc))
    assert "校验不对" in me.read_mapend(tmp_path)[1]
    p.write_text(p.read_text()[:40])                         # 截断
    assert "读不了" in me.read_mapend(tmp_path)[1]
    body = dict(REC.body(), version=1)                       # 旧版本(没有内容摘要等绑定)
    import hashlib
    p.write_text(json.dumps({"body": body,
                             "sha256": hashlib.sha256(me._canon(body)).hexdigest()}))
    assert "不认识的版本" in me.read_mapend(tmp_path)[1]


# ------------------------------------------------------------ 有效先验:仍要核对


def test_有效终点_只给小范围先验_恒要核对():
    r = _p()
    assert r.choice.kind == "mapend" and r.choice.radius_m == ip.R_MAPEND_M < HUMAN_PRIOR_M
    assert r.verify_required is True
    assert r.heights == (0.0,) and r.terrain == ""
    assert "verify_required" in me.MapEndPrior.__dataclass_fields__
    assert not any("trust" in f or "可信" in f for f in me.MapEndPrior.__dataclass_fields__)


def test_坡面路沿_只标出来_高度多个候选_不拒():
    r = _p(ground=_layer(steep=True))
    assert r.choice.kind == "mapend" and len(r.heights) == 2 and "坡面" in r.terrain


# ------------------------------------------------------------ 失效反例:全不给终点先验


@pytest.mark.parametrize("kw,kind,frag", [
    ({"rec": None}, "none", "没有建图终点"),
    ({"map_ref": ("m", "2")}, "none", "不是这张图"),
    ({"map_digest": "e" * 64}, "none", "地图内容"),
    ({"map_digest": None}, "none", "地图内容"),
    ({"now": 1000.0 + ip.MAPEND_MAX_AGE_S + 1}, "human", "太旧"),          # 过期
    ({"now": 500.0}, "human", "时间对不上"),                                 # 钟回拨 / 未来记录
    ({"boot_id": "b2"}, "human", "重启"),                                     # 断过电
    ({"odom_session": "s9"}, "human", "重置"),
    ({"odom_now": (11.0, 0.0, 0.0)}, "human", "走了"),                        # 自己走开了
    ({"odom_now": (10.0, 0.0, 1.0)}, "human", "转了"),
    ({"odom_continuous": False}, "human", "断过"),                            # 里程断档
    ({"odom_continuous": None}, "human", "拿不到"),
    ({"lifted_since": True}, "human", "抬起"),                               # 人搬动(里程看不到)
    ({"lifted_since": None}, "human", "拿不到受力"),
    ({"scan_sig_now": tuple(v * 2 for v in SIG)}, "human", "不一致"),        # 搬到别处放下
    ({"scan_sig_now": None}, "human", "没跟建图最后一帧比上"),
    ({"scan_sig_now": SIG[:3]}, "human", "没跟建图最后一帧比上"),
    ({"ground": _layer(alt={(3, 4): (3.2,)})}, "human", "多层"),             # 同 XY 不同层
])
def test_先验失效反例_全不给终点先验(kw, kind, frag):
    r = _p(**kw)
    assert r.choice.kind == kind, r.choice.why
    assert frag in r.choice.why or frag in r.terrain, (r.choice.why, r.terrain)
    assert r.verify_required is True
    if kind == "human":
        assert r.choice.radius_m == HUMAN_PRIOR_M


def test_人搬走又放回原处附近_里程没动_扫描也像_有抬起记录就不认():
    r = _p(odom_now=(10.0, 0.0, 0.0), lifted_since=True)
    assert r.choice.kind == "human"


def test_终点那格是空洞_退回邻格高度_只标出来():
    r = _p(ground=_layer(hole=True))
    assert r.choice.kind == "mapend" and r.heights == (0.0,) and "空洞" in r.terrain


def test_没有地面层的图_先验照给_标出来():
    r = _p(ground=None)
    assert r.choice.kind == "mapend" and r.heights == () and "没有地面高度层" in r.terrain
