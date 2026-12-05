"""SF10 方案 1 原型(开发阶段 4 评审 DEV-41):路线身份。

代理查过的那一条路,才是唯一能交给控制器(Nav2 ``FollowPath``)执行的路。身份 = 路的完整内容
(每个位姿,三位小数)+ 坐标系 + 地图版本 + 定位会话 + 目标号 + 任务 + 路线代次。派发、重发、
收到转接节点回报的路线,都拿此刻的状态对一遍;对不上就不派(或者停下重查),记一次
``unauthorized_route``。

只是原型:不是生产选型,SF10 在研究线 L2 对照回来以前保持 BLOCKED。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: 路线的坐标系(代理、转接节点都按地图系)
FRAME = "map"
#: 重发同一条路时,机器人离这条路超过这么远就不重发、改成从这儿重查(接回去的那一小段没人查过)
REJOIN_M = 0.35
#: 走着走着离查过的路超过这么远:停下、从这儿重查(控制器的实际扫掠 ≠ 路,偏太多就不算照路走)
DEVIATE_M = 0.5
#: 转接节点回报的路线(抽稀过,0.2 m 一个)每个点离查过的路不超过这么远、终点对得上,才算同一条
ECHO_TOL_M = 0.10


def digest(path: Sequence[Sequence[float]], frame: str = FRAME) -> str:
    """路的完整内容 + 坐标系 → sha256(16 位十六进制)。输入要已经是交出去的那份(三位小数)。"""
    blob = json.dumps({"frame": frame, "path": [[float(v) for v in p] for p in path]},
                      separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class RouteIdent:
    digest: str
    frame: str
    map_ver: str
    loc_session: Any
    goal_id: int
    task: str
    gen: int

    def stale_why(self, *, map_ver: str, loc_session: Any, gen: int) -> str:
        """此刻还算不算这条路;算 → ``""``,不算 → 原因。"""
        if gen != self.gen:
            return f"路线代次变了({self.gen} → {gen}):这条是旧的"
        if map_ver != self.map_ver:
            return f"地图版本变了({self.map_ver} → {map_ver})"
        if loc_session != self.loc_session:
            return f"定位会话变了({self.loc_session} → {loc_session})"
        return ""

    def as_dict(self) -> dict[str, Any]:
        return {"digest": self.digest, "frame": self.frame, "map_ver": self.map_ver,
                "loc_session": self.loc_session, "goal_id": self.goal_id, "task": self.task,
                "gen": self.gen}


def seg_dist(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 < 1e-12:
        return math.dist((p[0], p[1]), (ax, ay))
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.dist((p[0], p[1]), (ax + t * dx, ay + t * dy))


def off_path(path: Sequence[Sequence[float]], x: float, y: float) -> float:
    """点 (x, y) 离这条路(折线)多远。"""
    if not path:
        return math.inf
    if len(path) == 1:
        return math.dist((x, y), (path[0][0], path[0][1]))
    return min(seg_dist((x, y), a, b) for a, b in zip(path, path[1:], strict=False))


def echo_why(path: Sequence[Sequence[float]], pts: Sequence[Sequence[float]],
             tol: float = ECHO_TOL_M) -> str:
    """转接节点回报的路线(``pts``)是不是我们交出去的那条(``path``);是 → ``""``。"""
    if not pts:
        return "回报的路线是空的"
    end = path[-1]
    if math.dist((pts[-1][0], pts[-1][1]), (end[0], end[1])) > tol:
        return (f"回报的路线终点 ({pts[-1][0]:.2f}, {pts[-1][1]:.2f}) 不是查过的终点 "
                f"({end[0]:.2f}, {end[1]:.2f})")
    worst = max(off_path(path, p[0], p[1]) for p in pts)
    if worst > tol:
        return f"回报的路线离查过的路最远 {worst:.2f} m(容差 {tol:.2f} m):不是同一条"
    return ""
