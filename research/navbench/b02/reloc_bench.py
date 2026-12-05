#!/usr/bin/env python3
"""E-B02-RELOC-01 (round 1, virtual queries): global relocalization candidates R01-R06 on the real maps.
Research only. Protocol: docs/research/navigation-benchmark/work/reloc-r01-r06-protocol.md.

Query = virtual scan generated from the map itself at a free-floor position (visibility per 1-degree
bearing as E-B02-DIST), expressed in a sensor frame 0.5 m above local ground with a random heading, plus
2 cm noise and 50 % random point dropout. Truth is known by construction. Virtual scans have no dynamic
objects and full vertical coverage: results are OPTIMISTIC (upper bound) for real scans.

Candidates (what produces hypotheses):
  R01  PROXY of the production pattern "relocalize from a given prior": prior = truth + N(0, 1 m) xy,
       N(0, 15 deg) yaw; local GICP only. (Production uses Super-LIO relocation_node; not run here.)
  R02  full 360-degree BEV correlation (multi-band, FFT, 5-degree step), top-12 with NMS (own code, as
       E-B02-AMB / DIST)
  R03  coarse-to-fine: 15-degree coarse, best 3 headings refined at 2.5 degrees, top-12
  R04  Scan Context, UPSTREAM python (gisbi-kim/scancontext_tro @ b463bb71, ptcloud2sc unchanged; the upstream
       distance_sc is re-implemented vectorised and checked identical on sample pairs; heading = best
       column shift). Base SC, not SC++. Licence CC BY-NC-SA 4.0: research comparison only.
       Database = map-made scans on a 1 m grid; queries are off-grid (v2; v1 leaked, see ledger).
  R05  KISS-Matcher (upstream pip kiss_matcher 1.0.2, voxel 0.2, use_quatro), query scan vs. voxelised
       whole map; its own `valid` flag is recorded but not trusted
  R06  R02 top-12 + R04 top-5 + R05 -> all refined
Verification (identical for every method; widening the search must not widen trust):
  each hypothesis -> small_gicp GICP (1.0 m then 0.3 m correspondence) -> inlier fraction @0.2 m;
  ACCEPT if best inlier >= TAU and (when the method yields >= 2 distinct refined solutions) the best
  distinct alternative (> 2 m or > 20 deg away) has inlier <= 0.9 x best.
Correct = within 0.5 m and 5 deg of truth after refinement. Top-K recall uses pre-refinement hypotheses
within 1 m / 15 deg.
"""
from __future__ import annotations

import argparse, importlib.util, json, math, sys, time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
for _p in ("packages/contract/src", "packages/localizer/src"):
    sys.path.insert(0, str(ROOT / _p))

BANDS = [(0.3, 0.9), (0.9, 1.6), (1.6, 3.0), (3.0, 8.0)]
HS = 0.5                      # sensor height above local ground
RADIUS = 30.0
RES = 0.3
TAU = 0.6
SC_SRC = Path("/media/liang/E/navbench-wt/src/scancontext_tro/python/make_sc_example.py")


def wrap(a):
    return (a + 180.0) % 360.0 - 180.0


# ---------------------------------------------------------------- map
class Map:
    def __init__(self, d: Path):
        import open3d as o3d
        from scipy import ndimage
        from scipy.spatial import cKDTree
        from nexwar_localizer.frames import Frames
        from nexwar_contract.planning.costmap import load_floor
        fr = Frames.load(d / "frames.json")
        L = np.array(fr.level_matrix())
        P = np.asarray(o3d.io.read_point_cloud(str(d / "superlio_map.pcd")).points) @ L.T
        lo, hi = P[:, :2].min(0) - 2, P[:, :2].max(0) + 2
        self.origin, self.shape = lo, tuple(np.ceil((hi - lo) / RES).astype(int))
        ij = np.floor((P[:, :2] - lo) / RES).astype(int)
        G = np.full(self.shape, np.inf)
        np.minimum.at(G, (ij[:, 0], ij[:, 1]), P[:, 2])
        k = 5
        Gp = np.pad(G, k, constant_values=np.inf)
        G = np.min([Gp[k + a:k + a + self.shape[0], k + b:k + b + self.shape[1]]
                    for a in range(-k, k + 1, 2) for b in range(-k, k + 1, 2)], axis=0)
        G[~np.isfinite(G)] = np.median(P[:, 2])
        self.G = G
        h = P[:, 2] - G[ij[:, 0], ij[:, 1]]
        band = np.full(len(P), -1)
        for b, (l, u) in enumerate(BANDS):
            band[(h >= l) & (h < u)] = b
        keep = band >= 0
        self.P, self.band = P[keep], band[keep]
        ij = ij[keep]
        M = np.zeros((len(BANDS), *self.shape), np.float32)
        M[self.band, ij[:, 0], ij[:, 1]] = 1
        Mdil = np.stack([ndimage.binary_dilation(m > 0).astype(np.float32) for m in M])
        self.R = int(math.ceil(RADIUS / RES))
        self.K = 2 * self.R + 1
        self.fshape = (self.shape[0] + self.K - 1, self.shape[1] + self.K - 1)
        self.FM = np.fft.rfft2(Mdil, s=self.fshape)
        self.FLOW = np.fft.rfft2(((M[0] + M[1]) > 0).astype(np.float32), s=self.fshape)
        free, fres, forg = load_floor(d)
        self.free, self.fres, self.forg = np.asarray(free, bool), fres, forg
        gx = lo[0] + (np.arange(self.shape[0]) + 0.5) * RES
        gy = lo[1] + (np.arange(self.shape[1]) + 0.5) * RES
        self.gx, self.gy = gx, gy
        self.valid = np.array([[self.floor_free(x, y) for y in gy] for x in gx])
        self.kd2 = cKDTree(self.P[:, :2])
        # verification target: whole map, 0.2 m voxels
        import small_gicp
        Pv = voxel(np.asarray(o3d.io.read_point_cloud(str(d / "superlio_map.pcd")).points) @ L.T, 0.2)
        self.P3 = Pv
        self.kd3 = cKDTree(Pv)
        self.target, self.target_tree = small_gicp.preprocess_points(Pv, downsampling_resolution=0.2)

    def floor_free(self, x, y):
        c, r = int((x - self.forg[0]) / self.fres), int((y - self.forg[1]) / self.fres)
        return 0 <= r < self.free.shape[0] and 0 <= c < self.free.shape[1] and bool(self.free[r, c])

    def ground(self, x, y):
        i = int(np.clip((x - self.origin[0]) / RES, 0, self.shape[0] - 1))
        j = int(np.clip((y - self.origin[1]) / RES, 0, self.shape[1] - 1))
        return float(self.G[i, j])

    def visible(self, px, py):
        idx = np.array(self.kd2.query_ball_point([px, py], RADIUS))
        if len(idx) < 50:
            return None
        Q = self.P[idx]
        d = np.hypot(Q[:, 0] - px, Q[:, 1] - py)
        br = np.floor(np.degrees(np.arctan2(Q[:, 1] - py, Q[:, 0] - px)) + 180).astype(int) % 360
        first = np.full(360, RADIUS + 1)
        oc = (self.band[idx] <= 1) & (d > 0.6)
        np.minimum.at(first, br[oc], d[oc])
        return Q[d <= first[br] + 0.3]


def voxel(p, v):
    k = np.floor(p / v).astype(np.int64)
    _, i = np.unique(k, axis=0, return_index=True)
    return p[np.sort(i)]


def to_sensor(Q, px, py, zs, yaw_deg):
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    d = Q - [px, py, zs]
    return np.c_[c * d[:, 0] + s * d[:, 1], -s * d[:, 0] + c * d[:, 1], d[:, 2]]


def pose_T(x, y, z, yaw_deg):
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    T = np.eye(4)
    T[:2, :2] = [[c, -s], [s, c]]
    T[:3, 3] = [x, y, z]
    return T


def T_pose(T):
    return float(T[0, 3]), float(T[1, 3]), math.degrees(math.atan2(T[1, 0], T[0, 0]))


# ---------------------------------------------------------------- R02 / R03 correlator
def correlate(m: Map, S, yaws_deg, topk=12):
    qb = np.full(len(S), -1)
    hz = S[:, 2] + HS
    for b, (l, u) in enumerate(BANDS):
        qb[(hz >= l) & (hz < u)] = b
    ok0 = qb >= 0
    rel, qb = S[ok0, :2], qb[ok0]
    d = np.hypot(rel[:, 0], rel[:, 1])
    br = np.floor(np.degrees(np.arctan2(rel[:, 1], rel[:, 0])) + 180).astype(int) % 360
    first = np.full(360, RADIUS + 1)
    oc = (qb <= 1) & (d > 0.6)
    np.minimum.at(first, br[oc], d[oc])
    fr = []
    for b in range(360):
        rb = min(first[b], RADIUS) - 0.3
        if rb > 0.6:
            th = math.radians(b - 180 + 0.5)
            t = np.arange(0.6, rb, RES / 2)
            fr.append(np.c_[t * math.cos(th), t * math.sin(th)])
    fr = np.vstack(fr) if fr else np.zeros((0, 2))
    R, K = m.R, m.K
    out = []
    for yaw in yaws_deg:
        c, s = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
        Rm = np.array([[c, s], [-s, c]])
        rr = rel @ Rm
        kij = np.floor(rr / RES).astype(int) + R
        ok = (kij >= 0).all(1) & (kij < K).all(1)
        Sg = np.zeros((len(BANDS), K, K), np.float32)
        Sg[qb[ok], kij[ok, 0], kij[ok, 1]] = 1
        n = Sg.sum()
        acc = np.fft.irfft2((m.FM * np.fft.rfft2(Sg[:, ::-1, ::-1], s=m.fshape)).sum(0),
                            s=m.fshape)[R:R + m.shape[0], R:R + m.shape[1]] / max(n, 1)
        if len(fr):
            fij = np.floor((fr @ Rm) / RES).astype(int) + R
            okf = (fij >= 0).all(1) & (fij < K).all(1)
            FK = np.zeros((K, K), np.float32)
            FK[fij[okf, 0], fij[okf, 1]] = 1
            pen = np.fft.irfft2(m.FLOW * np.fft.rfft2(FK[::-1, ::-1], s=m.fshape), s=m.fshape)
            acc = acc - pen[R:R + m.shape[0], R:R + m.shape[1]] / max(FK.sum(), 1)
        acc[~m.valid] = -1
        out.append(acc)
    A = np.stack(out)
    hyps = []
    for flat in np.argsort(A.ravel())[::-1]:
        k, i, j = np.unravel_index(flat, A.shape)
        x, y, yw = float(m.gx[i]), float(m.gy[j]), float(yaws_deg[k])
        if all(math.hypot(x - h[0], y - h[1]) > 2.0 or abs(wrap(yw - h[2])) > 20 for h in hyps):
            hyps.append((x, y, yw, float(A[k, i, j])))
        if len(hyps) >= topk:
            break
    return hyps, A


def r03(m, S):
    coarse = np.arange(-180, 180, 15.0)
    _, A = correlate(m, S, coarse, topk=1)
    best = np.argsort(A.reshape(len(coarse), -1).max(1))[::-1][:3]
    fine = sorted({float(wrap(coarse[b] + d)) for b in best for d in np.arange(-7.5, 7.6, 2.5)})
    hyps, _ = correlate(m, S, np.array(fine), topk=12)
    return hyps


# ---------------------------------------------------------------- R04 Scan Context (upstream)
def load_sc():
    spec = importlib.util.spec_from_file_location("sc_upstream", SC_SRC)
    src = SC_SRC.read_text()
    for imp in ("from open3d import *", "import matplotlib.pyplot as plt", "from mpl_toolkits.mplot3d import Axes3D"):
        src = src.replace(imp, "")                                    # only used by genSCs / plotting
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, str(SC_SRC), "exec"), mod.__dict__)
    mod.ScanContext.kitti_lidar_height = HS
    inst = object.__new__(mod.ScanContext)
    return inst


def sc_desc(inst, S):
    return inst.ptcloud2sc(voxel(S, 0.5), 60, 20, RADIUS)


def sc_dist_shift(q, db):
    """Vectorised upstream distance_sc (sc1 = q rolled by 1..60 columns, mean cosine over engaged columns,
    sim = max) for one query vs. many; also returns the best shift."""
    n = q.shape[1]
    Qs = np.stack([np.roll(q, i + 1, axis=1) for i in range(n)])          # shifts x ring x sector
    qn = np.linalg.norm(Qs, axis=1)                                        # shifts x sector
    dn = np.linalg.norm(db, axis=1)                                        # N x sector
    dots = np.einsum("srk,nrk->nsk", Qs, db)                               # N x shifts x sector
    eng = (np.abs(Qs).sum(1) > 0)[None] & (np.abs(db).sum(1) > 0)[:, None]
    cos = np.where(eng, dots / np.maximum(qn[None] * dn[:, None], 1e-12), 0)
    sim = cos.sum(2) / np.maximum(eng.sum(2), 1)
    best = sim.argmax(1)
    return 1 - sim.max(1), best + 1


# ---------------------------------------------------------------- verification
def refine(m: Map, src_pts, T0):
    import small_gicp
    src, _ = small_gicp.preprocess_points(src_pts, downsampling_resolution=0.2)
    T = T0
    for mc in (1.0, 0.3):
        r = small_gicp.align(m.target, src, m.target_tree, init_T_target_source=T,
                             registration_type="GICP", max_correspondence_distance=mc)
        T = r.T_target_source
    q = (T[:3, :3] @ src_pts.T).T + T[:3, 3]
    d, _ = m.kd3.query(q, distance_upper_bound=0.2)
    return T, float(np.mean(np.isfinite(d)))


def verify(m, S, hyps, zs_guess, truth):
    sols = []
    for (x, y, yw, *_) in hyps:
        T, inl = refine(m, S, pose_T(x, y, zs_guess(x, y), yw))
        sols.append((*T_pose(T), inl))
    sols.sort(key=lambda s: -s[3])
    if not sols:
        return {"accept": False, "correct": False, "inlier": None}
    b = sols[0]
    alt = [s for s in sols[1:] if math.hypot(s[0] - b[0], s[1] - b[1]) > 2 or abs(wrap(s[2] - b[2])) > 20]
    amb = (alt[0][3] / b[3]) if (alt and b[3] > 0) else None
    correct = math.hypot(b[0] - truth[0], b[1] - truth[1]) <= 0.5 and abs(wrap(b[2] - truth[2])) <= 5
    return {"best": [round(b[0], 2), round(b[1], 2), round(b[2], 1)], "inlier": round(b[3], 3),
            "amb": None if amb is None else round(amb, 3), "n_sol": len(sols), "correct": bool(correct)}


def topk_hit(hyps, truth, k):
    return any(math.hypot(h[0] - truth[0], h[1] - truth[1]) <= 1.0 and abs(wrap(h[2] - truth[2])) <= 15
               for h in hyps[:k])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--map", type=Path, required=True)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--methods", default="R01,R02,R03,R04,R05,R06")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    meth = a.methods.split(",")
    rng = np.random.default_rng(a.seed)
    t0 = time.time()
    m = Map(a.map)
    t_map = time.time() - t0
    # positions
    # v2: R04 database on a 1 m grid; queries at CONTINUOUS random free-floor positions (v1 drew queries from the
    # database grid itself = leakage). Query candidates: 2 m grid points + uniform offset in [-1, 1) m.
    xs = np.arange(m.gx[0], m.gx[-1], 1.0)
    ys = np.arange(m.gy[0], m.gy[-1], 1.0)
    free_pos = [(float(x), float(y)) for x in xs for y in ys if m.floor_free(x, y)]
    seeds = [(float(x), float(y)) for x in xs[::2] for y in ys[::2] if m.floor_free(x, y)]
    qpos = []
    for i in rng.choice(len(seeds), min(a.n, len(seeds)), replace=False):
        for _ in range(50):
            x, y = seeds[i][0] + rng.uniform(-1, 1), seeds[i][1] + rng.uniform(-1, 1)
            if m.floor_free(x, y):
                qpos.append((x, y))
                break
    # R04 database
    db, dbpos, sc = None, [], None
    t_db = 0.0
    if "R04" in meth or "R06" in meth:
        sc = load_sc()
        t1 = time.time()
        descs = []
        for (x, y) in free_pos:
            Q = m.visible(x, y)
            if Q is None or len(Q) < 200:
                continue
            descs.append(sc_desc(sc, to_sensor(Q, x, y, m.ground(x, y) + HS, 0.0)))
            dbpos.append((x, y))
        db = np.stack(descs)
        t_db = time.time() - t1
    kiss_tgt = voxel(m.P3, 0.2) if ("R05" in meth or "R06" in meth) else None
    rows = []
    for qi, (px, py) in enumerate(qpos):
        Q = m.visible(px, py)
        if Q is None or len(Q) < 200:
            continue
        th = float(rng.uniform(-180, 180))
        zs = m.ground(px, py) + HS
        S = to_sensor(Q, px, py, zs, th)
        S = S[rng.random(len(S)) < 0.5]
        S = S + rng.normal(0, 0.02, S.shape)
        truth = (px, py, th)
        zg = lambda x, y: m.ground(x, y) + HS          # noqa: E731
        row = {"q": qi, "truth": [round(px, 2), round(py, 2), round(th, 1)], "n_pts": int(len(S)),
               "nearest_db_m": round(min(math.hypot(px - x, py - y) for x, y in dbpos), 2) if dbpos else None}
        H = {}
        tt = {}
        if "R01" in meth:
            t1 = time.time()
            H["R01"] = [(px + rng.normal(0, 1.0), py + rng.normal(0, 1.0), wrap(th + rng.normal(0, 15)))]
            tt["R01"] = time.time() - t1
        if "R02" in meth or "R06" in meth:
            t1 = time.time()
            H["R02"], _ = correlate(m, S, np.arange(-180, 180, 5.0))
            tt["R02"] = time.time() - t1
        if "R03" in meth:
            t1 = time.time()
            H["R03"] = r03(m, S)
            tt["R03"] = time.time() - t1
        if "R04" in meth or "R06" in meth:
            t1 = time.time()
            dist, shift = sc_dist_shift(sc_desc(sc, S), db)
            order = np.argsort(dist)[:12]
            # q rolled by `shift` columns matches the db column layout: heading = shift * 6 deg (sign checked
            # empirically, see sanity in summary)
            H["R04"] = [(dbpos[k][0], dbpos[k][1], wrap(SC_SIGN * shift[k] * 6.0), float(dist[k])) for k in order]
            tt["R04"] = time.time() - t1
        if "R05" in meth or "R06" in meth:
            import kiss_matcher
            t1 = time.time()
            kc = kiss_matcher.KISSMatcherConfig(0.2)
            kc.use_quatro = True                       # 4-DoF (ground robot)
            km = kiss_matcher.KISSMatcher(kc)
            sol = km.estimate(voxel(S, 0.2), kiss_tgt)
            Rk, tk = np.asarray(sol.rotation), np.asarray(sol.translation).ravel()
            T = np.eye(4)
            T[:3, :3], T[:3, 3] = Rk, tk
            x, y, yw = T_pose(T)
            H["R05"] = [(x, y, yw)]                    # its own `valid` is unreliable: the common gate decides
            row["R05_valid"], row["R05_inliers"] = bool(sol.valid), int(km.get_num_final_inliers())
            tt["R05"] = time.time() - t1
        if "R06" in meth:
            H["R06"] = H["R02"] + H["R04"][:5] + H["R05"]
            tt["R06"] = tt["R02"] + tt["R04"] + tt["R05"]
        for k in meth:
            hy = H.get(k, [])
            t1 = time.time()
            v = verify(m, S, hy, zg, truth)
            row[k] = {"top1": topk_hit(hy, truth, 1), "top3": topk_hit(hy, truth, 3),
                      "top12": topk_hit(hy, truth, 12), "t_hyp_s": round(tt.get(k, 0.0), 2),
                      "t_verify_s": round(time.time() - t1, 2), **v}
        rows.append(row)
        print(qi, {k: (row[k]["top1"], row[k].get("correct"), row[k].get("inlier")) for k in meth}, flush=True)

    def wilson(k, n, z=1.96):
        if n == 0:
            return None
        p = k / n
        c = (p + z * z / (2 * n)) / (1 + z * z / n)
        h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
        return [round(c - h, 3), round(c + h, 3)]

    summ = {"map": str(a.map), "n_queries": len(rows), "tau": TAU, "t_map_s": round(t_map, 1),
            "sc_db": len(dbpos), "t_sc_db_s": round(t_db, 1), "methods": {}}
    for k in meth:
        n = len(rows)
        acc = lambda r, tau=TAU: (r[k]["inlier"] is not None and r[k]["inlier"] >= tau  # noqa: E731
                                  and (r[k]["amb"] is None or r[k]["amb"] <= 0.9))
        s = {}
        for tag in ("top1", "top3", "top12"):
            c = sum(r[k][tag] for r in rows)
            s[tag] = f"{c}/{n}"
        for tau in (0.5, 0.6, 0.7, 0.8, 0.9):
            A = [r for r in rows if acc(r, tau)]
            far = sum(not r[k]["correct"] for r in A)
            frr = sum(1 for r in rows if not acc(r, tau))
            s[f"tau{tau}"] = {"accepted_correct": f"{len(A) - far}/{n}", "FAR": f"{far}/{n}",
                              "FAR_wilson": wilson(far, n), "FRR": f"{frr}/{n}"}
        s["refined_correct"] = f"{sum(r[k]['correct'] for r in rows)}/{n}"
        s["t_hyp_s_median"] = round(float(np.median([r[k]["t_hyp_s"] for r in rows])), 2) if rows else None
        summ["methods"][k] = s
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "summary.json").write_text(json.dumps(summ, indent=1, ensure_ascii=False))
    with (a.out / "rows.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps(summ, indent=1, ensure_ascii=False))


SC_SIGN = 1.0

if __name__ == "__main__":
    main()
