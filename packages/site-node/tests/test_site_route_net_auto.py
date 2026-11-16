"""W78 自动路网,站点这一头:新版本自动生成、按新轨迹更新、人改过不动、禁行区让开、接口重新生成。"""

from __future__ import annotations

import json

import pytest

from nexwar_contract.zones import Zone
from nexwar_site.db import SiteDB
from nexwar_site.maps import MapCatalog
from nexwar_site.route_net_auto import REFRESH_EVERY_MS, SETTLE_MS, RouteNetAuto, is_auto
from nexwar_site.route_nets import RouteNetConflict, RouteNetError, RouteNets

RES = 0.05


def _floor(d, *, with_coverage=True):
    """12 × 4 m 场地,中间一条 1.2 m 宽、10 m 长的走廊(y ∈ [1, 2.2]、x ∈ [1, 11])。"""
    w, h = round(12 / RES), round(4 / RES)
    rows = []
    for r in range(h):                      # PGM 第一行是最上面
        y = (h - 1 - r + 0.5) * RES
        rows.append(bytes(254 if (1.0 <= y <= 2.2 and 1.0 <= (c + 0.5) * RES <= 11.0) else 0
                          for c in range(w)))
    d.mkdir(parents=True, exist_ok=True)
    (d / "floor.pgm").write_bytes(f"P5\n{w} {h}\n255\n".encode() + b"".join(rows))
    (d / "floor.yaml").write_text("image: floor.pgm\nresolution: 0.05\norigin: [0.0, 0.0, 0.0]\n"
                                  "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n")
    if with_coverage:
        path = [[1.5 + 0.5 * i, 1.4] for i in range(19)]
        (d / "coverage.json").write_text(json.dumps({"version": 1, "step_m": 0.5, "path": path}))


class 台:
    def __init__(self, tmp_path, zones=None):
        self.t = 1_000_000
        self.db = SiteDB(tmp_path / "s.db")
        self.maps = MapCatalog(tmp_path / "home", self.db, now_ms=lambda: self.t)
        self.nets = RouteNets(self.db, now_ms=lambda: self.t)
        self.auto = RouteNetAuto(self.db, self.maps, self.nets, now_ms=lambda: self.t, zones=zones)
        self.tmp = tmp_path

    def 登记(self, ver, **kw):
        src = self.tmp / f"src-{ver}"
        _floor(src, **kw)
        self.maps.import_dir(src, map_id="m", version=ver)

    def 轨迹(self, ver, n, t0, y=1.6):
        with self.db.tx() as c:
            for i in range(n):
                c.execute("INSERT INTO pose_track(robot_id, stamp_ms, map_id, map_version, x, y) "
                          "VALUES (?,?,?,?,?,?)",
                          ("A", t0 + i * 1000, "m", ver, 1.5 + (i % 19) * 0.5, y))


def test_新版本_登记满30秒才生成_存成auto_走在中间(tmp_path):
    s = 台(tmp_path)
    s.登记("1")
    assert s.auto.tick() == []                     # 刚登记:先让编辑另存抄原版
    s.t += SETTLE_MS
    got = s.auto.tick()
    assert len(got) == 1 and got[0].revision == 1 and got[0].nodes
    meta = s.nets.meta("m", "1")
    assert meta["updated_by"] == "auto" and is_auto(meta["updated_by"])
    assert all(abs(n.y - 1.6) < 0.12 for n in got[0].nodes), "挪到走廊中间(建图偏 0.2 m 走的)"
    assert s.auto.tick() == []                     # 生成过了不再生成


def test_没有走过的路_不生成_也不反复算(tmp_path):
    s = 台(tmp_path)
    s.登记("1", with_coverage=False)
    s.t += SETTLE_MS
    assert s.auto.tick() == [] and s.nets.meta("m", "1") is None
    assert ("m", "1") in s.auto._tried


def test_只有巡逻轨迹_也能生成(tmp_path):
    s = 台(tmp_path)
    s.登记("1", with_coverage=False)
    s.轨迹("1", 19, 0)
    s.t += SETTLE_MS
    got = s.auto.tick()
    assert got and got[0].nodes


def test_自动的_新轨迹够多_过了一天_更新(tmp_path):
    s = 台(tmp_path)
    s.登记("1")
    s.t += SETTLE_MS
    first = s.auto.tick()[0]
    s.轨迹("1", 250, s.t + 1)
    s.t += 3600_000
    assert s.auto.tick() == [], "不到一天不更新"
    s.t += REFRESH_EVERY_MS
    got = s.auto.tick()
    assert got and got[0].revision == first.revision + 1


def test_人改过的_不自动更新(tmp_path):
    s = 台(tmp_path)
    s.登记("1")
    s.t += SETTLE_MS
    first = s.auto.tick()[0]
    w = first.to_wire()
    s.nets.put("m", "1", {"nodes": w["nodes"], "edges": w["edges"], "base_revision": 1},
               by="olga")
    s.轨迹("1", 250, s.t + 1)
    s.t += 2 * REFRESH_EVERY_MS
    assert s.auto.tick() == [] and s.nets.meta("m", "1")["updated_by"] == "olga"


def test_禁行区里的让开_不报错(tmp_path):
    pond = Zone("pond", "nogo", ((5.5, 0.0), (6.5, 0.0), (6.5, 4.0), (5.5, 4.0)), "池子")

    class Zs:
        def effective(self, map_id, version):
            return type("E", (), {"zones": (pond,)})()

    s = 台(tmp_path, zones=Zs())
    s.登记("1")
    s.t += SETTLE_MS
    net = s.auto.tick()[0]
    assert net.nodes and not any(5.5 - 0.39 < n.x < 6.5 + 0.39 for n in net.nodes)
    by = {n.id: n for n in net.nodes}
    assert not any(min(by[a].x, by[b].x) < 6.0 < max(by[a].x, by[b].x) for a, b in net.edges)


def test_重新生成_要base_revision_别人改过拒_没走过的路拒(tmp_path):
    s = 台(tmp_path)
    s.登记("1")
    s.登记("2", with_coverage=False)
    net = s.auto.regenerate("m", "1", base_revision=0, by="olga")
    assert net.revision == 1 and s.nets.meta("m", "1")["updated_by"] == "auto:olga"
    with pytest.raises(RouteNetConflict):
        s.auto.regenerate("m", "1", base_revision=0, by="olga")
    with pytest.raises(RouteNetError):
        s.auto.regenerate("m", "2", base_revision=0, by="olga")
