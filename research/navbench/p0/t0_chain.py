#!/usr/bin/env python3
"""E-P0-GLOC T0: the PRODUCTION relocalisation chain on real bag slices (research harness, production code unchanged).

Per query (make_queries.py output, same queries as T1-T6):
  init source (production paths):
    auto   production auto-find: globalloc.Matcher.search on the production wall layer of the query scan, then
           decide(soft=True) (runtime._global_find); rejected -> chain stops here (stage "candidates/2D")
    prior3 operator prior: reference pose + 3 m offset (fixed per-query direction) + 15 deg heading error
           (inside HUMAN_PRIOR_M = 5 m)
    ref0   reference pose itself (sanity of frames / Super-LIO on that slice; first queries only)
  engine  Super-LIO relocation_node, field build f89f48d (NEXWAR_SUPERLIO_ROOT install, read-only), production
          config deploy/superlio/nexwar.yaml, via nexwar_localizer.replay.run_superlio at 1x on a slice
          [t_q - 1 s, t_q + 30 s] (NDT+ICP from a 3 m prior takes ~10 s on the desktop) of the query bag (front lidar + IMU only), isolated ROS domain
  trust   first converged pose: production MapFit quality (slio_frames / SLIO_QUALITY scorer) and the production
          2D check (prior_verify.GlobalLocVerifier.verify) on the production wall layer of the scan at that time
  compare reference pose (window registration, NOT independent truth) at the same receive time

Caveat (documented): the queries come from MOVING segments; relocation_node accumulates 10 frames without motion
compensation, while on the robot relocalisation normally starts standing still -> T0 here is pessimistic.
"""
from __future__ import annotations

import argparse, json, math, os, re, shutil, subprocess, sys, time
from pathlib import Path

import numpy as np

import common as C
from prod2d import Prod2D, wall_points
from nexwar_agent import globalloc as G

REPO = C.ROOT
sys.path.insert(0, str(REPO / "tools"))
import bag_slice as BS  # noqa: E402

SLIO_ROOT = Path(os.environ.get("NEXWAR_SUPERLIO_ROOT", "/home/liang/d1max-superlio/f89f48d-8ff747753336"))
SLIO_CFG = REPO / "deploy" / "superlio" / "nexwar.yaml"
TOPICS = ["/front_lidar", "/front_lidar/imu"]


def ref_fn(refdir: Path):
    od = np.load(refdir / "odom.npz")
    T, O = od["t"], od["O"]
    V = [w for w in (json.loads(x) for x in open(refdir / "windows.jsonl")) if w["valid"]]
    mids = np.array([w["mid"] for w in V])

    def at(t_ns):
        k = int(np.argmin(np.abs(T - t_ns)))
        if abs(T[k] - t_ns) > 1.5e8:
            return None
        w = V[int(np.argmin(np.abs(mids - k)))]
        if not (w["idx0"] <= k <= w["idx1"]):
            return None
        return np.array(w["T"]) @ C.inv(O[w["mid"]]) @ O[k]
    return at


def slice_bag(src: Path, out: Path, t0_ns: int, t1_ns: int):
    BS.slice_db(BS._src(src), out, t0_ns, t1_ns, TOPICS)
    r = subprocess.run(["bash", "-c", f"source /opt/ros/humble/setup.bash && ros2 bag reindex {out} -s sqlite3"],
                       capture_output=True, text=True)
    if not (out / "metadata.yaml").exists():
        raise RuntimeError("reindex failed: " + r.stderr[-500:])


def stamp_offset(sl: Path):
    """receive time - header stamp of the first lidar message (bags record the sensor clock in headers)"""
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    with AnyReader([sl], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cs = [c for c in rd.connections if c.topic == "/front_lidar"]
        for c, t, raw in rd.messages(connections=cs):
            h = rd.deserialize(raw, c.msgtype).header.stamp
            return t / 1e9 - (h.sec + h.nanosec * 1e-9)
    return None


LOAD_MAX = 12.0          # 1-min load average (28 cores) above which a real-time Super-LIO run is not started


def busy():
    """other heavy work on the box (X2_Movement eval) or high load -> do not start a real-time replay"""
    la = float(open("/proc/loadavg").read().split()[0])
    x2 = subprocess.run(["pgrep", "-f", "mj_eval.py"], capture_output=True, text=True).stdout.strip()
    return la, bool(x2)


def wait_quiet():
    waited = 0
    while True:
        la, x2 = busy()
        if la < LOAD_MAX and not x2:
            return waited
        if waited % 600 == 0:
            print(f"load gate: load {la:.1f}, x2_eval {x2}; waiting", flush=True)
        time.sleep(30)
        waited += 30


def run_one(sl: Path, m_dir: Path, init, work: Path):
    from nexwar_localizer import replay
    from nexwar_localizer import slioloc as L
    from nexwar_localizer import superlio as S
    t0 = time.time()
    replay.run_superlio(sl, m_dir, init, work, cfg=SLIO_CFG, root=SLIO_ROOT, rate=1.0)
    wall = time.time() - t0
    log = (work / "superlio.log").read_text(errors="replace") if (work / "superlio.log").exists() else ""
    # glog: "I1206 00:33:54.498836 ... INIT start" / "... Converged Succeed! FitnessScore: x" -> (ok, fitness, compute s)
    fits, t_start = [], None
    for mm in re.finditer(r"I\d{4} (\d\d):(\d\d):(\d\d\.\d+) .*?(INIT start|Global ICP Converged (Succeed|Fail)! "
                          r"FitnessScore: ([0-9.eE+-]+))", log):
        ts = int(mm.group(1)) * 3600 + int(mm.group(2)) * 60 + float(mm.group(3))
        if mm.group(4).startswith("INIT"):
            t_start = ts
        else:
            fits.append((mm.group(5) == "Succeed", float(mm.group(6)),
                         None if t_start is None else round(ts - t_start, 2)))
    try:
        poses = S.read_odom(work / "lio_bag", "/lio/odom")
    except Exception as e:  # noqa: BLE001
        return {"wall_s": round(wall, 1), "attempts": fits, "frames": [], "err": str(e)[:200]}
    fit = L.MapFit(L.read_pcd(m_dir / L.MAP_FILE))
    frames = replay.slio_frames(poses, replay.bag_clouds_every(sl), fit, S.extrinsic(SLIO_CFG))
    return {"wall_s": round(wall, 1), "attempts": fits, "frames": frames}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--bag", type=Path, required=True, help="sqlite bag dir with /front_lidar + /front_lidar/imu")
    ap.add_argument("--ref", type=Path, required=True)
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--modes", default="auto,prior3")
    ap.add_argument("--ref0", type=int, default=3, help="also run init = reference on the first N queries")
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--scratch", type=Path, default=Path("/media/liang/E/navbench-wt/tmp-t0"))
    a = ap.parse_args()
    from nexwar_localizer.frames import Frames
    from nexwar_localizer.core import SLIO_QUALITY
    fr = Frames.load(a.map / "frames.json")
    meta = [json.loads(x) for x in open(a.queries / "queries.jsonl")][::a.every]
    z = np.load(a.queries / "queries.npz", allow_pickle=True)
    ref_at = ref_fn(a.ref)
    p2 = Prod2D(a.map)
    mount = C.mount_of(a.map)
    a.out.mkdir(parents=True, exist_ok=True)
    a.scratch.mkdir(parents=True, exist_ok=True)
    done = set()
    fo = a.out / "t0.jsonl"
    if fo.exists():
        done = {(r["q"], r["mode"]) for r in (json.loads(x) for x in open(fo))}
    rng = np.random.default_rng(7)
    dirs = rng.uniform(0, 2 * math.pi, 10000)
    print(json.dumps({"superlio_root": str(SLIO_ROOT), "cfg": str(SLIO_CFG), "queries": len(meta),
                      "quality_scale": str(SLIO_QUALITY)}), flush=True)
    for n, q in enumerate(meta):
        xr, yr, ywr = q["ref2d"]
        modes = {}
        if "auto" in a.modes:
            pts = wall_points(np.asarray(z["S"][q["q"]], float))
            try:
                cands = p2.m.search(pts)
            except G.GlobalLocError as e:
                cands = []
            best, why = G.decide(cands, soft=True)
            modes["auto"] = (None if best is None else (best.x, best.y, best.yaw),
                             {"why": why[:80], "fit": None if best is None else round(best.fit, 3),
                              "top": [[round(c.x, 2), round(c.y, 2), round(math.degrees(c.yaw), 1), round(c.fit, 3)]
                                      for c in cands[:3]]})
        if "prior3" in a.modes:
            d = dirs[q["q"]]
            modes["prior3"] = ((xr + 3 * math.cos(d), yr + 3 * math.sin(d), math.radians(ywr + 15.0)), {})
        for mtok in a.modes.split(","):            # basin sweep: p<dist m>a<deg>, e.g. p1a5 = 1 m offset, +5 deg
            mm_ = re.fullmatch(r"p([0-9.]+)a([0-9.]+)", mtok)
            if mm_:
                dd, da = float(mm_.group(1)), float(mm_.group(2))
                d = dirs[q["q"]]
                modes[mtok] = ((xr + dd * math.cos(d), yr + dd * math.sin(d), math.radians(ywr + da)), {})
        if n < a.ref0:
            modes["ref0"] = ((xr, yr, math.radians(ywr)), {})
        for mode, (init, info) in modes.items():
            if (q["q"], mode) in done:
                continue
            row = {"q": q["q"], "mode": mode, "t": q["t"], "ref2d": q["ref2d"], **info,
                   "init": None if init is None else [round(init[0], 2), round(init[1], 2), round(math.degrees(init[2]), 1)]}
            if init is None:
                row["stage"] = "auto_rejected"
            else:
                tq = int(q["t"] * 1e9)
                sl = a.scratch / f"q{q['q']}_{mode}"
                wk = a.scratch / f"w{q['q']}_{mode}"
                shutil.rmtree(sl, ignore_errors=True)
                shutil.rmtree(wk, ignore_errors=True)
                try:
                    slice_bag(a.bag, sl, tq - int(1e9), tq + int(30e9))
                    off = stamp_offset(sl)
                    row["gate_wait_s"] = wait_quiet()
                    la0 = busy()
                    r = run_one(sl, a.map, init, wk)
                    la1 = busy()
                    row["load"] = [la0[0], la1[0]]
                    row["load_contaminated"] = bool(la1[0] >= LOAD_MAX or la1[1] or la0[1])
                    row["wall_s"], row["attempts"] = r["wall_s"], r["attempts"]
                    fr_ = [f for f in r["frames"] if f.stamp > 0]
                    row["n_poses"] = len(fr_)
                    if fr_:
                        f0 = fr_[min(4, len(fr_) - 1)]            # ~0.5 s after the first published pose
                        x, y, yw = fr.to_map2d(f0.p, f0.q)
                        row["pose"] = [round(x, 3), round(y, 3), round(math.degrees(yw), 2)]
                        row["quality5"] = [round(f.quality, 3) for f in fr_[:5]]
                        row["t_first_s"] = round(fr_[0].stamp + off - q["t"], 2) if off is not None else None
                        Tr = ref_at(int((f0.stamp + off) * 1e9)) if off is not None else None
                        if Tr is not None:
                            rx, ry, ryw = C.T_xyyaw(Tr)
                            row["ref_at_pose"] = [round(rx, 3), round(ry, 3), round(ryw, 2)]
                            row["err"] = [round(math.hypot(x - rx, y - ry), 3), round(abs(C.wrap(math.degrees(yw) - ryw)), 2)]
                        # production 2D check on the scan nearest that pose time
                        tt = (f0.stamp + off) * 1e9
                        best_scan = None
                        for ts, pb in C.lidar_scans(sl, mount, every_s=0.0):
                            if best_scan is None or abs(ts - tt) < abs(best_scan[0] - tt):
                                best_scan = (ts, pb)
                        if best_scan is not None:
                            Slev, _L = C.level_scan(best_scan[1])
                            if Slev is not None:
                                row["prod2d"] = p2.verify(wall_points(Slev), (x, y, yw))
                    row["stage"] = "ran"
                except Exception as e:  # noqa: BLE001
                    row["stage"] = "error"
                    row["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                finally:
                    shutil.rmtree(sl, ignore_errors=True)
                    if wk.exists():
                        for x_ in ("superlio.log", "play.log"):
                            if (wk / x_).exists():
                                (a.out / "logs").mkdir(exist_ok=True)
                                shutil.copy(wk / x_, a.out / "logs" / f"q{q['q']}_{mode}_{x_}")
                    shutil.rmtree(wk, ignore_errors=True)
            with fo.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(q["q"], mode, row.get("stage"), row.get("err"), row.get("attempts", [])[:3],
                  (row.get("prod2d") or {}).get("ok"), flush=True)


if __name__ == "__main__":
    main()
