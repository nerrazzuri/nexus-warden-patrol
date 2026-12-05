#!/usr/bin/env python3
"""E-P0-GLOC step 3: run T1-T6 on a query set (make_queries.py) against one map. Research only.

Every method = CANDIDATE GENERATOR; all candidates then go through the SAME 3D verification (small_gicp GICP 1.0 ->
0.3 m, 3D inlier fraction @0.2 m, ambiguity = best distinct alternative (> 2 m / 20 deg) / best). The refined best
pose of every method is ALSO put through the unchanged production 2D check (prior_verify.GlobalLocVerifier.verify),
so the four stages (candidates / registration / 2D check / final gate) can be told apart in evaluate.py.

  T1  production 2D: globalloc.Matcher.search on the production wall layer + decide()   [production code]
  T2  multi-height-band BEV FFT correlation, 5-degree steps, top-12 (reloc_bench.correlate) [research PROXY]
  T3  2.5D max-height grid matching (masked SSD via FFT, 0.3 m, 5-degree steps), top-12   [research PROXY]
  T4  3D multi-candidate registration: T2 top-12 + KISS-Matcher(+Quatro) whole map -> GICP [candidates: proxy+upstream]
  T5  3D-BBS branch-and-bound on a hierarchical voxel map (upstream KOKIAOKI/3d_bbs CPU)    [upstream]
  T6  place descriptor + 3D verification: Scan Context (upstream, CC BY-NC-SA, research only) top-5 against a
      1 m grid of map-made scans + KISS-Matcher whole map -> GICP                          [upstream]
      (MapClosures was the first choice; on the sparse Super-LIO maps it returns ~no closures even for an
       identical map crop -> kept behind --mapclosures as T6mc, documented as not applicable)
Query forms: S (single scan) and L (3 s local map); both are run unless --qform says otherwise.
"""
from __future__ import annotations

import argparse, json, math, struct, subprocess, time
from pathlib import Path

import numpy as np

import common as C
from prod2d import Prod2D, wall_points

BBS_CLI = Path("/media/liang/E/navbench-wt/build/bbs_cli")
RES3 = 0.3
HCAP = 2.5          # T3: elevation = max height above local ground among points <= HCAP (ceiling removed)


# ------------------------------------------------------------------ T3 (proxy): 2.5D height grids
class Elev:
    def __init__(self, m: C.Map):
        P = m.P3
        lo = m.origin
        self.lo, self.shape = lo, tuple(np.ceil((P[:, :2].max(0) + 2 - lo) / RES3).astype(int))
        ij = np.floor((P[:, :2] - lo) / RES3).astype(int)
        ok = (ij >= 0).all(1) & (ij[:, 0] < self.shape[0]) & (ij[:, 1] < self.shape[1])
        ij, z = ij[ok], P[ok, 2]
        gi = np.clip(np.floor((lo + (ij + 0.5) * RES3 - m.origin) / C.RB.RES).astype(int), 0, np.array(m.G.shape) - 1)
        h = z - m.G[gi[:, 0], gi[:, 1]]
        low = h <= HCAP                        # drop ceilings / canopies: they saturate a max-height grid indoors
        h = np.clip(h[low], 0.0, HCAP)
        H = np.full(self.shape, -1.0)
        np.maximum.at(H, (ij[low, 0], ij[low, 1]), h)
        self.M = (H >= 0).astype(np.float64)
        Hm = np.where(H >= 0, H, 0.0)
        self.R = int(math.ceil(30.0 / RES3))
        self.K = 2 * self.R + 1
        self.fs = (self.shape[0] + self.K - 1, self.shape[1] + self.K - 1)
        f = lambda A: np.fft.rfft2(A, s=self.fs)  # noqa: E731
        self.FM, self.FMh, self.FMh2 = f(self.M), f(self.M * Hm), f(self.M * Hm * Hm)
        self.gx = lo[0] + (np.arange(self.shape[0]) + 0.5) * RES3
        self.gy = lo[1] + (np.arange(self.shape[1]) + 0.5) * RES3
        self.valid = np.array([[m.floor_free(x, y) for y in self.gy] for x in self.gx])

    def search(self, Q, yaws=np.arange(-180, 180, 5.0), topk=12, sigma=0.6):   # sigma chosen on synthetic map scans only
        h = np.clip(Q[:, 2] + C.HS, 0.0, HCAP)
        keep = (np.hypot(Q[:, 0], Q[:, 1]) <= 30.0) & (Q[:, 2] + C.HS <= HCAP)
        Q, h = Q[keep], h[keep]
        R, K = self.R, self.K
        out = []
        for yaw in yaws:
            c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
            rr = Q[:, :2] @ np.array([[c, s], [-s, c]])
            kij = np.floor(rr / RES3).astype(int) + R
            ok = (kij >= 0).all(1) & (kij < K).all(1)
            Hq = np.full((K, K), -1.0)
            np.maximum.at(Hq, (kij[ok, 0], kij[ok, 1]), h[ok])
            Mq = (Hq >= 0).astype(np.float64)
            Hq = np.where(Hq >= 0, Hq, 0.0)
            nq = max(Mq.sum(), 1.0)
            g = lambda A: np.fft.rfft2(A[::-1, ::-1], s=self.fs)  # noqa: E731
            cut = lambda F: np.fft.irfft2(F, s=self.fs)[R:R + self.shape[0], R:R + self.shape[1]]  # noqa: E731
            ov = cut(self.FM * g(Mq))
            ssd = cut(self.FM * g(Mq * Hq * Hq)) + cut(self.FMh2 * g(Mq)) - 2 * cut(self.FMh * g(Mq * Hq))
            msd = np.maximum(ssd, 0) / np.maximum(ov, 1.0)
            sc = (ov / nq) * np.exp(-msd / sigma ** 2)
            sc[~self.valid] = -1
            out.append(sc)
        A = np.stack(out)
        hyps = []
        for flat in np.argsort(A.ravel())[::-1]:
            k, i, j = np.unravel_index(flat, A.shape)
            x, y, yw = float(self.gx[i]), float(self.gy[j]), float(yaws[k])
            if all(math.hypot(x - q[0], y - q[1]) > 2.0 or abs(C.wrap(yw - q[2])) > 20 for q in hyps):
                hyps.append((x, y, yw, float(A[k, i, j])))
            if len(hyps) >= topk:
                break
        return hyps


# ------------------------------------------------------------------ T6: MapClosures + KISS keyframes
def keyframes(m: C.Map, step=5.0):
    from nexwar_localizer.frames import Frames
    Lm = np.array(Frames.load(m.dir / "frames.json").level_matrix())
    path = np.array(json.load(open(m.dir / "coverage.json"))["path"], float)
    path = (np.c_[path, np.zeros(len(path))] @ Lm.T)[:, :2]
    kfs, acc = [path[0]], 0.0
    for i in range(1, len(path)):
        acc += float(np.linalg.norm(path[i] - path[i - 1]))
        if acc >= step:
            kfs.append(path[i])
            acc = 0.0
    return np.array(kfs)


class MC:
    def __init__(self, m: C.Map, kfs, r=25.0):
        from map_closures.map_closures import MapClosures
        from scipy.spatial import cKDTree
        self.mc = MapClosures()
        tree = cKDTree(m.P3[:, :2])
        self.Tref, n = [], 0
        for k in kfs:
            idx = tree.query_ball_point(k, r)
            if len(idx) < 500:
                continue
            gz = m.ground(k[0], k[1])
            T = np.eye(4)
            T[:3, 3] = [k[0], k[1], gz + C.HS]
            self.mc.get_closures(n, C.apply(C.inv(T), m.P3[idx]).astype(np.float64))
            self.Tref.append(T)
            n += 1
        self.n = n
        self.next_id = n + 3                   # upstream skips the 3 most recent ids

    def query(self, Q, k=5):
        qid = self.next_id
        self.next_id += 1
        cl = self.mc.get_top_k_closures(qid, Q.astype(np.float64), 200)
        out = []
        for c in cl:
            if c.source_id >= self.n:          # only map submaps (never earlier queries: no leakage)
                continue
            P = np.asarray(c.pose)
            out.append((int(c.number_of_inliers), self.Tref[c.source_id] @ C.inv(P), self.Tref[c.source_id] @ P))
            if len(out) >= k:
                break
        return out


def bbs_run(m: C.Map, Qs, tag, out: Path, threads=4, res=1.0, levels=6, pct=0.5, tmo_ms=20000, rp_deg=2.0):
    mp = out / f"bbs_map_{tag}.bin"
    if not mp.exists():
        mp.write_bytes(C.voxel(m.P3, 0.2).astype(np.float32).tobytes())
    qp = out / f"bbs_q_{tag}.bin"
    with qp.open("wb") as f:
        for Q in Qs:
            Qv = C.voxel(Q[np.hypot(Q[:, 0], Q[:, 1]) <= 40.0], 0.5).astype(np.float32)
            f.write(struct.pack("<i", len(Qv)))
            f.write(Qv.tobytes())
    t0 = time.time()
    p = subprocess.run([str(BBS_CLI), str(mp), str(qp), str(res), str(levels), str(pct), str(tmo_ms), str(threads),
                        str(rp_deg)], capture_output=True, text=True)
    rows = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    (out / f"bbs_{tag}.stderr.txt").write_text(p.stderr[-4000:])
    qp.unlink()
    return rows, time.time() - t0


def verify3d(m: C.Map, Q, cands):
    """cands: list of 4x4 initial poses -> sorted [(inlier, T)], best, amb"""
    sols = [m.refine(Q, T0)[::-1] for T0 in cands]
    sols = [(inl, T) for inl, T in sols]
    sols.sort(key=lambda s: -s[0])
    if not sols:
        return None
    b = sols[0]
    alt = [s for s in sols[1:] if C.pose_err(s[1], b[1])[0] > 2.0 or C.pose_err(s[1], b[1])[1] > 20.0]
    amb = alt[0][0] / b[0] if alt and b[0] > 0 else None
    return {"inlier": round(b[0], 3), "amb": None if amb is None else round(amb, 3), "T": b[1],
            "best": [round(v, 3) for v in C.T_xyyaw(b[1])], "n": len(sols),
            "sols": [[round(s[0], 3), *[round(v, 2) for v in C.T_xyyaw(s[1])]] for s in sols[:12]]}


def T_of(x, y, yaw_deg, m):
    return C.RB.pose_T(x, y, m.ground(x, y) + C.HS, yaw_deg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--queries", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--methods", default="T1,T2,T3,T4,T5,T6")
    ap.add_argument("--qform", default="S,L")
    ap.add_argument("--kf", action="store_true", help="also KISS-Matcher keyframe submaps in T6 (slow)")
    ap.add_argument("--mapclosures", action="store_true",
                    help="also MapClosures (T6mc); on the sparse Super-LIO maps it returns ~no closures (E-P0 smoke)")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    import kiss_matcher
    meths = a.methods.split(",")
    a.out.mkdir(parents=True, exist_ok=True)
    meta = [json.loads(x) for x in open(a.queries / "queries.jsonl")]
    z = np.load(a.queries / "queries.npz", allow_pickle=True)
    if a.limit:
        meta = meta[:a.limit]
    tl = {}
    t0 = time.time()
    m = C.Map(a.map)
    tl["map_s"] = time.time() - t0
    t0 = time.time()
    p2 = Prod2D(a.map)
    tl["prod2d_s"] = time.time() - t0
    el = None
    if "T3" in meths:
        t0 = time.time()
        el = Elev(m)
        tl["elev_s"] = time.time() - t0
    kiss_whole = C.voxel(m.P3, 0.2)
    kfs = keyframes(m)
    mc = sc = None
    if "T6" in meths:
        # Scan Context (upstream gisbi-kim/scancontext_tro, CC BY-NC-SA: research comparison only) database of
        # map-made scans on a 1 m free-floor grid, exactly as reloc_bench R04
        t0 = time.time()
        sc = C.RB.load_sc()
        xs = np.arange(m.gx[0], m.gx[-1], 1.0)
        ys = np.arange(m.gy[0], m.gy[-1], 1.0)
        descs, dbpos = [], []
        for x in xs:
            for y in ys:
                if not m.floor_free(x, y):
                    continue
                V = m.visible(x, y)
                if V is None or len(V) < 200:
                    continue
                descs.append(C.RB.sc_desc(sc, C.RB.to_sensor(V, x, y, m.ground(x, y) + C.HS, 0.0)))
                dbpos.append((float(x), float(y)))
        scdb = np.stack(descs)
        tl["scancontext_db_s"] = time.time() - t0
        tl["scancontext_db_n"] = len(dbpos)
    if a.mapclosures:
        t0 = time.time()
        mc = MC(m, kfs)
        tl["mapclosures_db_s"] = time.time() - t0
    sub = None
    if a.kf:
        from scipy.spatial import cKDTree
        tree = cKDTree(m.P3[:, :2])
        sub = [C.voxel(m.P3[tree.query_ball_point(k, 25.0)], 0.2) for k in kfs]
    print(json.dumps({"setup": {k: round(v, 1) for k, v in tl.items()}, "keyframes": len(kfs),
                      "mc_submaps": None if mc is None else mc.n}), flush=True)

    for form in a.qform.split(","):
        Qs = [np.asarray(z[form][q["q"]], float) for q in meta]
        bbs = None
        if "T5" in meths:
            bbs, bbs_wall = bbs_run(m, Qs, form, a.out)
            tl[f"bbs_{form}_wall_s"] = bbs_wall
        rows = []
        for qi, (q, Q) in enumerate(zip(meta, Qs)):
            row = {"q": q["q"], "form": form, "t": q["t"], "ref2d": q["ref2d"], "Tref": q["Tref"], "n_pts": int(len(Q))}
            pts = wall_points(Q)
            p2._memo.clear()                     # 2D search cache is per query (never reused across queries)
            row["wall_pts"] = len(pts)
            H, tt, nat = {}, {}, {}
            if "T1" in meths:
                t1 = time.time()
                cands, best, why = p2.search(pts)
                tt["T1"] = time.time() - t1
                H["T1"] = [T_of(c.x, c.y, math.degrees(c.yaw), m) for c in cands]
                nat["T1"] = {"accept": best is not None, "why": why[:80],
                             "top": [[round(c.x, 2), round(c.y, 2), round(math.degrees(c.yaw), 1), round(c.fit, 3)]
                                     for c in cands[:6]]}
            if "T2" in meths or "T4" in meths:
                t1 = time.time()
                h2, _ = C.RB.correlate(m, Q, np.arange(-180, 180, 5.0))
                tt["T2"] = time.time() - t1
                H["T2"] = [T_of(x, y, yw, m) for (x, y, yw, *_r) in h2]
                nat["T2"] = {"top": [[round(x, 2), round(y, 2), yw, round(s, 3)] for (x, y, yw, s) in h2[:6]]}
            if "T3" in meths:
                t1 = time.time()
                h3 = el.search(Q)
                tt["T3"] = time.time() - t1
                H["T3"] = [T_of(x, y, yw, m) for (x, y, yw, *_r) in h3]
                nat["T3"] = {"top": [[round(x, 2), round(y, 2), yw, round(s, 3)] for (x, y, yw, s) in h3[:6]]}
            if "T4" in meths:
                t1 = time.time()
                kc = kiss_matcher.KISSMatcherConfig(0.2)
                kc.use_quatro = True
                sol = kiss_matcher.KISSMatcher(kc).estimate(C.voxel(Q, 0.2), kiss_whole)
                Tk = np.eye(4)
                Tk[:3, :3], Tk[:3, 3] = np.asarray(sol.rotation), np.asarray(sol.translation).ravel()
                tt["T4"] = tt.get("T2", 0.0) + time.time() - t1
                H["T4"] = list(H["T2"]) + [Tk]
            if "T5" in meths and bbs is not None and qi < len(bbs):
                b = bbs[qi]
                Tb = np.array(b["T"]).reshape(4, 4)
                tt["T5"] = b["ms"] / 1000.0
                H["T5"] = [Tb] if b["ok"] else []
                nat["T5"] = {"ok": b["ok"], "score_pct": b["score_pct"], "timeout": b["timeout"],
                             "pose": [round(v, 2) for v in C.T_xyyaw(Tb)]}
            if "T6" in meths:
                t1 = time.time()
                dist, shift = C.RB.sc_dist_shift(C.RB.sc_desc(sc, Q), scdb)
                order = np.argsort(dist)[:5]
                h6 = [(dbpos[k][0], dbpos[k][1], C.wrap(C.RB.SC_SIGN * shift[k] * 6.0), float(dist[k])) for k in order]
                kc6 = kiss_matcher.KISSMatcherConfig(0.2)
                kc6.use_quatro = True
                s6 = kiss_matcher.KISSMatcher(kc6).estimate(C.voxel(Q, 0.2), kiss_whole)
                Tk6 = np.eye(4)
                Tk6[:3, :3], Tk6[:3, 3] = np.asarray(s6.rotation), np.asarray(s6.translation).ravel()
                tt["T6"] = time.time() - t1
                H["T6"] = [T_of(x, y, yw, m) for (x, y, yw, _d) in h6] + [Tk6]
                nat["T6"] = {"sc_top": [[round(x, 2), round(y, 2), round(yw, 1), round(d, 3)] for (x, y, yw, d) in h6]}
            if mc is not None:
                t1 = time.time()
                cl = mc.query(Q)
                tt["T6mc"] = time.time() - t1
                H["T6mc"] = [T for _, T, _ in cl]          # convention: closure.pose maps reference -> query
                nat["T6mc"] = {"inliers": [n for n, _, _ in cl]}
            if sub is not None:
                t1 = time.time()
                kres = []
                Qv = C.voxel(Q, 0.2)
                for tgt in sub:
                    if len(tgt) < 500:
                        continue
                    km = kiss_matcher.KISSMatcher(kiss_matcher.KISSMatcherConfig(0.2))
                    s_ = km.estimate(Qv, tgt)
                    T = np.eye(4)
                    T[:3, :3], T[:3, 3] = np.asarray(s_.rotation), np.asarray(s_.translation).ravel()
                    kres.append((km.get_num_final_inliers(), T))
                kres.sort(key=lambda zz: -zz[0])
                H["T6k"] = [T for _, T in kres[:3]]
                tt["T6k"] = time.time() - t1
            for k, cands in H.items():
                t1 = time.time()
                v = verify3d(m, Q, cands)
                r = {"cands": [[round(c, 2) for c in C.T_xyyaw(T)] for T in cands[:12]], "t_cand_s": round(tt.get(k, 0.0), 2)}
                if v is not None:
                    T = v.pop("T")
                    r.update(v)
                    r["t_verify_s"] = round(time.time() - t1, 2)
                    t2 = time.time()
                    x, y, yw = C.T_xyyaw(T)
                    r["prod2d"] = p2.verify(pts, (x, y, math.radians(yw)))
                    r["t_prod2d_s"] = round(time.time() - t2, 2)
                if k in nat:
                    r["native"] = nat[k]
                row[k] = r
            # production 2D check at the REFERENCE pose itself (is the correct pose acceptable to the 2D check?)
            xr, yr, ywr = q["ref2d"]
            row["prod2d_at_ref"] = p2.verify(pts, (xr, yr, math.radians(ywr)))
            # 3D inlier at the reference (refined from it): denominator of the 3D distinctiveness probe
            Tr_, inl_r = m.refine(Q, np.array(q["Tref"]))
            row["ref3d"] = {"inlier": round(inl_r, 3), "refined_shift": [round(v, 3) for v in C.pose_err(Tr_, np.array(q["Tref"]))]}
            rows.append(row)
            print(form, qi, {k: (row[k].get("inlier"), row[k].get("best")) for k in H}, row["prod2d_at_ref"]["fit"],
                  row["prod2d_at_ref"]["ok"], flush=True)
        with (a.out / f"rows_{form}.jsonl").open("w") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (a.out / "setup.json").write_text(json.dumps({"map": str(a.map), "queries": str(a.queries), "methods": meths,
                                                   "timing_setup_s": {k: round(v, 2) for k, v in tl.items()},
                                                   "keyframes": len(kfs)}, indent=1))


if __name__ == "__main__":
    main()
