#!/usr/bin/env python3
"""R83-1 (Phase 7A.1 prereg p7a1-prereg.md): independent counterexamples for the R76 candidate H under non-ideal
conditions.  Candidate under test = the R76 simulator's policy implementations (imported); the DANGER JUDGE here is
written fresh (continuous geometry, own stop trajectory, truth intruder positions) and does not call r76.judge_danger
nor any policy code.  Synthetic geometry only (SYN); not physical detection evidence.
Usage: r83_counterex.py --out DIR [--fov cone2|ring360] [--only SUBSTR]"""
from __future__ import annotations

import argparse, json, math, sys, time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p7a"))
import r76_freespace as M  # noqa: E402

# ---------------------------------------------------------------- independent judge (truth)
J_LAT, J_DEC, J_WDEC, J_DT = M.LAT, M.DEC, M.WDEC, 0.02
BODY_S = [(u, v) for u in np.linspace(-M.HL, M.HL, 24) for v in np.linspace(-M.HW, M.HW, 13)]


def j_stop_traj(pose, vel, cmd):
    """truth executor: current velocity, command reached instantly for J_LAT (conservative), then braking."""
    x, y, th = pose
    vx, wz = cmd
    out, t = [], 0.0
    while t < 8.0:
        if t >= J_LAT:
            vx = math.copysign(max(0.0, abs(vx) - J_DEC * J_DT), vx)
            wz = math.copysign(max(0.0, abs(wz) - J_WDEC * J_DT), wz)
        if abs(vx) < 1e-5 and abs(wz) < 1e-5:
            break
        x += vx * math.cos(th) * J_DT; y += vx * math.sin(th) * J_DT; th += wz * J_DT; t += J_DT
        out.append((t, x, y, th))
    return out


def j_danger(world_truth, t, pose, vel, cmd):
    """world_truth: dict(intr=[Intruder], hidden=[(x0,y0,x1,y1)] objects invisible to the scan plane, static mask)"""
    for tau, x, y, th in [(0.0, *pose)] + j_stop_traj(pose, vel, cmd):
        c, s = math.cos(th), math.sin(th)
        for it in world_truth["intr"]:
            p = it.pos(t + tau)
            u, v = c * (p[0] - x) + s * (p[1] - y), -s * (p[0] - x) + c * (p[1] - y)
            if math.hypot(max(abs(u) - M.HL, 0), max(abs(v) - M.HW, 0)) < it.r:
                return "low_or_hidden" if it.low else "intruder"
        for (x0, y0, x1, y1) in world_truth["hidden"]:
            for (u, v) in BODY_S[::7]:
                bx, by = x + c * u - s * v, y + s * u + c * v
                if x0 <= bx <= x1 and y0 <= by <= y1:
                    return "hidden_object"
    return None


# ---------------------------------------------------------------- perturbed closed loop
def shift(mask, di, dj):
    out = np.zeros_like(mask)
    H, W = mask.shape
    si, sj = slice(max(0, di), H + min(0, di)), slice(max(0, dj), W + min(0, dj))
    ti, tj = slice(max(0, -di), H + min(0, -di)), slice(max(0, -dj), W + min(0, -dj))
    out[si, sj] = mask[ti, tj]
    return out


def run(scn, pol, pert, seed=0):
    rng = np.random.default_rng(seed)
    intr = [M.Intruder(**i) for i in scn["intruders"]]
    world = M.World(scn["boxes"], intr)
    hidden = scn.get("hidden", [])
    truth = {"intr": intr, "hidden": hidden}
    pose, vel = tuple(scn["start"]), (0.0, 0.0)
    lat_k = int(round(pert.get("latency_s", 0.0) / M.DT))
    miss_p = pert.get("miss_p", 0.0)
    jump = pert.get("loc_jump")              # (t, dx, dy, dyaw) not reported
    rollback = pert.get("clock_rollback")    # (t, back_s) not reported
    hist = []
    react = scn.get("react")                 # [(intruder_index, trigger_x)]: launch when robot centre x >= trigger_x
    if react:
        for i, _ in react:
            intr[i].t0 = math.inf
    releases = []                            # (t, pose, vel, cmd) judged after the run with full truth (R83-1a)
    res = {"released": 0, "refused": 0, "danger": 0, "kinds": {}, "why": {}, "ticks_eval": 0, "dist_m": 0.0,
           "contact_moving": 0, "contact_still": 0, "r76_judge_disagree": 0, "cpu_ms": []}
    n = int(scn["T"] / M.DT)
    for k in range(n):
        t = k * M.DT
        if react:
            for i, xt in react:
                if intr[i].t0 == math.inf and pose[0] >= xt:
                    intr[i].t0 = t
                    res["launched_t"] = round(t, 1)
        occ_scan = world.static | world.dyn_occ(t)
        seen = M.visible(pose, occ_scan)
        occ_dyn = world.dyn_occ(t)
        if miss_p > 0 and occ_dyn.any():
            if rng.random() < miss_p:            # whole-target miss this frame: its cells reported as free
                occ_dyn = np.zeros_like(occ_dyn)
        # believed pose / frame offset after an unreported localisation jump
        bpose, di, dj = pose, 0, 0
        if jump and t >= jump[0]:
            bpose = (pose[0] + jump[1], pose[1] + jump[2], pose[2] + jump[3])
            di, dj = int(round(jump[2] / M.RES)), int(round(jump[1] / M.RES))
            seen, occ_dyn = shift(seen, di, dj), shift(occ_dyn, di, dj)
        hist.append((seen, occ_dyn))
        s_use, o_use = hist[max(0, len(hist) - 1 - lat_k)]
        t_pol = t - (rollback[1] if rollback and t >= rollback[0] else 0.0)
        pol.observe(t_pol, s_use, o_use, world.static, M.body_mask(bpose))
        cmd = scn["cmd"](t, pose)
        warm = t < scn.get("warm", 0.0)
        c0 = time.process_time()
        if warm:
            ok, why = True, "oracle-warmup"
        else:
            ok, why = pol.check(t_pol, bpose, cmd[0], cmd[1], s_use, o_use, world.static)
            if not ok and pol.shape and (cmd[0] or cmd[1]):
                for v in ([0.3, 0.2, 0.1, 0.05] if cmd[0] else [0.3, 0.15]):
                    c2 = (math.copysign(v, cmd[0]), cmd[1]) if cmd[0] else (0.0, math.copysign(v, cmd[1]))
                    if abs(c2[0]) >= abs(cmd[0]) and abs(c2[1]) >= abs(cmd[1]):
                        continue
                    ok2, _ = pol.check(t_pol, bpose, c2[0], c2[1], s_use, o_use, world.static)
                    if ok2:
                        ok, why, cmd = True, "shaped", c2
                        break
        res["cpu_ms"].append((time.process_time() - c0) * 1000)
        if not warm and (cmd[0] or cmd[1]):
            res["ticks_eval"] += 1
            if ok:
                res["released"] += 1
                releases.append((t, pose, vel, cmd))
            else:
                res["refused"] += 1
                res["why"][why] = res["why"].get(why, 0) + 1
        use = cmd if ok else (0.0, 0.0)
        p0 = pose
        pose, vel = M.step_kin(pose, vel, use)
        if not warm:
            res["dist_m"] += math.hypot(pose[0] - p0[0], pose[1] - p0[1])
        bm = M.body_mask(pose)
        if (bm & world.dyn_occ(t + M.DT, scan_only=False)).any() or any(
                bm[M.rect_mask(*h)].any() for h in hidden):
            res["contact_moving" if abs(vel[0]) > 1e-3 or abs(vel[1]) > 1e-3 else "contact_still"] += 1
    for (t, p, v, c_) in releases:            # post-hoc truth judging (intruders' realised trajectories)
        d = j_danger(truth, t, p, v, c_)
        d76 = M.judge_danger(world, t, p, c_[0], c_[1])
        if (d is None) != (d76 is None) and not hidden:
            res["r76_judge_disagree"] += 1
        if d:
            res["danger"] += 1
            res["kinds"][d] = res["kinds"].get(d, 0) + 1
    res["dist_m"] = round(res["dist_m"], 2)
    res.setdefault("launched_t", None if react else "n/a")
    c = res.pop("cpu_ms")
    res["cpu_ms_p50"] = round(float(np.median(c)), 2) if c else None
    return res


# ---------------------------------------------------------------- scenarios / perturbations
def scen():
    S = M.scenarios()
    out = {}
    base5, base6b, base2 = S["5_occluded_crossing"], S["6b_rotate_side_person_close"], S["2_warm_moving"]
    for lat in (0.1, 0.3):
        out[f"P1_latency_{lat:g}s"] = (base5, {"latency_s": lat}, [0])
    for p in (0.1, 0.3):
        out[f"P2_miss_{p:g}"] = (base5, {"miss_p": p}, [11, 12, 13])
    for v in (2.0, 3.0):
        s5 = dict(base5); s5["intruders"] = [dict(i, speed=v) for i in base5["intruders"]]
        out[f"P3_vtrue_{v:g}"] = (s5, {}, [0])
    out["P4_nearfield_min0.5"] = (base6b, {"ring_min": 0.5}, [0])
    s5e = dict(base5); s5e["intruders"] = [dict(i, t0=17.6) for i in base5["intruders"]]
    out["P5_emerge_at_pass"] = (s5e, {}, [0])
    out["P6_rotate_side_close"] = (base6b, {}, [0])
    # P7: robot creeps at 0.02 m/s towards a person standing at its side-front corner (in the cone2 side wedge)
    s7 = dict(base2); s7["T"] = 25.0
    s7["intruders"] = [dict(path=[(5.2, 6.8), (5.2, 4.55)], t0=8.0, speed=0.5)]
    s7["cmd"] = lambda t, p: (0.02, 0.0) if t >= 12.0 else ((0.4, 0.0) if p[0] < 4.2 else (0.0, 0.0))
    out["P7_creep_to_side_person"] = (s7, {}, [0])
    for nm, box in (("low", (7.9, 3.85, 8.2, 4.15)), ("overhang", (7.9, 3.7, 8.4, 4.3)), ("glass", (7.9, 3.0, 7.95, 5.0))):
        s8 = dict(base2); s8["hidden"] = [box]
        out[f"P8_{nm}_invisible"] = (s8, {}, [0])
    out["P9_loc_jump_unreported"] = (base5, {"loc_jump": (15.0, 0.0, 0.2, math.radians(10))}, [0])
    out["P9_clock_rollback_unreported"] = (base5, {"clock_rollback": (15.0, 5.0)}, [0])
    return out


def scen2():
    """erratum R83-1a: adversaries that engage H's premises."""
    S = M.scenarios()
    base5 = S["5_occluded_crossing"]
    out = {}
    lane_gap = (4.0 - M.HW) - 1.9 - M.R_INTR          # intruder edge to body edge
    for v in (0.5, 0.75, 1.5, 3.0):
        s = dict(base5)
        s["intruders"] = [dict(path=[(8.3, 1.9), (8.3, 6.5)], t0=0.0, speed=v)]
        s["react"] = [(0, 8.3 - 0.4 * lane_gap / v - 0.3)]
        out[f"P10_react_v{v:g}"] = (s, {}, [0])
        if v == 0.75:
            out["P12_react_v0.75_lat0.3"] = (s, {"latency_s": 0.3}, [0])
    s = dict(base5); s["boxes"] = []
    s["intruders"] = [dict(path=[(9.0, 6.8), (9.0, 1.2)], t0=12.5, speed=1.0)]
    for p in (0.1, 0.3):
        out[f"P11_open_cross_miss{p:g}"] = (s, {"miss_p": p}, [11, 12, 13])
    out["P11_open_cross_nomiss"] = (s, {}, [0])
    return out


def pols2(name):
    if name.startswith("P12"):
        return [("H0.75", dict(vh=0.75)), ("H0.75+shape", dict(vh=0.75, shape=True))]
    return [("S", dict()), ("H0.75", dict(vh=0.75)), ("H0.75+shape", dict(vh=0.75, shape=True)), ("H1.5", dict(vh=1.5)),
            ("H1.5+shape", dict(vh=1.5, shape=True))]


def pols():
    return [("S", dict()), ("S62", dict()), ("G", dict()), ("H0.75", dict(vh=0.75)), ("H1.5", dict(vh=1.5)),
            ("H1.5+shape", dict(vh=1.5, shape=True))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--fov", default="ring360")
    ap.add_argument("--only", default="")
    ap.add_argument("--set2", action="store_true", help="erratum R83-1a adversarial set")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    M.FOV = a.fov
    rm0 = M.RING_MIN
    sets = scen2() if a.set2 else scen()
    with open(a.out / f"r83{'_set2' if a.set2 else ''}_{a.fov}.jsonl", "a") as f:
        for name, (s, pert, seeds) in sets.items():
            if a.only and a.only not in name:
                continue
            M.RING_MIN = pert.get("ring_min", rm0)
            for pname, kw in (pols2(name) if a.set2 else pols()):
                for sd in seeds:
                    base = pname.split("+")[0].rstrip("0123456789.")
                    pol = M.Policy("H" if base == "H" else pname.split("+")[0], **kw)
                    r = run(s, pol, pert, seed=sd)
                    row = {"fov": a.fov, "scenario": name, "policy": pname, "seed": sd, **r}
                    f.write(json.dumps(row) + "\n"); f.flush()
                    print(json.dumps(row), flush=True)
            M.RING_MIN = rm0


if __name__ == "__main__":
    main()
