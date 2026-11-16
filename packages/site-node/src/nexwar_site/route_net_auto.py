"""W78 自动路网(`docs/W78-自动路网-设计.md`),站点这一头:每出一个新地图版本,按建图走过的路
(``coverage.json``)+ 这一版上的巡逻轨迹(``pose_track``)生成路网,存成 ``updated_by = "auto"``;
自动生成的随新轨迹每天最多更新一次;人改过(网页上保存过)就不再自动动。

存进去以后照 W48 下发:机器人报的修订号旧了,调度每拍补发(``Dispatcher.sync_route_nets``)。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nexwar_contract.maps import COVERAGE, parse_coverage
from nexwar_contract.routenet import RouteNet
from nexwar_contract.zones import Zone, point_in_polygon
from nexwar_site.route_nets import RouteNets, _edge_hits

log = logging.getLogger("nexwar.site.route_net_auto")

#: 登记满这么久才自动生成(毫秒):编辑另存出来的新版本先抄原版人改过的路网。
SETTLE_MS = 30_000
#: 自动生成的路网按新轨迹更新:新轨迹点至少这么多、离上次至少这么久(毫秒)。
REFRESH_MIN_POINTS = 200
REFRESH_EVERY_MS = 24 * 3600 * 1000
#: 轨迹断开:相邻两点隔得比这远(米)或比这久(毫秒)就当两条。
TRACK_GAP_M = 3.0
TRACK_GAP_MS = 30_000
#: 一次最多读多少个轨迹点(30 天、每米一点,够用)。
MAX_TRACK_POINTS = 200_000
AUTO = "auto"


def is_auto(updated_by: str | None) -> bool:
    """这份路网是不是自动生成的(定时生成的是 ``auto``,网页上点「重新生成」的是 ``auto:<人>``)。"""
    return bool(updated_by) and (updated_by == AUTO or updated_by.startswith(AUTO + ":"))


class RouteNetAuto:
    def __init__(self, db: Any, maps: Any, nets: RouteNets, *, now_ms: Callable[[], int],
                 zones: Any = None) -> None:
        self.db, self.maps, self.nets, self.zones = db, maps, nets, zones
        self._now = now_ms
        #: 这次开机以来试过的版本(没有走过的路、栅格读不了的不反复算)
        self._tried: set[tuple[str, str]] = set()

    # ------------------------------------------------------------ 输入

    def _dir(self, map_id: str, version: str) -> Path:
        return Path(self.maps.root) / map_id / version

    def tracks(self, map_id: str, version: str) -> list[list[tuple[float, float]]]:
        """建图那一趟 + 这一版上每台机器人走过的轨迹(按时间连,断开处分成几条)。"""
        out: list[list[tuple[float, float]]] = []
        cov = self._dir(map_id, version) / COVERAGE
        if cov.is_file():
            try:
                path = parse_coverage(json.loads(cov.read_text("utf-8"))).points
                if len(path) >= 2:
                    out.append([(float(x), float(y)) for x, y in path])
            except (ValueError, OSError) as exc:
                log.warning("%s:%s 的 coverage.json 读不了:%s", map_id, version, exc)
        rows = self.db.query(
            "SELECT robot_id, stamp_ms, x, y FROM pose_track WHERE map_id=? AND map_version=? "
            "ORDER BY robot_id, stamp_ms LIMIT ?", (map_id, version, MAX_TRACK_POINTS))
        cur: list[tuple[float, float]] = []
        last: tuple[str, int, float, float] | None = None
        for r in rows:
            rid, t, x, y = r["robot_id"], int(r["stamp_ms"]), float(r["x"]), float(r["y"])
            if last is not None and (rid != last[0] or t - last[1] > TRACK_GAP_MS
                                     or ((x - last[2]) ** 2 + (y - last[3]) ** 2) ** 0.5
                                     > TRACK_GAP_M):
                if len(cur) >= 2:
                    out.append(cur)
                cur = []
            cur.append((x, y))
            last = (rid, t, x, y)
        if len(cur) >= 2:
            out.append(cur)
        return out

    def _keep_out(self, map_id: str, version: str) -> tuple[Zone, ...]:
        if self.zones is None:
            return ()
        try:
            return tuple(z for z in self.zones.effective(map_id, version).zones if z.keep_out)
        except Exception:  # 读不到禁行区就当没有,存的时候 put 还会核
            log.warning("%s:%s 的禁行区读不了", map_id, version, exc_info=True)
            return ()

    # ------------------------------------------------------------ 生成

    def make(self, map_id: str, version: str) -> RouteNet | None:
        """按这一版的栅格 + 走过的路生成(不存);没有走过的路 → None。"""
        from nexwar_contract.planning.costmap import load_floor, polygon_mask
        from nexwar_contract.routenet_gen import generate
        tracks = self.tracks(map_id, version)
        if not tracks:
            return None
        free, res, origin = load_floor(self._dir(map_id, version))
        # 禁行区当墙:路网离它也要够远(车身不进禁行区)
        ko = self._keep_out(map_id, version)
        for z in ko:
            free &= ~polygon_mask(z.polygon, free.shape, res, origin)
        net = generate(free, res, origin, tracks, map_id=map_id, map_version=version)
        if not net.nodes:
            return None
        # 兜底:还碰禁行区的点、线去掉(人画的路网是拒,自动生成的直接让开)
        if ko:
            bad = {n.id for n in net.nodes if any(point_in_polygon(n.x, n.y, z.polygon)
                                                  for z in ko)}
            by = {n.id: n for n in net.nodes}
            edges = tuple((a, b) for a, b in net.edges if a not in bad and b not in bad
                          and not any(_edge_hits((by[a].x, by[a].y), (by[b].x, by[b].y),
                                                 z.polygon) for z in ko))
            used = {i for e in edges for i in e}
            net = RouteNet(map_id, version, 0, tuple(n for n in net.nodes if n.id in used),
                           edges)
        return net if net.nodes else None

    def _store(self, net: RouteNet, *, base: int, by: str) -> RouteNet:
        w = net.to_wire()
        return self.nets.put(net.map_id, net.map_version,
                             {"nodes": w["nodes"], "edges": w["edges"], "base_revision": base},
                             by=by, keep_out=self._keep_out(net.map_id, net.map_version))

    def regenerate(self, map_id: str, version: str, *, base_revision: int, by: str) -> RouteNet:
        """网页「按走过的路重新生成」:覆盖现在这份(别人刚改过 → ``RouteNetConflict``);
        没有走过的路 → ``RouteNetError``。"""
        from nexwar_site.route_nets import RouteNetError
        net = self.make(map_id, version)
        if net is None:
            raise RouteNetError("这一版地图上没有走过的路(建图轨迹、巡逻轨迹都没有),生成不了")
        return self._store(net, base=base_revision, by=f"{AUTO}:{by}")

    # ------------------------------------------------------------ 每拍

    def tick(self) -> list[RouteNet]:
        """新版本(登记满 :data:`SETTLE_MS`、还没有路网)生成一份;自动生成的按新轨迹更新。
        一拍最多做一份(生成要算一会儿,不压住别的)。返回这一拍存下的。"""
        now = self._now()
        rows = self.db.query("SELECT map_id, version, created_ms FROM maps "
                             "ORDER BY created_ms DESC")
        for r in rows:
            key = (r["map_id"], r["version"])
            if key in self._tried or now - int(r["created_ms"] or 0) < SETTLE_MS:
                continue
            meta = self.nets.meta(*key)
            if meta is not None and meta["revision"] > 0:
                if not is_auto(meta["updated_by"]) \
                        or now - int(meta["updated_ms"] or 0) < REFRESH_EVERY_MS:
                    continue
                n = self.db.query("SELECT COUNT(*) AS n FROM pose_track WHERE map_id=? AND "
                                  "map_version=? AND stamp_ms>?",
                                  (key[0], key[1], int(meta["updated_ms"] or 0)))[0]["n"]
                if n < REFRESH_MIN_POINTS:
                    continue
                base = int(meta["revision"])
            else:
                base = 0
            self._tried.add(key)
            try:
                net = self.make(*key)
                if net is None:
                    log.info("%s:%s 没有走过的路,不生成路网", *key)
                    continue
                saved = self._store(net, base=base, by=AUTO)
            except Exception:  # 一版生成不了不挡别的版本
                log.warning("%s:%s 自动生成路网没成", *key, exc_info=True)
                continue
            self._tried.discard(key)                    # 自动的以后还能按新轨迹更新
            log.info("%s:%s 自动生成路网第 %d 版:%d 个点、%d 条线、%.0f m", key[0], key[1],
                     saved.revision, len(saved.nodes), len(saved.edges), saved.length_m())
            return [saved]
        return []
