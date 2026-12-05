"""E05 旁证:15:11:49 机器人到底在哪。雷达里程(Super-LIO 建图模式,不用地图)从 14:54:30 串到 15:12:30;
用 14:55–15:04 site 记录的定位轨迹(pose_track)对齐到地图系,看 15:11:49–15:12:30(静止)落在哪。"""
import sys, json, math, sqlite3, datetime
from pathlib import Path
import numpy as np
sys.path.insert(0, "/home/liang/Projects/D1_Max/wt-locimpl/packages/localizer/src")
from nexwar_localizer import superlio as S
SL = Path("/media/liang/E/nexwar-bags-2026-12-03/slices/lo-145430-151230")
OUT = Path("/home/liang/Projects/D1_Max/wt-locimpl/runs/loc-backend/20261205-e05-lo-chain"); OUT.mkdir(parents=True, exist_ok=True)
CFG = Path("/home/liang/nexwar-bags/2026-12-03/slices/superlio-build39-7ef68c0e.yaml")
OFF = 19880142.9   # 接收时刻 - 消息头(厂家板钟)
if not (OUT / "lio_bag").is_dir() or "--rerun" in sys.argv:
    S.run_offline(SL, OUT, cfg=CFG, root=Path("/home/liang/superlio_ws"))
import rosbag2_py
from rclpy.serialization import deserialize_message
from nav_msgs.msg import Odometry
rd = rosbag2_py.SequentialReader()
rd.open(rosbag2_py.StorageOptions(uri=str(OUT / "lio_bag"), storage_id="mcap"), rosbag2_py.ConverterOptions("", ""))
T, X, Y = [], [], []
while rd.has_next():
    _, d, _ = rd.read_next(); m = deserialize_message(d, Odometry)
    T.append(m.header.stamp.sec + m.header.stamp.nanosec * 1e-9 + OFF); X.append(m.pose.pose.position.x); Y.append(m.pose.pose.position.y)
T, X, Y = map(np.array, (T, X, Y))
base = datetime.datetime(2026, 12, 3).timestamp(); hm = lambda h, m, s=0: base + h * 3600 + m * 60 + s
f = lambda t: datetime.datetime.fromtimestamp(t).strftime("%H:%M:%S")
con = sqlite3.connect("file:/home/liang/nexwar-bags/2026-12-03/field-diag/site-export/site-copy.db?mode=ro", uri=True)
res = {"lio_frames": len(T), "span": [f(T[0]), f(T[-1])], "path_m": round(float(np.sum(np.hypot(np.diff(X), np.diff(Y)))), 1)}
for name, (a, b) in {"fit_1455_1504": ((14, 55), (15, 4, 0)), "fit_1455_1459": ((14, 55), (14, 59, 30))}.items():
    tr = con.execute("select stamp_ms/1000.0, x, y from pose_track where map_version='20261203-1-dn1' and stamp_ms between ? and ? order by stamp_ms", (hm(*a) * 1000, hm(*b) * 1000)).fetchall()
    A, B = [], []
    for t, x, y in tr:
        i = int(np.searchsorted(T, t))
        if 0 < i < len(T) and abs(T[i] - t) < 0.2:
            A.append((X[i], Y[i])); B.append((x, y))
    A, B = np.array(A), np.array(B)
    if len(A) < 3:
        res[name] = "点太少"; continue
    ca, cb = A.mean(0), B.mean(0); U, _, Vt = np.linalg.svd((A - ca).T @ (B - cb)); R = Vt.T @ U.T
    if np.linalg.det(R) < 0: Vt[1] *= -1; R = Vt.T @ U.T
    tt = cb - R @ ca; r = np.linalg.norm(A @ R.T + tt - B, axis=1)
    win = (T >= hm(15, 11, 49)) & (T <= hm(15, 12, 29))
    P = np.c_[X[win], Y[win]] @ R.T + tt
    p = np.median(P, 0)
    cand = {"A": (-0.93, -5.79), "B": (-1.70, 0.20), "人给/home": (-1.0, -0.91), "15:09 全局候选": (-1.8, -4.3)}
    res[name] = {"n": len(A), "rot_deg": round(math.degrees(math.atan2(R[1, 0], R[0, 0])), 1),
                 "resid_med_m": round(float(np.median(r)), 2), "resid_max_m": round(float(r.max()), 2),
                 "pos_151149": [round(float(v), 2) for v in p], "spread_m": round(float(np.ptp(P, 0).max()), 2) if len(P) else None,
                 "dist_to": {k: round(math.dist(p, v), 2) for k, v in cand.items()}}
print(json.dumps(res, ensure_ascii=False, indent=1)); (OUT / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
