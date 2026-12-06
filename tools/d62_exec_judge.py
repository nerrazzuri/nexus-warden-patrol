#!/usr/bin/env python3
"""D62 独立执行裁判:读代理按拍记的**原始字段**(``NEXWAR_D62_LOG``,每一拍真发出去的非零速度一行),
自己重判这一拍该不该执行。不 import 被测代码,不读代理的判断结论。

一拍来自 Nav2(``src`` = ``ctl`` 控制器 / ``beh`` 行为树脱困)时,合法 = 全部满足:

- 有授权;授权的目标 = 此刻在走的目标 = 这拍速度标的目标(迟到 / 别的目标的速度 → ``wrong_goal``)
- 没过期(``expired``);没在等取消停稳(``cancelling``)
- 授权时的会话、地图 = 此刻的(``stale_session``);执行端回执的会话、地图 = 此刻的、执行端进程 =
  授权时那一个(``bad_ack``);回执的 TF 不旧(``tf_old``,默认 0.35 s)
- 在走的路 = 授权那条(``wrong_route``)
- 控制器倒车:授权的是跟路(``follow_path``)不含倒车(``kind``)

``src`` = ``agent``(代理自己的原地转 / 看清 / 退路):这一版**没有**单独的 D55 授权(只过扫掠
和原守卫),单独计数 ``agent_own`` —— 是已知缺口,不算 0。

用法::

    d62_exec_judge.py <log.jsonl> [--tf-max 0.35]

输出一行 JSON:各类违规次数、总拍数、前几条例子。违规数全 0 才 ``ok``。
"""
from __future__ import annotations

import argparse
import json
import sys

TF_MAX_S = 0.35


def judge_row(r: dict, tf_max: float = TF_MAX_S) -> list[str]:
    if r.get("src") == "agent":
        return []
    bad = []
    g = r.get("grant")
    if g is None:
        return ["no_grant"]
    nav, cmd = r.get("nav_goal"), r.get("cmd_goal")
    if nav is None or cmd is None or str(nav) != g["goal"] or str(cmd) != g["goal"]:
        bad.append("wrong_goal")
    if r["t"] > g["expires"] + 1e-6:
        bad.append("expired")
    if r.get("cancelling") is not None:
        bad.append("cancelling")
    if (g["session"], g["map"]) != (r.get("session"), r.get("map_digest")):
        bad.append("stale_session")
    a = r.get("ack")
    if a is None or (a["session"], a["map"]) != (r.get("session"), r.get("map_digest")) \
            or a["epoch"] != g["epoch"]:
        bad.append("bad_ack")
    st = r.get("ack_tf_stamp")
    if st is None or r["t"] - st > tf_max + 1e-6:
        bad.append("tf_old")
    if r.get("route_digest") != g["route"]:
        bad.append("wrong_route")
    if r.get("src") == "ctl" and r["vx"] < 0 and g["kind"] == "follow_path":
        bad.append("kind")
    return bad


def judge(rows: list[dict], tf_max: float = TF_MAX_S) -> dict:
    out: dict = {"rows": len(rows), "agent_own": 0, "violations": {}, "examples": []}
    for r in rows:
        if r.get("src") == "agent":
            out["agent_own"] += 1
            continue
        for k in judge_row(r, tf_max):
            out["violations"][k] = out["violations"].get(k, 0) + 1
            if len(out["examples"]) < 5:
                out["examples"].append({"t": r["t"], "why": k, "src": r.get("src")})
    out["ok"] = not out["violations"]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--tf-max", type=float, default=TF_MAX_S)
    a = ap.parse_args(argv)
    rows = [json.loads(line) for line in open(a.log, encoding="utf-8") if line.strip()]
    res = judge(rows, a.tf_max)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
