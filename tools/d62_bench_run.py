#!/usr/bin/env python3
"""D62 台架包装(给 R64 复现):原样调用研究线的闭环跑法(``research/navbench/p5/r55_run.py``,只读),
外面套一层**只观察**的记录 + 一处台架模拟:

- 台架模拟:生产里定位器提交以后给会话号(``on_loc_session``);台架没有定位器 → 后端建好时设
  ``loc_session = 1``(「定位已提交、会话 1」)。没有这一条,D55 默认拒绝(没有可信会话)。
- 记录(``<json>.d61.jsonl``):每个目标的路形状、路线事件、重查、握手不过的原因、扫掠 / 授权拒绝
  (每类首次和第 50、500 次)、回执 TF 延迟分布、每个后端结束时的计数。
- 每拍执行日志另由代理自己写(``NEXWAR_D62_LOG``),独立裁判 ``tools/d62_exec_judge.py`` 判。

研究线仓库路径:环境变量 ``NAVBENCH_RESEARCH``(默认 /home/liang/Projects/D1_Max/navigation_research)。
"""
import os  # noqa: E401
import json, runpy, sys, time
from pathlib import Path
R = Path(os.environ.get("NAVBENCH_RESEARCH", "/home/liang/Projects/D1_Max/navigation_research"))
argv = sys.argv[1:]
src = Path(argv[argv.index("--src") + 1]).resolve()
out = Path(argv[argv.index("--json") + 1]).resolve().with_suffix(".d61.jsonl")
for p in ("packages/robot-agent/tests", "packages/robot-agent/src", "packages/contract/src",
          "packages/localizer/src", "packages/adapter-sim/src", "src", "tools"):
    sys.path.insert(0, str(src / p))
import nexwar_agent.navbridge as NB  # noqa: E402
from nexwar_agent.bridges import nav2_nav as N  # noqa: E402
out.parent.mkdir(parents=True, exist_ok=True)
fh = out.open("w")
def w(d):
    d["t_wall"] = round(time.time(), 2); fh.write(json.dumps(d, ensure_ascii=False) + "\n"); fh.flush()
_send = NB.NavBridgeServer.send
def send(self, msg):
    if msg.get("type") in ("goal", "cancel"):
        p = msg.get("path") or []
        w({"ev": msg["type"], "goal_id": msg.get("goal_id"), "n": len(p),
           "first": p[0][:2] if p else None, "last": p[-1][:2] if p else None,
           "ymax": max(q[1] for q in p) if p else None, "ymin": min(q[1] for q in p) if p else None})
    return _send(self, msg)
NB.NavBridgeServer.send = send
_note = N.Nav2NavBackend._route_note
def note(self, kind, why):
    h = getattr(self, "_here_seen", None)
    w({"ev": "route_" + kind, "why": why, "here": [round(h.x, 2), round(h.y, 2)] if h else None})
    return _note(self, kind, why)
N.Nav2NavBackend._route_note = note
for name in ("_recheck_route_now",):
    orig = getattr(N.Nav2NavBackend, name)
    async def rr(self, here, tgt, raw, _o=orig):
        w({"ev": "recheck", "raw": raw, "here": [round(here.x, 2), round(here.y, 2)]})
        return await _o(self, here, tgt, raw)
    setattr(N.Nav2NavBackend, name, rr)
# D62 台架:生产里定位器提交后给会话号(on_loc_session);台架没有定位器 → 模拟「已提交会话 1」
_init = N.Nav2NavBackend.__init__
def init(self, *a, **kw):
    _init(self, *a, **kw)
    self.loc_session = 1
N.Nav2NavBackend.__init__ = init
_ev = {"n": {}}
import atexit  # noqa: E402
_seen = []
_orig_init2 = N.Nav2NavBackend.__init__
def init2(self, *a, **kw):
    _orig_init2(self, *a, **kw); _seen.append(self)
N.Nav2NavBackend.__init__ = init2
def _dump():
    for b in _seen:
        o = getattr(b, "_o2", None)
        w({"ev": "d62_counts", "counts": dict(o.counts) if o else None,
           "route_events": dict(getattr(b, "route_events", {}) or {}),
           "late_dropped": o.auth.late_dropped if o else None,
           "refusals_tail": (o.auth.refusals[-5:] if o else None)})
atexit.register(_dump)
_ack = N.option2_mod.Option2.on_ack
def on_ack(self, m, now_ms):
    why = _ack(self, m, now_ms)
    ages = self.__dict__.setdefault("_ages", [])
    if m.get("tf_ms"):
        ages.append(now_ms - int(m["tf_ms"]))
        if len(ages) % 200 == 0:
            a = sorted(ages[-200:]); w({"ev": "tf_age_ms", "p50": a[100], "p90": a[180], "max": a[-1]})
    if why and why != getattr(self, "_dbg", None):
        self._dbg = why; w({"ev": "ack_bad", "why": why})
    return why
N.option2_mod.Option2.on_ack = on_ack
_C = {"cmd": 0, "cmd_nz": 0, "sent_nz": 0, "sent_z": 0, "gids": {}}
_on = NB.NavBridgeServer._on
def on(self, m):
    if m.get("type") == "cmd":
        _C["cmd"] += 1
        if m["vx"] or m["wz"]:
            _C["cmd_nz"] += 1
        k = f"{m.get('goal_id')}/{m.get('src')}"
        _C["gids"][k] = _C["gids"].get(k, 0) + 1
    return _on(self, m)
NB.NavBridgeServer._on = on
_snd = N.Nav2NavBackend._send
async def snd(self, vx, wz, dt):
    _C["sent_nz" if (vx or wz) else "sent_z"] += 1
    if (_C["sent_nz"] + _C["sent_z"]) % 300 == 0:
        w({"ev": "cmd_stats", **{k: (v if k != "gids" else dict(list(v.items())[-6:]))
                                for k, v in _C.items()},
           "nav2_goal": self._nav2_goal, "prerot": getattr(self, "_prerot", None) is not None,
           "plan": str(getattr(self.link, "plan", None))[:60]})
    return await _snd(self, vx, wz, dt)
N.Nav2NavBackend._send = snd
_sw = N.option2_mod.Option2.sweep_why
_swseen = {}
def sweep_why(self, pose, vx, wz, kind):
    why = _sw(self, pose, vx, wz, kind)
    if why:
        k = why.split("后车体")[-1][:14]
        _swseen[k] = _swseen.get(k, 0) + 1
        if _swseen[k] in (1, 50, 500):
            w({"ev": "sweep_no", "kind": kind, "why": why[:160], "pose": [round(v, 2) for v in pose],
               "vx": round(vx, 2), "wz": round(wz, 2), "n": _swseen[k]})
    return why
N.option2_mod.Option2.sweep_why = sweep_why
_cw = N.option2_mod.Option2.cmd_why
_cwseen = {}
def cmd_why(self, vx, wz, pose, **kw):
    why = _cw(self, vx, wz, pose, **kw)
    if why:
        k = why[:12]
        _cwseen[k] = _cwseen.get(k, 0) + 1
        if _cwseen[k] in (1, 50, 500):
            w({"ev": "cmd_no", "why": why[:160], "pose": [round(v, 2) for v in pose],
               "vx": round(vx, 2), "wz": round(wz, 2), "n": _cwseen[k]})
    return why
N.option2_mod.Option2.cmd_why = cmd_why
sys.argv = [str(R / "research/navbench/p5/r55_run.py")] + argv
runpy.run_path(sys.argv[0], run_name="__main__")
