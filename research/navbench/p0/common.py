"""P0 (E-P0-GLOC) shared helpers: scans in the production base frame, levelling, map, refinement, pose maths.

Frames (production conventions, docs: nexwar_localizer/frames.py):
  map  = levelled map frame (superlio_map.pcd @ level_matrix, origin unchanged); 2D pose = BODY CENTRE (x, y, yaw)
  base = production base frame from the map's frames.json mount (Mount.to_base), body points removed
Nothing here is production code; production modules are imported read-only.
"""
from __future__ import annotations

import math, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
for _p in ("packages/contract/src", "packages/localizer/src", "packages/robot-agent/src"):
    sys.path.insert(0, str(ROOT / _p))
sys.path.insert(0, str(HERE.parents[1] / "b01"))
sys.path.insert(0, str(HERE.parents[1] / "b02"))

import reloc_bench as RB  # noqa: E402
import seg_bench as sb  # noqa: E402

HS = RB.HS            # levelled scans: ground plane at z = -HS (same as E-B02-RELOC-01/02)
wrap = RB.wrap
voxel = RB.voxel


def rot_a_to_b(a, b):
    a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
    v, c = np.cross(a, b), float(a @ b)
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3)
    K = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + K + K @ K * (1.0 / (1.0 + c))


def level_scan(pb, seed=0):
    """Gravity-align a base-frame cloud with the production local ground fit (information a robot has at query time).
    Returns (levelled cloud with ground at z=-HS, 4x4 L such that levelled = L @ base) or (None, None)."""
    g = sb.fit_ground(pb, iters=sb.LOCAL_ITERS, seed=seed, max_pts=sb.LOCAL_MAX_PTS, r_max=sb.LOCAL_GROUND_R_M)
    if g is None:
        return None, None
    n, h = np.asarray(g[0], float), float(g[1])
    R = rot_a_to_b(n if n[2] > 0 else -n, np.array([0.0, 0.0, 1.0]))
    L = np.eye(4)
    L[:3, :3] = R
    L[2, 3] = abs(h) - HS
    return pb @ R.T + L[:3, 3], L


def T_xyyaw(T):
    return float(T[0, 3]), float(T[1, 3]), math.degrees(math.atan2(T[1, 0], T[0, 0]))


def pose_err(Ta, Tb):
    """planar distance (m) and absolute yaw difference (deg) between two 4x4 poses"""
    xa, ya, wa = T_xyyaw(Ta)
    xb, yb, wb = T_xyyaw(Tb)
    return math.hypot(xa - xb, ya - yb), abs(wrap(wa - wb))


def inv(T):
    Ti = np.eye(4)
    Ti[:3, :3] = T[:3, :3].T
    Ti[:3, 3] = -T[:3, :3].T @ T[:3, 3]
    return Ti


def apply(T, P):
    return P @ T[:3, :3].T + T[:3, 3]


class Map(RB.Map):
    """reloc_bench.Map (levelled map, multi-band BEV FFT, small_gicp target, floor.pgm) + 3D inlier helper."""

    def __init__(self, d: Path):
        super().__init__(Path(d))
        self.dir = Path(d)

    def refine(self, src, T0, final_mc=0.3):
        import small_gicp
        s, _ = small_gicp.preprocess_points(src, downsampling_resolution=0.2)
        T = T0
        for mc in (1.0, final_mc):
            r = small_gicp.align(self.target, s, self.target_tree, init_T_target_source=T,
                                 registration_type="GICP", max_correspondence_distance=mc)
            T = r.T_target_source
        return T, self.inlier(src, T)

    def inlier(self, src, T, r=0.2):
        d, _ = self.kd3.query(apply(T, src), distance_upper_bound=r)
        return float(np.mean(np.isfinite(d)))


def lidar_scans(bag: Path, mount, every_s=0.0, t0=None, t1=None):
    """yield (receive_time_ns, base-frame cloud without the body) for /front_lidar"""
    from rosbags.highlevel import AnyReader
    from rosbags.typesys import Stores, get_typestore
    last = -1e30
    with AnyReader([Path(bag)], default_typestore=get_typestore(Stores.ROS2_HUMBLE)) as rd:
        cs = [c for c in rd.connections if c.topic == "/front_lidar"]
        for c, t, raw in rd.messages(connections=cs, start=t0, stop=t1):
            if (t - last) < every_s * 1e9:
                continue
            last = t
            pl = sb.cloud_xyz(rd.deserialize(raw, c.msgtype))
            pl = pl[np.isfinite(pl).all(1)]
            pb = mount.to_base(pl)
            pb = pb[~sb.body_mask(pb)]
            yield t, pb


def mount_of(map_dir: Path):
    from nexwar_localizer.frames import Frames
    return sb.Mount.from_frames(Frames.load(Path(map_dir) / "frames.json"))


def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)


def cp_upper(k, n, conf=0.95):
    """one-sided Clopper-Pearson upper bound for k events in n trials"""
    if n == 0:
        return None
    if k >= n:
        return 1.0
    from scipy.stats import beta
    return round(float(beta.ppf(conf, k + 1, n - k)), 4)
