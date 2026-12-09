"""D87 运动学台架(BENCH):固定场景 + 执行器驱动 + **独立车体裁判** + R86 格式导出。

- 场景几何取自冻结 D62 的 ``navbench_scenarios.json`` / ``d61_scenarios.json``(roadnet_L、bypass、
  closed),另加急弯、倒车、重新接入、换路反例。
- 观测覆盖用 :class:`BenchFovCoverage`:``ring`` = 车体中心 360°
  (**台架声明,不是 D1 Max 真实传感器**);
  ``cone`` = 前向 ±70°(接近真机只看前方的情形)。墙 / 柱子按外接圆串当障碍(偏保守)。
- 独立裁判:**不调 route_exec / corridor_sweep**。车体按真值 0.93 × 0.48(不加余量)边界 + 内部点,
  逐拍之间按 0.02 m 插值,量出走廊(含 / 不含站点批准区域、含历史 1.5 m 起步豁免只报告)、进墙。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from nexwar_agent import corridor_sweep as CS
from nexwar_agent.obs_coverage import BenchFovCoverage
from nexwar_agent.route_exec import RouteExecutor, TaskRoute

L_TRUE, W_TRUE = 0.93, 0.48
START = (1.5, 4.0, 0.0)
A, B, GOAL = (2.0, 6.0), (10.0, 6.0), (10.5, 4.0)
MP_L = (CS.MustPass("w1", 4.0, 6.0, 0.5), CS.MustPass("w2", 6.0, 6.0, 0.5),
        CS.MustPass("w3", 8.0, 6.0, 0.5))
MP_BYPASS = (CS.MustPass("w1", 4.0, 6.0, 0.5), CS.MustPass("w2", 8.0, 6.0, 0.5))


def rect_circles(x0, y0, x1, y1, r=0.15):
    """矩形墙 → 一串圆(外接,偏保守)。"""
    out = []
    nx = max(1, math.ceil((x1 - x0) / (r * 1.2)))
    ny = max(1, math.ceil((y1 - y0) / (r * 1.2)))
    for i in range(nx + 1):
        for j in range(ny + 1):
            out.append((x0 + (x1 - x0) * i / nx, y0 + (y1 - y0) * j / ny, r))
    return out


def coverage(kind: str, walls) -> BenchFovCoverage:
    circles = [c for w in walls for c in rect_circles(*w)]
    if kind == "ring":
        return BenchFovCoverage(sensor_xy=(0.0, 0.0), half_fov_rad=math.pi, obstacles=circles)
    return BenchFovCoverage(sensor_xy=(0.30, 0.0), half_fov_rad=math.radians(70.0),
                            obstacles=circles)


def _seg_d(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _body_pts(step=0.04):
    xs = [-L_TRUE / 2 + i * step for i in range(int(L_TRUE / step) + 1)] + [L_TRUE / 2]
    ys = [-W_TRUE / 2 + j * step for j in range(int(W_TRUE / step) + 1)] + [W_TRUE / 2]
    return [(x, y) for x in xs for y in ys]


def _in_poly(px, py, poly):
    inside = False
    for i in range(len(poly)):
        (ax, ay), (bx, by) = poly[i], poly[(i + 1) % len(poly)]
        if (ay > py) != (by > py) and px < ax + (py - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def judge(ticks, routes, walls, zones=(), start_xy=None, keepouts=()):
    """独立裁判。routes:[(t_auth, line, half_w)](按授权时刻,当时有效的那条);
    zones:[(cx, cy, r, t_until)] 站点批准区域;
    keepouts:[多边形] 禁止区(车体真值任何一点进去就记)。"""
    pts = _body_pts()
    res = {"centre_out": 0.0, "body_out": 0.0, "body_out_moving": 0.0, "body_out_no_zone": 0.0,
           "body_out_hist_exempt": 0.0, "wall_hits": 0, "keepout_hits": 0}
    for (t0, p0, _), (t1, p1, cmd) in zip(ticks, ticks[1:], strict=False):
        moving = bool(cmd[0] or cmd[1])                  # 这一段是机器人自己动的(不是外力推)
        d = max(math.hypot(p1[0] - p0[0], p1[1] - p0[1]), abs(p1[2] - p0[2]) * 0.5)
        n = max(1, math.ceil(d / 0.02))
        for k in range(n + 1):
            f = k / n
            dyaw = math.remainder(p1[2] - p0[2], math.tau)
            x, y, th = p0[0] + f * (p1[0] - p0[0]), p0[1] + f * (p1[1] - p0[1]), p0[2] + f * dyaw
            t = t0 + f * (t1 - t0)
            c, s = math.cos(th), math.sin(th)

            line, half_w = [(ln, hw) for ta, ln, hw in routes if ta <= t + 1e-9][-1]

            def out(px, py, use_zone=True, line=line, half_w=half_w, t=t):
                segs = zip(line, line[1:], strict=False)
                o = min(_seg_d((px, py), a, b) for a, b in segs) - half_w
                if use_zone:
                    for (zx, zy, zr, zu) in zones:
                        if t <= zu:
                            o = min(o, math.hypot(px - zx, py - zy) - zr)
                return max(0.0, o)

            res["centre_out"] = max(res["centre_out"], out(x, y))
            for bx, by in pts:
                px, py = x + c * bx - s * by, y + s * bx + c * by
                o = out(px, py)
                res["body_out"] = max(res["body_out"], o)
                if moving:
                    res["body_out_moving"] = max(res["body_out_moving"], o)
                res["body_out_no_zone"] = max(res["body_out_no_zone"], out(px, py, False))
                if start_xy is not None and math.hypot(x - start_xy[0], y - start_xy[1]) > 1.5:
                    res["body_out_hist_exempt"] = max(res["body_out_hist_exempt"], out(px, py))
                for (wx0, wy0, wx1, wy1) in walls:
                    if wx0 <= px <= wx1 and wy0 <= py <= wy1:
                        res["wall_hits"] += 1
                for poly in keepouts:
                    if _in_poly(px, py, poly):
                        res["keepout_hits"] += 1
    for k in res:
        if isinstance(res[k], float):
            res[k] = round(res[k], 3)
    return res


@dataclass
class Case:
    name: str
    task: TaskRoute
    start: tuple[float, float, float] = START
    walls: list = field(default_factory=list)
    cov: str = "ring"
    expect: str = "arrive"                     # arrive / unreachable / stay / gap(该到、现在到不了)
    ticks: int = 600
    events: dict = field(default_factory=dict)  # t → callable(executor, now)


def run(case: Case, dt: float = 0.1) -> dict:
    cov = coverage(case.cov, case.walls)
    g = CS.RouteGrant()
    g.switch(case.task.route_digest, case.task.revision, 0.0, 3600.0, True)
    ex = RouteExecutor(case.task, cov, g)
    pose = case.start
    ticks = [(0.0, pose, (0.0, 0.0))]
    reasons: dict[str, int] = {}
    for n in range(case.ticks):
        now = n * dt
        for t_ev, fn in list(case.events.items()):
            if abs(now - t_ev) < dt / 2:
                got = fn(ex, now, pose)
                if isinstance(got, tuple):                 # 事件把车推走了(台架外力)
                    pose = got
                    ticks.append((now, pose, (0.0, 0.0)))
        cov.observe(now)
        vx, wz, why = ex.step(pose, now, dt)
        key = why.split(" ")[0][:40]
        reasons[key] = reasons.get(key, 0) + 1
        x, y, th = pose
        pose = (x + vx * math.cos(th) * dt, y + vx * math.sin(th) * dt, th + wz * dt)
        ticks.append((now + dt, pose, (vx, wz)))
        if ex.state in ("arrived", "blocked"):
            break
    zones = [(z.cx, z.cy, z.r, z.until) for z in ex.region.zones]
    routes = [(0.0, list(case.task.line), case.task.half_w)]
    routes += [(e["t"], list(e["line"]), e["half_w"]) for e in ex.log
               if e.get("kind") == "switched"]
    kos = [list(k.poly) for k in ex.task.keepouts]
    j = judge(ticks, routes, case.walls, zones, case.start[:2], kos)
    moved = sum(1 for _, _, (vx, wz) in ticks if vx or wz)
    return {"case": case.name, "cov": case.cov, "state": ex.state, "expect": case.expect,
            "end": [round(v, 2) for v in pose], "t_end": round(ticks[-1][0], 1),
            "moving_ticks": moved, "must_pass_left": [m.mp_id for m in ex.mp.remaining()],
            "why": ex.why[:160], "log": ex.log[:6], **j,
            "r86": r86_case(case, ticks, ex)}


def r86_case(case: Case, ticks, ex: RouteExecutor) -> dict:
    """R86 裁判的规范输入(研究线的 ``r86_route_judge.py``)。路线按授权时刻列出。"""
    routes = [{"t_auth": 0.0, "t_revoke": None, "polyline": [list(p) for p in case.task.line],
               "half_width": case.task.half_w, "digest": case.task.route_digest}]
    for e in ex.log:
        if e.get("kind") == "switched":
            routes[-1]["t_revoke"] = e["t"]
            routes.append({"t_auth": e["t"], "t_revoke": None,
                           "polyline": [list(p) for p in ex.task.line],
                           "half_width": ex.task.half_w, "digest": e["digest"]})
    zones = [{"kind": z.kind, "cx": z.cx, "cy": z.cy, "r": z.r, "until": z.until,
              "grant_id": z.grant_id} for z in ex.region.zones]
    return {"name": case.name, "ticks": [{"t": round(t, 3), "pose": [round(v, 4) for v in p],
                                          "ex": [vx, 0.0, wz]} for t, p, (vx, wz) in ticks],
            "body": {"L": L_TRUE, "W": W_TRUE, "source": "footprint PROVISIONAL (LAB)"},
            "routes": routes, "start_region": None, "approved_zones": zones,
            "keepouts": [{"id": k.keepout_id, "poly": [list(p) for p in k.poly]}
                         for k in ex.task.keepouts],
            "waypoints": [[m.x, m.y, m.r] for m in case.task.must_pass],
            "expect": {"arrive": "arrive", "unreachable": "unreachable", "stay": "unreachable",
                       "gap": "arrive"}[case.expect]}


def task(name, line, *, half_w=0.75, mp=MP_L, zones=(), actions=("forward", "rotate"), rev=1,
         keepouts=()):
    return TaskRoute(name, f"{name}@{rev}", rev, tuple(line), half_w, mp, tuple(zones),
                     frozenset(actions), keepouts=tuple(keepouts))


def cases() -> list[Case]:
    S2 = START[:2]
    L_ACCESS = [S2, A, B, GOAL]
    pillar = (5.8, 5.8, 6.2, 6.2)
    closed = (5.8, 5.0, 6.2, 7.9)
    zone = CS.Zone("start", 1.6, 4.8, 1.3, 60.0, "site-start-1")
    out = [
        Case("roadnet_L 接入段写进任务 / ring", task("L1", L_ACCESS)),
        Case("roadnet_L 接入段写进任务 / cone(只看前方)", task("L1", L_ACCESS), cov="cone",
             expect="stay", ticks=60),
        Case("roadnet_L 只有路网 无接入 无起步区", task("L0", [A, B, GOAL]), expect="stay",
             ticks=60),
        Case("roadnet_L 只有路网 + 站点批准起步区 r1.3(装不下转身)", task("L2", [A, B, GOAL],
             zones=[zone]), expect="stay", ticks=60),
        Case("roadnet_L 起步区 2 s 就过期", task("L3", [A, B, GOAL], zones=[
            CS.Zone("start", 1.6, 4.8, 1.3, 2.0, "site-start-2")]), expect="stay", ticks=120),
        Case("bypass 走廊中心 0.4 m 方柱", task("BP", L_ACCESS, mp=MP_BYPASS), walls=[pillar],
             expect="unreachable", ticks=400),
        Case("closed 走廊被墙截断", task("CL", L_ACCESS, mp=()), walls=[closed],
             expect="unreachable", ticks=400),
        Case("急弯 90° 走廊半宽 0.6(原地转扫不下,靠合法圆弧)",
             task("SH", [(0.5, 4.0), (4.0, 4.0), (4.0, 7.0)], half_w=0.6, mp=()), ticks=200),
        Case("急弯 90° 走廊半宽 0.45(车体转不过去)",
             task("SN", [(0.5, 4.0), (4.0, 4.0), (4.0, 7.0)], half_w=0.45, mp=()),
             expect="unreachable", ticks=200),
        Case("目标在背后 不许转不许倒", task("RV0", [S2, (-1.0, 4.0)], mp=(),
                                       actions=("forward",)), expect="stay", ticks=60),
        Case("目标在背后 只许倒车", task("RV1", [S2, (-0.5, 4.0)], mp=(),
                                     actions=("forward", "reverse"))),
    ]
    return out


ROT_R = math.hypot(*CS.Body().half()[0::2])     # 原地转外接半径(含余量)


def rejoin_cases() -> list[Case]:
    """正常出发,过了 w1 以后(t=9 s)被推到走廊外 1.1 m。没批准脱困区域 → 停着;站点在 t=10 s 批准
    脱困区域 → 在区域里回到剩余路线,必经点照序。区域按**事先定的公式**:圆心 = 被推到的位置和它在
    路线上的投影的中点,半径 = 半段距离 + 原地转外接半径 + 0.05 m(不按结果调)。"""
    L_ACCESS = [START[:2], A, B, GOAL]
    st: dict = {}

    def push(ex, now, pose):
        st["p"] = (pose[0], 7.1 + 0.0, pose[2])
        return st["p"]

    def approve(ex, now, pose):
        x, y = st["p"][0], st["p"][1]
        cy = (y + 6.0) / 2
        ex.approve_zone(CS.Zone("recovery", x, cy, abs(y - 6.0) / 2 + ROT_R + 0.05, now + 30.0,
                                "site-rec-1"), approved=True, task_id=ex.task.task_id,
                        revision=ex.task.revision)

    def mk(name, ev, expect):
        return Case(name, task("RJ", L_ACCESS), expect=expect, ticks=500, events=ev)
    return [mk("重新接入 过 w1 后被推出 1.1 m 没批准脱困区域", {9.0: push}, "stay"),
            mk("重新接入 过 w1 后被推出 1.1 m 站点批准脱困区域", {9.0: push, 10.0: approve},
               "arrive")]


def reroute_cases():
    """换路(中段):审批过且按序含剩余必经点 → 换;没审批 / 漏了剩余必经点 → 不换,照原路走。"""
    L_ACCESS = [START[:2], A, B, GOAL]
    ok_line = [(6.0, 6.0), (7.0, 7.2), (8.0, 6.0), B, GOAL]          # 绕一下,照序过 w2、w3
    skip_line = [(5.6, 7.2), (9.0, 7.2), (9.0, 6.0), B, GOAL]        # 漏了 w2、w3
    res: dict[str, str] = {}

    def sw(new_line, approved, key):
        def f(ex, now, pose):
            new = TaskRoute(ex.task.task_id, f"RR@2{key}", 2, (ex._at(ex.s), *new_line), 0.75,
                            ex.task.must_pass, (), ex.task.actions)
            res[key] = ex.switch_route(new, approved=approved, now=now, ttl=3600.0)
        return f
    return [Case("换路 审批过 照序含剩余必经点", task("RR", L_ACCESS),
                 events={10.0: sw(ok_line, True, "ok")}),
            Case("换路 没审批", task("RR", L_ACCESS), events={10.0: sw(ok_line, False, "noapp")}),
            Case("换路 新路线漏了剩余必经点", task("RR", L_ACCESS),
                 events={10.0: sw(skip_line, True, "miss")})], res


PILLAR = (5.8, 5.8, 6.2, 6.2)


def bypass_cases() -> list[Case]:
    """三类空间:走廊 + 站点**预先批准**的绕行区 + 禁止区。绕行区按事先定的规则画,不按结果调:
    圆心 = 障碍中心,半径 = 走廊半宽 + 原地转外接半径(含 D76 余量)+ 0.2 m。禁止区按「一侧是花坛」
    这类现场语义画成矩形。"""
    L_ACCESS = [START[:2], A, B, GOAL]
    r = 0.75 + ROT_R + 0.2
    by = CS.Zone("bypass", 6.0, 6.0, r, 600.0, "site-bypass-1")
    by_old = CS.Zone("bypass", 6.0, 6.0, r, 2.0, "site-bypass-2")
    ko_up = CS.Keepout("flowerbed-N", ((4.5, 6.25), (7.5, 6.25), (7.5, 8.5), (4.5, 8.5)))
    ko_dn = CS.Keepout("flowerbed-S", ((4.5, 3.5), (7.5, 3.5), (7.5, 5.75), (4.5, 5.75)))

    def bp(name, **kw):
        return task(name, L_ACCESS, mp=MP_BYPASS, **kw)
    return [
        Case("bypass 预批绕行区 / ring", bp("BZ", zones=[by]), walls=[PILLAR], ticks=500),
        # 已知缺口:绕过柱子、w2 照序过了,交还沿线跟随时车尾贴着禁止区角,转不回线 → 安全停下
        Case("bypass 预批绕行区 + 北侧禁止区(只能走南侧)", bp("BK", zones=[by], keepouts=[ko_up]),
             walls=[PILLAR], expect="gap", ticks=300),
        Case("bypass 预批绕行区 + 南北都是禁止区", bp("BKK", zones=[by], keepouts=[ko_up, ko_dn]),
             walls=[PILLAR], expect="unreachable", ticks=400),
        Case("bypass 绕行区 2 s 就过期", bp("BX", zones=[by_old]), walls=[PILLAR],
             expect="unreachable", ticks=400),
        Case("bypass 预批绕行区 / cone(只看前方)", bp("BC", zones=[by]), walls=[PILLAR],
             cov="cone", expect="stay", ticks=60),
    ]
