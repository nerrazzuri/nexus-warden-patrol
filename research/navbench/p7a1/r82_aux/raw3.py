import sqlite3, sys, numpy as np
from rosbags.typesys import Stores, get_typestore
ts = get_typestore(Stores.ROS2_HUMBLE)
db = sys.argv[1]
con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
tid = {n: i for i, n in con.execute("select id,name from topics")}
DT = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 8: "f8"}
for topic, sx, sgn in (("/front_lidar", 0.4043, 1.0), ("/rear_lidar", -0.4043, -1.0)):
    t, d = con.execute("select timestamp,data from messages where topic_id=? limit 1 offset 20", (tid[topic],)).fetchone()
    m = ts.deserialize_cdr(d, "sensor_msgs/msg/PointCloud2")
    dt = np.dtype({"names": [f.name for f in m.fields], "formats": [DT[f.datatype] for f in m.fields],
                   "offsets": [f.offset for f in m.fields], "itemsize": m.point_step})
    a = np.frombuffer(bytes(m.data), dtype=dt, count=m.width * m.height)
    print(topic, "height", m.height, "width", m.width, "is_dense", m.is_dense)
    N = len(a); ring = a["ring"].astype(int)
    ok = np.isfinite(a["x"])
    # organized? assume index = col*96 + ring or ring*900+col; detect
    idx = np.arange(N)
    print("  ring of first 8 pts:", ring[:8].tolist())
    col = idx // 96 if ring[1] != ring[0] else idx % (N // 96)
    p = np.stack([a["x"], a["y"], a["z"]], 1).astype(float)
    r = np.linalg.norm(p, axis=1)
    el = np.full(96, np.nan)
    for k in range(96):
        s = ok & (ring == k)
        if s.any(): el[k] = np.median(np.degrees(np.arcsin(p[s, 2] / r[s])))
    ncol = col.max() + 1
    az = np.full(ncol, np.nan)
    phi_all = np.arctan2(p[:, 1], p[:, 0])
    for c in range(ncol):
        s = ok & (col == c)
        if s.any(): az[c] = np.angle(np.mean(np.exp(1j * phi_all[s])))
    # fill missing azimuths by linear index
    good = np.isfinite(az)
    az = np.interp(np.arange(ncol), np.nonzero(good)[0], np.unwrap(az[good]))
    print("  ring elevations deg (min..max):", np.nanmin(el).round(1), np.nanmax(el).round(1), " lowest 6:", np.sort(el)[:6].round(1).tolist())
    E = np.radians(el[ring]); P = az[col]
    dx = np.cos(E) * np.cos(P); dy = np.cos(E) * np.sin(P); dz = np.sin(E)
    up = -p[ok, 0]; hist, e = np.histogram(up[(up < -0.2) & (up > -1.2)], bins=200); H = -(e[np.argmax(hist)] + (e[1]-e[0])/2)
    tg = np.where(dx > 1e-3, H / np.maximum(dx, 1e-3), np.inf)   # predicted range to flat ground
    gx = sgn * (tg * dz) + sx; gy = sgn * (tg * dy)
    down = dx > 1e-3
    print(f"  H={H:.3f}; NaN total {int((~ok).sum())}/{N}; NaN among downward rays {int((~ok & down).sum())}/{int(down.sum())}")
    for lab, sel in (("pred ground range <0.5 (min-range cut)", down & (tg < 0.5)),
                     ("pred ground in corridor 0-0.5m beyond nose, range>=0.5", down & (tg >= 0.5) & (sgn*gx > 0.465) & (sgn*gx <= 0.965) & (np.abs(gy) <= 0.29)),
                     ("pred ground flank 0-0.5m beyond nose |y| .6-1.5", down & (tg >= 0.5) & (sgn*gx > 0.465) & (sgn*gx <= 0.965) & (np.abs(gy) > 0.6) & (np.abs(gy) <= 1.5)),
                     ("pred ground flank 0.5-1m beyond nose |y| .8-1.5", down & (tg >= 0.5) & (sgn*gx > 0.965) & (sgn*gx <= 1.465) & (np.abs(gy) > 0.8) & (np.abs(gy) <= 1.5)),
                     ("pred ground side band |x|<=.465 |y|.29-2", down & (tg >= 0.5) & (np.abs(gx) <= 0.465) & (np.abs(gy) > 0.29) & (np.abs(gy) <= 2)),
                     ("pred ground 1-2m beyond nose |y|<=.6", down & (sgn*gx > 1.465) & (sgn*gx <= 2.465) & (np.abs(gy) <= 0.6))):
        n_all = int(sel.sum()); n_nan = int((sel & ~ok).sum())
        extra = ""
        if n_all and (sel & ok).any():
            extra = f"; finite returns median range {np.median(r[sel & ok]):.2f} vs predicted {np.median(tg[sel & ok]):.2f}"
        print(f"   {lab:58s} rays={n_all:6d} NaN={n_nan:6d} ({(n_nan/max(n_all,1)):.0%}){extra}")
