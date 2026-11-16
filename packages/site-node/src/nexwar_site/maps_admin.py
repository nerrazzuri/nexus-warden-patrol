"""地图管理页的后端(管理员):每张图、每个版本是什么、哪几只狗在用、发布 / 回退 / 删除 / 对比。

不动 ``MapCatalog`` 的登记规矩(同一个地图号 + 版本只登记一次);这里只在它上面加管理动作。

**每只狗的换图状态不另存表**,从命令账和事件里推(站点库结构不动):

- ``pending``:发过 ``map_activate``、狗收下了、还没有 ``map_activated`` / ``map_activate_failed``,
  而且没超过 :data:`PENDING_MAX_MS`;
- ``confirmed``:狗发了 ``map_activated``。新代理的事件带 ``confirmed``:``localizer`` = 定位器
  确认收下了新图的先验(R5);``load`` = 这只狗没有定位器,载入成功就算;没有这个字段的是老代理
  (在定位器确认**之前**就报成功),界面标「老代理,没等定位器确认」;
- ``failed``:狗拒收命令(回执不是 accepted),或者发了 ``map_activate_failed``(原因随事件;定位器不收
  的,狗已经退回原来那张);
- ``timeout``:收下了但过了 :data:`PENDING_MAX_MS` 还没动静(狗重启过?),不算成功。

回退 = 让狗换回它上一张。狗新代理的能力 ``running_config.previous`` 说本地留着上一张(不用重新下载);
老代理没有这项,就按命令账里它上一次成功换过的那一版(狗那头可能要重新下载,界面写明)。
"""

from __future__ import annotations

import json
import logging
import shutil
from typing import Any

from nexwar_contract.errors import ContractError
from nexwar_contract.maps import MapRef, check_name, prior_missing
from nexwar_site.map_wizard import read_quality
from nexwar_site.maps import DRAFT_SOURCE, link_or_copy

log = logging.getLogger(__name__)

#: 狗收下换图命令之后多久还没有结果,当作没成(毫秒)。下载大先验可以很久,所以放得宽。
PENDING_MAX_MS = 40 * 60_000
#: 对比结果缓存几份。
DIFF_CACHE = 4



def edit_summary(stats: dict, *, only_layers: bool = False) -> str:
    """地图编辑另存时的说明:只写改了的(易用性 r7:以前写「画了 0.0 平方米障碍」)。"""
    parts = [] if only_layers else [
        *([f"擦了 {stats['erased_m2']} 平方米"] if stats.get("erased_m2") else []),
        *([f"画了 {stats['obstacle_m2']} 平方米障碍"] if stats.get("obstacle_m2") else []),
    ]
    return "、".join(parts) or "只改了禁行区、显示"

class AdminError(ValueError):
    """管理动作做不了。``status`` 是给 HTTP 的状态码,``text`` 给人看;``extra`` 跟着回给客户端
    (``reason`` 是给程序看的原因代码)。"""

    def __init__(self, status: int, text: str, **extra: Any) -> None:
        super().__init__(text)
        self.status, self.text, self.extra = status, text, extra


class MapAdmin:
    def __init__(self, site: Any) -> None:
        self.site = site
        self._diffs: dict[tuple, Any] = {}

    # ------------------------------------------------------------ 取用

    @property
    def cat(self) -> Any:
        if self.site.maps is None:
            raise AdminError(404, "此站点未启用地图目录")
        return self.site.maps

    @property
    def db(self) -> Any:
        return self.site.dispatcher.db

    def _now(self) -> int:
        return self.site.dispatcher._now()

    def robot_ids(self) -> list[str]:
        reg = self.site.dispatcher.registry
        return [r.robot_id for r in reg.list() if not r.revoked]

    # ------------------------------------------ 每只狗的换图状态(从命令账和事件推)

    def activations(self, robot_id: str, limit: int = 12) -> list[dict[str, Any]]:
        """这只狗最近的换图,新的在前:``{map_id, version, state, at_ms, by, task_id, reason,
        confirmed}``。"""
        rows = self.db.query(
            "SELECT task_id, payload, issued_by, issued_at, ack_result, ack_reason FROM commands "
            "WHERE robot_id=? AND kind='map_activate' ORDER BY issued_at DESC, rowid DESC LIMIT ?",
            (robot_id, limit))
        if not rows:
            return []
        done: dict[str, dict[str, Any]] = {}
        for e in self.db.query(
                "SELECT kind, data FROM events WHERE robot_id=? AND kind IN "
                "('map_activated', 'map_activate_failed') ORDER BY stamp DESC, seq DESC LIMIT 200",
                (robot_id,)):
            try:
                d = json.loads(e["data"])
            except (TypeError, ValueError):
                continue
            tid = d.get("task_id") if isinstance(d, dict) else None
            if isinstance(tid, str) and tid not in done:
                done[tid] = {"kind": e["kind"], "data": d}
        now = self._now()
        out = []
        for r in rows:
            try:
                p = json.loads(r["payload"])
                map_id, version = str(p.get("map_id")), str(p.get("version"))
            except (TypeError, ValueError, AttributeError):
                continue
            item: dict[str, Any] = {"map_id": map_id, "version": version, "at_ms": r["issued_at"],
                                    "by": r["issued_by"], "task_id": r["task_id"], "reason": "",
                                    "confirmed": None}
            ev = done.get(r["task_id"])
            if r["ack_result"] not in (None, "", "accepted", "duplicate"):
                item["state"], item["reason"] = "failed", str(r["ack_reason"] or r["ack_result"])
            elif ev is not None and ev["kind"] == "map_activated":
                item["state"] = "confirmed"
                item["confirmed"] = ev["data"].get("confirmed") or "legacy"
            elif ev is not None:
                item["state"] = "failed"
                item["reason"] = str(ev["data"].get("reason", ""))[:300]
            elif now - r["issued_at"] > PENDING_MAX_MS:
                item["state"] = "timeout"
            else:
                item["state"] = "pending"
            out.append(item)
        return out

    def _loaded(self, robot_id: str) -> tuple[str, str] | None:
        """狗**现在**加载的版本(它自己报的):先看 ``running_config``,再看 ``patrol`` 的地图字段。"""
        c = self.site.dispatcher.clients.get(robot_id)
        caps = c.capabilities if c is not None else None
        if caps is None:
            return None
        rc = caps.tasks.get("running_config")
        if isinstance(rc, dict) and isinstance(rc.get("map_id"), str) \
                and isinstance(rc.get("map_version"), str):
            return rc["map_id"], rc["map_version"]
        return self.site.dispatcher._loaded(c)

    def _in_use(self) -> dict[tuple[str, str], list[str]]:
        """每一版有哪几只狗在用:狗报的;狗还没报过能力的(站点刚起来)按它最近一次**成功**的换图算
        (宁可多算 —— 这里决定能不能删)。"""
        out: dict[tuple[str, str], list[str]] = {}
        for rid in self.robot_ids():
            cur = self._loaded(rid)
            if cur is None:
                c = self.site.dispatcher.clients.get(rid)
                if c is None or c.capabilities is None:
                    done = [a for a in self.activations(rid) if a["state"] == "confirmed"]
                    if done:
                        cur = (done[0]["map_id"], done[0]["version"])
            if cur is not None:
                out.setdefault(cur, []).append(rid)
        return out

    def _pending_targets(self) -> set[tuple[str, str]]:
        out = set()
        for rid in self.robot_ids():
            for a in self.activations(rid, 3):
                if a["state"] == "pending":
                    out.add((a["map_id"], a["version"]))
        return out

    # ------------------------------------------------------------ 总览

    def overview(self) -> dict[str, Any]:
        cat = self.cat
        in_use = self._in_use()
        previous_on: dict[tuple[str, str], list[str]] = {}
        robots = []
        d = self.site.dispatcher
        for rid in self.robot_ids():
            c = d.clients.get(rid)
            run = d.running_view(c)
            cur = self._loaded(rid)
            acts = self.activations(rid, 5)
            if acts and acts[0]["state"] == "pending":
                # W71:等机器人换的时候带上下载进度(站点发了多少字节)
                acts[0] = {**acts[0], "download": cat.download_progress(
                    rid, acts[0]["map_id"], acts[0]["version"])}
            target = self.rollback_target(rid)
            if target is not None:
                previous_on.setdefault((target["map_id"], target["version"]), []).append(rid)
            robots.append({
                "robot_id": rid,
                "online": bool(c is not None and c.status is not None and c.status.online
                               and d._fresh(c)),
                "can_activate": bool(c is not None and c.capabilities is not None
                                     and "map_activate" in c.capabilities.tasks),
                "loaded": None if cur is None else {"map_id": cur[0], "version": cur[1]},
                "running": run,
                "activation": acts[0] if acts else None,
                "history": acts,
                "rollback": target,
            })
        maps: dict[str, list[dict[str, Any]]] = {}
        for m in cat.list():                     # 新的在前
            maps.setdefault(m["map_id"], []).append(m)
        out_maps = []
        for map_id, vs in maps.items():
            versions = []
            for i, m in enumerate(vs):
                key = (map_id, m["version"])
                zs = self.site.zones.current(*key) if self.site.zones is not None else None
                confirmed = (self.site.zones.confirmed_current(*key)
                             if self.site.zones is not None else None)
                versions.append({
                    "version": m["version"], "created_ms": m["created_ms"], "source": m["source"],
                    "note": m.get("note") or "",
                    "size_bytes": sum(int(f.get("size", 0)) for f in m["files"]),
                    # P1-87:登记了、盘上却没有的文件(空 = 齐全)
                    "missing": m.get("missing", []),
                    "latest": i == 0, "build": cat.build_info(map_id, m["version"]),
                    # 11-10:编辑草稿(只在站点上、不能下发)、最初从哪一版编辑来的
                    "draft": str(m["source"]).startswith(DRAFT_SOURCE),
                    "draft_of": cat.draft_of(map_id, m["version"]),
                    "quality": read_quality(cat, map_id, m["version"]),
                    "counts": {"zones": len(zs.zones) if zs else 0,
                               "nogo": len(zs.nogo()) if zs else 0,
                               "slow": len(zs.slow()) if zs else 0,
                               "zones_rev": zs.revision if zs else 0,
                               "zones_confirmed": confirmed,
                               "standby": self._count("standby_points", "map_version", key),
                               "intercepts": self._count("intercepts", "map_version", key)},
                    "loaded_on": in_use.get(key, []),
                    "previous_on": previous_on.get(key, []),
                    "thumbnail": f"/api/maps/{_q(map_id)}/{_q(m['version'])}/preview.png",
                    "has_raster": any(f["name"] == "floor.yaml" for f in m["files"]),
                    # 11-05 现场第 10 条:缺定位文件的老图发不到带定位器的机器人(空串 = 齐了)
                    "unusable": prior_missing(f["name"] for f in m["files"])})
            out_maps.append({"map_id": map_id, "versions": versions})
        return {"maps": out_maps, "robots": robots, "now_ms": self._now()}

    def _count(self, table: str, ver_col: str, key: tuple[str, str]) -> int:
        rows = self.db.query(f"SELECT COUNT(*) AS n FROM {table} WHERE map_id=? AND {ver_col}=?",
                             key)
        return int(rows[0]["n"])

    # ------------------------------------------------------------ 备注

    def set_note(self, map_id: str, version: str, note: Any) -> str:
        if not isinstance(note, str):
            raise AdminError(400, "note 要是字符串")
        from nexwar_site.maps import MapError
        try:
            return self.cat.set_note(*self._names(map_id, version), note)
        except MapError as exc:
            raise AdminError(404, str(exc)) from exc

    @staticmethod
    def _names(map_id: str, version: str) -> tuple[str, str]:
        try:
            return check_name(map_id, "地图号"), check_name(version, "版本")
        except ContractError as exc:
            raise AdminError(400, str(exc)) from exc

    # ------------------------------------------------------------ 发布 / 回退

    def ref(self, map_id: str, version: str) -> MapRef:
        from nexwar_site.maps import MapError
        try:
            return self.cat.get(*self._names(map_id, version))
        except MapError as exc:
            raise AdminError(404, str(exc)) from exc

    def rollback_target(self, robot_id: str) -> dict[str, Any] | None:
        """这只狗回退能回到哪一版:``{map_id, version, local}``。``local`` = 狗说它本地留着(不用重新
        下载);不然是命令账里它上一次成功换过的另一版(可能要重新下载);站点目录里已经没有的版本不算。"""
        cat = self.cat
        cur = self._loaded(robot_id)
        c = self.site.dispatcher.clients.get(robot_id)
        caps = c.capabilities if c is not None else None
        rc = caps.tasks.get("running_config") if caps is not None else None
        prev = rc.get("previous") if isinstance(rc, dict) else None
        if isinstance(prev, list) and len(prev) == 2 and all(isinstance(x, str) for x in prev) \
                and self._known(cat, *prev):
            return {"map_id": prev[0], "version": prev[1], "local": True}
        for a in self.activations(robot_id, 12):
            if a["state"] == "confirmed" and (a["map_id"], a["version"]) != cur \
                    and self._known(cat, a["map_id"], a["version"]):
                return {"map_id": a["map_id"], "version": a["version"], "local": False}
        return None

    @staticmethod
    def _known(cat: Any, map_id: str, version: str) -> bool:
        try:
            cat.get(map_id, version)
            return True
        except Exception:  # noqa: BLE001 —— MapError / ContractError:站点没有这一版
            return False

    async def send_all(self, jobs: list[tuple[str, dict[str, Any]]], *, issued_by: str
                       ) -> list[dict[str, Any]]:
        """把已经备好的 ``map_activate`` 命令一起发出去(每只狗一条),每只狗一个结果。运行在站点的
        事件循环里。狗收下 = ``pending``(后台下载、载入、等定位器;结果看总览里的换图状态)。"""
        import asyncio

        from nexwar_contract.dispatch import DispatchTimeout
        from nexwar_site.dispatcher import DispatchRefused, Unsupported
        d = self.site.dispatcher

        async def one(rid: str, payload: dict[str, Any]) -> dict[str, Any]:
            try:
                r = await d.map_command(rid, "map_activate", payload, issued_by=issued_by)
            except (DispatchRefused, Unsupported) as exc:
                return {"robot_id": rid, "ok": False, "state": "refused", "reason": str(exc)}
            except (DispatchTimeout, TimeoutError) as exc:
                return {"robot_id": rid, "ok": False, "state": "refused",
                        "reason": f"等机器人的回执超时: {exc}"}
            ack = r.get("ack", {}) if isinstance(r, dict) else {}
            ok = ack.get("result") in ("accepted", "duplicate")
            return {"robot_id": rid, "ok": ok, "state": "pending" if ok else "refused",
                    "reason": "" if ok else str(ack.get("reason") or ack.get("result")),
                    "task_id": r.get("task_id") if isinstance(r, dict) else None}
        return list(await asyncio.gather(*(one(rid, p) for rid, p in jobs)))

    # ------------------------------------------------------------ 删除

    # ------------------------------------------------------------ 清噪点(W41)

    def _grid(self, map_id: str, version: str) -> tuple[str, dict[str, Any], str, bytes]:
        from nexwar_site import map_preview as mp
        from nexwar_site.maps import MapError
        self.ref(map_id, version)
        try:
            yname, meta, image, data, _, _ = self.cat._raster(map_id, version)
        except (MapError, mp.PreviewError) as exc:
            raise AdminError(409, f"{map_id}:{version} 无法清噪点:{exc}") from exc
        return yname, meta, image, data

    def noise(self, map_id: str, version: str) -> dict[str, Any]:
        """这一版里「零星噪点」的候选(``map_denoise.find_specks``),给网页画出来让人挑。"""
        from nexwar_site import map_denoise as dn
        map_id, version = self._names(map_id, version)
        _, meta, _, data = self._grid(map_id, version)
        specks = dn.find_specks(data, meta)
        return {"map_id": map_id, "version": version, "digest": dn.digest(data),
                "res": meta["resolution"], "max_m2": dn.SPECK_MAX_M2, "ring_m": dn.RING_M,
                "specks": [{k: s[k] for k in ("id", "x", "y", "px")} for s in specks]}

    def denoise(self, map_id: str, version: str, *, digest: Any, skip: Any,
                by: str) -> dict[str, Any]:
        """把这一版的噪点候选(``skip`` 里的编号除外)清掉,另存成新的一版:文件照抄、只换栅格;
        这一版上每只狗的原点照抄(同一个坐标系)。区域、待命点、拦截点走「新版本带过来、要人核」(R2)。
        11-11(用户:去噪也要是草稿):清出来的跟编辑器保存一样是**草稿**,预览、发布到站点后才能下发;
        在草稿上清就顶掉那份草稿(草稿只留一份)。
        ``digest`` 跟这一版现在的栅格对不上(找完之后图换了)→ 409。"""
        import shutil
        import tempfile
        from pathlib import Path

        from nexwar_site import map_denoise as dn
        from nexwar_site.maps import DRAFT_SOURCE, MapError
        map_id, version = self._names(map_id, version)
        if not isinstance(skip, list) or not all(isinstance(i, int) and not isinstance(i, bool)
                                                for i in skip):
            raise AdminError(400, "skip 要是编号的列表")
        _, meta, image, data = self._grid(map_id, version)
        if digest != dn.digest(data):
            raise AdminError(409, "此版本的栅格在你看过之后换了:重新打开清噪点再看一遍",
                             reason="stale")
        specks = [s for s in dn.find_specks(data, meta) if s["id"] not in set(skip)]
        if not specks:
            raise AdminError(409, "没有要清的(都去掉了,或者未找到)", reason="nothing")
        origin = self.cat.draft_of(map_id, version)
        new = self._next_version(map_id, version)
        src = self.cat.root / map_id / version
        tmp = Path(tempfile.mkdtemp(prefix="denoise-", dir=self.cat.root))
        try:
            for f in self.ref(map_id, version).files:
                if f.name != image:              # 栅格要改:不链接,下面写新的(不然原版跟着变)
                    link_or_copy(src / f.name, tmp / f.name)
            (tmp / image).write_bytes(dn.clean(data, meta, specks))
            px = sum(s["px"] for s in specks)
            try:
                # 「从 X 编辑」是草稿记最初那一版的写法(:meth:`MapCatalog.draft_of` 认它)
                self.cat.import_dir(tmp, map_id=map_id, version=new, link=True,
                                    source=f"{DRAFT_SOURCE}{by}",
                                    note=f"从 {origin or version} 编辑:清了 {len(specks)} "
                                         f"处零星噪点({px} 格)")
            except MapError as exc:
                raise AdminError(409, str(exc)) from exc
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        from nexwar_site.standby import copy_homes
        homes = copy_homes(self.db, map_id, version, new)
        layout = self._copy_over(map_id, version, new, by=by)
        out = {"map_id": map_id, "from": origin or version, "version": new,
               "cleaned": len(specks), "cells": px, "homes_copied": homes,
               "layout_copied": layout, "by": by, "draft": True}
        if origin is not None:
            self._replace_draft(map_id, version, new, by=by, out=out)
        return out

    def edit(self, map_id: str, version: str, *, digest: Any, ops: Any, note: Any,
             by: str) -> dict[str, Any]:
        """地图编辑(W44 第四期,``map_edit``):橡皮擦、画障碍。11-10(用户:「所有的保存只是草稿……
        都确认后再点发布,这样就可以减少版本的叠加」):保存出来的都是**草稿**(登记来源 ``draft:``,
        只在站点上,不能下发)。
        - 改正式版本:另存成草稿(文件照抄、只换栅格;``ops`` 空 = 只改禁行区、显示,栅格不动),
          原点照抄,区域等照抄;原版一点不动。
        - 改草稿:有擦改就用新版本替换它(草稿删掉、区域照抄、路线搬过去,回 ``replaced``);
          ``ops`` 空就不出新版本(禁行区、显示直接存在草稿上)。
        ``digest`` 对不上 → 409。"""
        import shutil
        import tempfile
        from pathlib import Path

        from nexwar_site import map_denoise as dn
        from nexwar_site import map_edit as me
        from nexwar_site.maps import DRAFT_SOURCE, MapError
        map_id, version = self._names(map_id, version)
        only_layers = isinstance(ops, list) and not ops
        try:
            clean = [] if only_layers else me.check_ops(ops)
        except me.EditError as exc:
            raise AdminError(400, str(exc)) from exc
        _, meta, image, data = self._grid(map_id, version)
        if digest != dn.digest(data):
            raise AdminError(409, "此版本的地图在你打开以后换了:重新打开再编辑", reason="stale")
        origin = self.cat.draft_of(map_id, version)
        if only_layers and origin is not None:
            return {"map_id": map_id, "from": origin, "version": version, "draft": True}
        if only_layers:
            new_pgm, stats = data, {"erased_m2": 0.0, "obstacle_m2": 0.0}
        else:
            try:
                new_pgm, stats = me.apply_ops(data, meta, clean)
            except me.EditError as exc:
                raise AdminError(400, str(exc)) from exc
        new = self._next_version(map_id, version)
        src = self.cat.root / map_id / version
        tmp = Path(tempfile.mkdtemp(prefix="edit-", dir=self.cat.root))
        text = str(note or "")[:120]
        what = edit_summary(stats, only_layers=only_layers)
        try:
            for f in self.ref(map_id, version).files:
                if f.name != image:              # 栅格要改:不链接,下面写新的(不然原版跟着变)
                    link_or_copy(src / f.name, tmp / f.name)
            (tmp / image).write_bytes(new_pgm)
            try:
                self.cat.import_dir(tmp, map_id=map_id, version=new, link=True,
                                    source=f"{DRAFT_SOURCE}{by}",
                                    note=text or f"从 {origin or version} 编辑:{what}")
            except MapError as exc:
                raise AdminError(409, str(exc)) from exc
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        from nexwar_site.standby import copy_homes
        homes = copy_homes(self.db, map_id, version, new)
        layout = self._copy_over(map_id, version, new, by=by)
        out = {"map_id": map_id, "from": origin or version, "version": new, **stats,
               "homes_copied": homes, "layout_copied": layout, "by": by, "draft": True}
        if origin is not None:
            self._replace_draft(map_id, version, new, by=by, out=out)
        return out

    def _replace_draft(self, map_id: str, old: str, new: str, *, by: str,
                       out: dict[str, Any]) -> None:
        """新草稿顶掉旧草稿:禁行区确认带过来、路线搬过来、旧草稿删掉。挂了摄像头的不删(摄像头
        不跟着走),留着让人自己处理。"""
        self._carry_confirm(map_id, old, new, by=by)
        routes = getattr(self.site, "routes", None)
        if routes is not None and self.db.query(
                "SELECT 1 FROM routes WHERE map_id=? AND map_version=? LIMIT 1", (map_id, old)):
            try:
                out["routes_moved"] = routes.move_to_version(map_id, old, new, by=by)
            except Exception:  # 搬不过去就不删旧草稿
                log.warning("草稿 %s:%s 的路线没搬到 %s", map_id, old, new, exc_info=True)
                return
        if self.layout_counts(map_id, old)["cameras"]:
            return
        try:
            self.delete(map_id, old)
            out["replaced"] = old
        except AdminError:
            log.warning("编辑草稿 %s:%s 没删成,留着", map_id, old, exc_info=True)

    def draft(self, map_id: str, version: str) -> dict[str, Any]:
        """``{draft, from}``:这一版是不是草稿、草稿最初是从哪一版编辑来的(编辑器用)。"""
        map_id, version = self._names(map_id, version)
        self.ref(map_id, version)
        origin = self.cat.draft_of(map_id, version)
        return {"draft": origin is not None, "from": origin,
                "zones_removed": self._zones_removed(map_id, origin, version)}

    def _zones_removed(self, map_id: str, origin: str | None, version: str) -> list[str]:
        """草稿比来源版本少了哪些禁行区、虚拟墙等(名字;特殊地面生成的限速区不算)。发布前给人看
        (codex POC r1 C3:是人删的就该看得见,不是人删的更要看见)。来源版本已经删了就不比。"""
        zones = getattr(self.site, "zones", None)
        if origin is None or zones is None or origin == version:
            return []
        from nexwar_site.map_display import TERRAIN_PREFIX
        try:
            self.ref(map_id, origin)
        except AdminError:
            return []
        have = {z.id for z in zones.current(map_id, version).zones}
        return [z.label or z.id for z in zones.current(map_id, origin).zones
                if not z.id.startswith(TERRAIN_PREFIX) and z.id not in have]

    def release(self, map_id: str, version: str, *, by: str) -> dict[str, Any]:
        """草稿发布到站点(11-10,用户:「发布的地图不是下发到机器人,而只是发布到站点,发布完了
        确认没问题再下发」):成为正式版本,可以下发;禁行区按现在这一份确认(发布这一下就是人确认)。
        不是草稿 → 409。"""
        map_id, version = self._names(map_id, version)
        self.ref(map_id, version)
        origin = self.cat.draft_of(map_id, version)
        if origin is None:
            raise AdminError(409, f"{map_id}:{version} 不是草稿:已经是正式版本了",
                             reason="not_draft")
        rev = 0
        zones = getattr(self.site, "zones", None)
        if zones is not None:
            cur = zones.current(map_id, version)
            rev = cur.revision
            if not zones.confirmed_current(map_id, version):
                zones.confirm(map_id, version, revision=rev, by=by)
        self.cat.release_draft(map_id, version, by=by)
        return {"map_id": map_id, "version": version, "from": origin, "zones_revision": rev}

    def _carry_confirm(self, map_id: str, old: str, new: str, *, by: str) -> None:
        """草稿上的禁行区已经确认到当前修订:新版本(抄过来的同一份)也确认上。没确认过的照旧没确认。"""
        zones = getattr(self.site, "zones", None)
        if zones is None:
            return
        try:
            b = zones.current(map_id, new)
            if not (zones.confirmed_current(map_id, old) and b.zones
                    and b.zones == zones.current(map_id, old).zones):
                return
            zones.confirm(map_id, new, revision=b.revision, by=by)
        except Exception:  # 确认不上就留给人确认
            log.warning("草稿 %s:%s 的禁行区确认没带到 %s", map_id, old, new, exc_info=True)

    def layout_counts(self, map_id: str, version: str) -> dict[str, Any]:
        """网页易用性第 2 轮 N4:这一版上画了多少布置(发布弹窗跟机器人现在用的那一版比,
        列出换过去会缺的)。``proposal``:R2 带过来、还没核的建议有没有。只读。"""
        map_id, version = self._names(map_id, version)
        site = self.site
        out: dict[str, Any] = {"areas": 0, "exits": 0, "hides": 0, "posts": 0, "net_nodes": 0,
                               "nogo": 0, "cameras": 0, "standby": 0, "proposal": False,
                               # 第 4 轮 maps N4:按名字比(只比数量时少两个、多一个只报「少一个」),
                               # 区域分种类;带过来待核的是哪几个
                               # (只有这些算「还没生效」,别的少了就是删了)
                               "names": {"areas": [], "nogo": [], "standby": []},
                               "kinds": {},
                               "proposed": {"nogo": [], "standby": []}}
        areas = getattr(site, "areas", None)
        if areas is not None:
            al = areas.list(map_id, version)
            out["areas"] = len(al)
            out["names"]["areas"] = [a["zone"] for a in al]
        from nexwar_site.api import map_marks, zone_posts
        marks = map_marks(site)
        if marks is not None:
            ms = marks.list(map_id, version)
            out["exits"] = sum(m["kind"] == "exit" for m in ms)
            out["hides"] = sum(m["kind"] == "hide" for m in ms)
        posts = zone_posts(site)
        if posts is not None:
            out["posts"] = sum(not p.get("auto") for p in posts.view(map_id, version))
        nets = getattr(site, "route_nets", None)
        if nets is not None:
            out["net_nodes"] = len(nets.get(map_id, version).nodes)
        zones = getattr(site, "zones", None)
        if zones is not None:
            zs = zones.current(map_id, version).zones
            out["nogo"] = len(zs)
            out["names"]["nogo"] = [z.id for z in zs]
            out["kinds"] = {z.id: z.kind for z in zs}
            try:
                prop = zones.proposal(map_id, version)
            except Exception:  # noqa: BLE001 —— 老库没有建议表:当没有
                prop = None
            out["proposal"] = prop is not None
            if prop:
                out["proposed"] = {
                    "nogo": [z.get("id") for z in prop.get("zones", []) if isinstance(z, dict)],
                    "standby": [f"{p['robot_id']}/{p['name']}" for p in prop.get("standby", [])
                                if isinstance(p, dict)]}
                for z in prop.get("zones", []):
                    if isinstance(z, dict) and z.get("id"):
                        out["kinds"].setdefault(z["id"], z.get("kind", "nogo"))
        devices = getattr(site, "devices", None)
        if devices is not None:
            out["cameras"] = sum(d.get("map_id") == map_id and d.get("map_version") == version
                                 for d in devices.list())
        # 第 3 轮 r2-setup-N4:放在图上的摄像头(cameras 表的位置)也算(原来只数了 devices)
        try:
            out["cameras"] += self.db.query(
                "SELECT COUNT(*) AS n FROM cameras WHERE map_id=? AND map_version=?",
                (map_id, version))[0]["n"]
        except Exception:  # noqa: BLE001 —— 老库没有摄像头表:不加
            pass
        sb = self.db.query("SELECT robot_id, name FROM standby_points "
                           "WHERE map_id=? AND map_version=?", (map_id, version))
        out["standby"] = len(sb)
        out["names"]["standby"] = [f"{r['robot_id']}/{r['name']}" for r in sb]
        return out

    def _copy_over(self, map_id: str, old: str, new: str, *, by: str) -> dict[str, int]:
        """另存出来的新版本:先整份抄禁行区等布置,再抄显示设置(特殊地面落成的限速区并进去)。
        codex POC r1 C3:原来先落特殊地面限速区,抄禁行区那一步看见新版本已有区域就跳过,禁行区丢了。
        禁行区、限速区抄不过去就不留这个新版本(删掉、回 500),不能留一份缺禁行区的图。"""
        try:
            layout = self._copy_layout(map_id, old, new, by=by)
            self._copy_display(map_id, old, new, by=by)
        except Exception as exc:
            log.exception("另存 %s:%s → %s 抄禁行区 / 显示没成,新版本删掉", map_id, old, new)
            try:
                self.delete(map_id, new)
            except Exception:
                log.exception("没抄全的新版本 %s:%s 没删成", map_id, new)
            raise AdminError(500, f"禁行区、限速区没能抄到新版本({exc}):这次没存,原版不动,"
                                  "请重试") from exc
        return layout

    def _copy_layout(self, map_id: str, old: str, new: str, *, by: str) -> dict[str, int]:
        """网页易用性第 2 轮 N4:另存的新版本跟原版同一个坐标系(只换了栅格),防区、出口线、藏匿点、
        人挪过的防区查看点 / 值守位、路网照抄过去 —— 原来新版本上全是空的,换过去就没了也不说。
        原版照旧(还在原版上的机器人不受影响)。走各表自己的模块写(表的归属规矩);某一条在新图上
        不合法(比如值守位被新画的障碍盖住)就跳过,那一条回到站点自动算的。禁行区照抄(第 3 轮 N1,
        没确认、发布前要确认);待命点、拦截点走 R2「带过来要人核」,巡逻路线、摄像头 id 唯一、只能搬,
        在发布时问。"""
        got = {"areas": 0, "marks": 0, "posts": 0, "net_nodes": 0, "nogo": 0}
        site = self.site
        zones = getattr(site, "zones", None)
        if zones is not None:
            # 第 3 轮 maps N1:禁行区从来源版本照抄(没确认,发布前要人确认);待命点、拦截点做成待核建议
            # codex POC r1 C3:抄不过去不吞掉,交给 _copy_over 整个作废
            got["nogo"] = zones.seed_derived(map_id, new, old, by=by)
        areas = getattr(site, "areas", None)
        if areas is None:
            return got
        for a in areas.list(map_id, old):
            try:
                areas.set(map_id, new, a["zone"], a["points"], by=by)
                got["areas"] += 1
            except Exception:
                log.warning("另存 %s:%s 抄防区 %s 没成", map_id, new, a["zone"], exc_info=True)
        from nexwar_site.api import map_marks, zone_posts
        marks = map_marks(site)
        if marks is not None:
            for m in marks.list(map_id, old):
                try:
                    marks.set(map_id, new, {k: m[k] for k in ("kind", "name", "points", "yaw")
                                            if k in m}, by=by)
                    got["marks"] += 1
                except Exception:
                    log.warning("另存 %s:%s 抄标注 %s 没成", map_id, new, m.get("name"),
                                exc_info=True)
        posts = zone_posts(site)
        if posts is not None:
            for p in posts.view(map_id, old):
                if p.get("auto"):
                    continue                 # 自动算的:新版本上照样自动算
                try:
                    posts.set(map_id, new, p["zone"], view=p["view"], watch=p["watch"], by=by)
                    got["posts"] += 1
                except Exception:
                    log.warning("另存 %s:%s 抄防区 %s 的值守位没成", map_id, new, p["zone"],
                                exc_info=True)
        nets = getattr(site, "route_nets", None)
        meta = nets.meta(map_id, old) if nets is not None and hasattr(nets, "meta") else None
        from nexwar_site.route_net_auto import is_auto
        if meta is not None and is_auto(meta["updated_by"]):
            # W78:原版的路网是自动生成的 → 新版本按新栅格重新生成(登记满 30 秒自动来),不抄
            got["net_nodes"] = 0
        elif nets is not None:
            net = nets.get(map_id, old)
            if net.nodes:
                w = net.to_wire()
                try:
                    nets.put(map_id, new, {"base_revision": 0, "nodes": w["nodes"],
                                           "edges": w["edges"]}, by=by)
                    got["net_nodes"] = len(net.nodes)
                except Exception:
                    log.warning("另存 %s:%s 抄路网没成", map_id, new, exc_info=True)
        return got

    def _copy_display(self, map_id: str, old: str, new: str, *, by: str) -> None:
        """网页易用性第 1 轮 P0-13:另存(编辑、清噪点)出来的新版本跟原版同一个坐标系,显示设置
        (摆正角度、底图、命名区域、特殊地面)和底图文件一起带过去;特殊地面要放慢的照样落成限速区。"""
        disp = getattr(self.site, "map_display", None)
        if disp is None:
            return
        body = disp.get(map_id, old)
        if not (body.get("regions") or body.get("terrain") or body.get("basemap")
                or body.get("rotate_deg") is not None):
            return
        home = getattr(self.site, "home", None)
        if home is not None and body.get("basemap"):
            src, dst = home / "map-display" / map_id / old, home / "map-display" / map_id / new
            if src.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
                for f in src.iterdir():
                    if f.is_file():
                        shutil.copy2(f, dst / f.name)
        body = disp.put(map_id, new, body, by=by)
        zones = getattr(self.site, "zones", None)
        if zones is None:
            return
        from nexwar_site.map_display import TERRAIN_PREFIX, slow_zones
        slow = slow_zones(body)
        cur = zones.current(map_id, new)
        # 抄过来的禁行区里已经有来源版本的特殊地面限速区(t- 开头):换成按显示设置重新生成的,不重复
        keep = [z.to_wire() for z in cur.zones if not z.id.startswith(TERRAIN_PREFIX)]
        if keep + slow != [z.to_wire() for z in cur.zones]:
            zones.put(map_id, new, keep + slow, base_revision=cur.revision, by=by)

    def _next_version(self, map_id: str, version: str) -> str:
        """新版本号:这个地图号下都是数字就取最大的加一;不然 ``<版本>-dn<n>``。"""
        have = [m["version"] for m in self.cat.list() if m["map_id"] == map_id]
        have += sorted(self.cat.retired(map_id))         # P0-15:删掉过的号不再发
        if have and all(v.isdigit() for v in have):
            return str(max(int(v) for v in have) + 1)
        n = 1
        while f"{version}-dn{n}" in have:
            n += 1
        return f"{version}-dn{n}"

    def delete(self, map_id: str, version: str, *, confirm_rollback: bool = False
               ) -> dict[str, Any]:
        """删掉一个版本(文件 + 登记 + 挂在它上面的区域、待命点、拦截点、原点)。**拒绝**:有狗在用、
        有狗的换图正在路上要换到它;是哪只狗的「退回目标」(W41:2026-10-26 现场误删了 v2,狗要退回去
        就没处退了)要 ``confirm_rollback`` 才删。删掉的版本号不再发(P0-15)。"""
        from nexwar_site.maps import MapError
        map_id, version = self._names(map_id, version)
        rows = [m for m in self.cat.list() if m["map_id"] == map_id]
        if not any(m["version"] == version for m in rows):
            raise AdminError(404, f"地图不存在:{map_id}:{version}")
        users = self._in_use().get((map_id, version), [])
        if users:
            who = "、".join(users)
            raise AdminError(409, f"{map_id}:{version} 还有机器人在用({who}):"
                                  "先让它们换到别的版本再删",
                             reason="in_use", robots=users)
        # 网页易用性第 1 轮 P0-15:最新一版没人用也能删(号记下来不再发);退回目标要明说才删
        if (map_id, version) in self._pending_targets():
            raise AdminError(409, f"有机器人正在换到 {map_id}:{version},"
                                  "等换完再说", reason="pending")
        back = [rid for rid in self.robot_ids()
                if (t := self.rollback_target(rid)) is not None
                and (t["map_id"], t["version"]) == (map_id, version)]
        if back and not confirm_rollback:
            who = "、".join(back)
            raise AdminError(409, f"{map_id}:{version} 是 {who} 的退回目标"
                                  "(机器人上留着、出事能一键退回去):先让机器人换到别的版本、"
                                  "或者退回目标换了再删",
                             reason="rollback_target", robots=back)
        # 第 3 轮 maps N5:另存时复制过去的防区、出口线 / 藏匿点、值守位、路网、显示设置也一起清
        tables = ("nav_zones", "nav_zone_proposals", "standby_points", "intercepts", "homes",
                  "zone_areas", "map_marks", "zone_posts", "route_nets", "map_display")
        gone = dict.fromkeys(tables, 0)
        try:
            size = self.cat.delete(map_id, version)
        except MapError as exc:
            raise AdminError(404, str(exc)) from exc
        with self.db.tx() as c:
            for table in tables:
                gone[table] = c.execute(f"DELETE FROM {table} WHERE map_id=? AND map_version=?",
                                        (map_id, version)).rowcount
        return {"deleted": f"{map_id}:{version}", "freed_bytes": size, "removed_rows": gone}

    # ------------------------------------------------------------ 对比

    def diff(self, map_id: str, a: str, b: str):
        """两版的对比(``map_diff.diff_grids``)。缓存最近 :data:`DIFF_CACHE` 份(两版登记后不变)。"""
        from nexwar_site import map_diff
        from nexwar_site import map_preview as mp
        from nexwar_site.maps import MapError
        map_id, a = self._names(map_id, a)
        _, b = self._names(map_id, b)
        if a == b:
            raise AdminError(400, "要选两个不同的版本")
        key = (map_id, a, b)
        hit = self._diffs.get(key)
        if hit is not None:
            self._diffs[key] = self._diffs.pop(key)
            return hit
        cat = self.cat
        try:
            with cat._render_lock:                      # 渲染一次只做一张(吃 CPU 和内存)
                _, meta_a, image_a, data_a, _, _ = cat._raster(map_id, a)
                _, meta_b, image_b, data_b, _, _ = cat._raster(map_id, b)
                try:
                    got = map_diff.diff_grids(mp.grid_ranks(data_a, meta_a), meta_a,
                                              mp.grid_ranks(data_b, meta_b), meta_b)
                except mp.PreviewError as exc:
                    raise AdminError(500, f"无法对比:{exc}") from exc
        except mp.NoRaster as exc:
            raise AdminError(404, str(exc)) from exc
        except MapError as exc:
            raise AdminError(404, str(exc)) from exc
        except mp.PreviewError as exc:
            raise AdminError(500, f"无法对比:{exc}") from exc
        except map_diff.DiffError as exc:
            raise AdminError(422, str(exc)) from exc
        self._diffs[key] = got
        while len(self._diffs) > DIFF_CACHE:
            self._diffs.pop(next(iter(self._diffs)))
        # 两版 frames.json 一样是个好兆头(同一个雷达装法、同一个起点约定);不一样或没有:不下结论
        got.stats["frames_json_same"] = self._frames_same(map_id, a, b)
        return got

    def _frames_same(self, map_id: str, a: str, b: str) -> bool | None:
        def sha(v: str) -> str | None:
            try:
                for f in self.cat.get(map_id, v).files:
                    if f.name == "frames.json":
                        return f.sha256
            except Exception:  # noqa: BLE001
                return None
            return None
        x, y = sha(a), sha(b)
        return None if x is None or y is None else x == y


def _q(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")
