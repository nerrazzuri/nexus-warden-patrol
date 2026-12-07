import sqlite3, sys, numpy as np
from rosbags.typesys import Stores, get_typestore
ts = get_typestore(Stores.ROS2_HUMBLE)
db = sys.argv[1]; offs = [int(v) for v in sys.argv[2].split(",")]
con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
tid = {n: i for i, n in con.execute("select id,name from topics")}
DT = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 8: "f8"}
def one(topic, off):
    t, d = con.execute("select timestamp,data from messages where topic_id=? limit 1 offset ?", (tid[topic], off)).fetchone()
    m = ts.deserialize_cdr(d, "sensor_msgs/msg/PointCloud2")
    dt = np.dtype({"names": [f.name for f in m.fields], "formats": [DT[f.datatype] for f in m.fields],
                   "offsets": [f.offset for f in m.fields], "itemsize": m.point_step})
    a = np.frombuffer(bytes(m.data), dtype=dt, count=m.width * m.height)
    ok = np.isfinite(a["x"]) & np.isfinite(a["y"]) & np.isfinite(a["z"])
    return t, a[ok], m.width * m.height
for off in offs:
  for topic, sx, sgn in (("/front_lidar", 0.4043, 1.0), ("/rear_lidar", -0.4043, -1.0)):
    t, a, raw_n = one(topic, off)
    p = np.stack([a["x"], a["y"], a["z"]], 1).astype(float)
    r = np.linalg.norm(p, axis=1)
    elev = np.degrees(np.arcsin(np.clip(p[:, 2] / r, -1, 1)))   # angle from equatorial plane toward dome axis
    up = -p[:, 0]
    hist, e = np.histogram(up[(up < -0.2) & (up > -1.2)], bins=200); g = e[np.argmax(hist)] + (e[1]-e[0])/2
    h = up - g; bx = sgn * p[:, 2] + sx; by = sgn * p[:, 1]
    print(f"{topic} off={off} t={t} raw={raw_n} finite={len(p)} rings={len(np.unique(a['ring']))} ring[min,max]=({a['ring'].min()},{a['ring'].max()}) "
          f"minRange={r.min():.3f} p01Range={np.percentile(r,1):.3f} elev[min,p0.1]=({elev.min():.1f},{np.percentile(elev,0.1):.1f}) ground={g:+.3f}")
    ax = np.abs(bx)
    between = ax < 0.36
    for lab, lo, hi in (("ground", -0.08, 0.08), ("low", 0.08, 0.15), ("leg", 0.15, 0.5), ("body/top", 0.5, 1.2)):
        hb = (h >= lo) & (h < hi)
        print(f"   [{lab:8s}] side band between lidar planes |x|<0.36,|y|>0.29,<=2: L={int((between & (by>0.29)&(by<=2)&hb).sum())} R={int((between&(by<-0.29)&(by>=-2)&hb).sum())}; under body |x|<.36,|y|<=.29: {int((between&(np.abs(by)<=.29)&hb).sum())}")
    # ground-visible half-width per forward distance (raw ground pts, own side)
    gm = np.abs(h) <= 0.08
    s = []
    for x0 in (0.5, 0.6, 0.7, 0.9, 1.0, 1.2, 1.5, 2.0):
        sel = gm & (sgn * bx >= x0) & (sgn * bx < x0 + 0.1)
        if sel.any():
            yy = by[sel]
            # contiguous coverage: count of 0.1m y-bins with >=3 pts within |y|<=2.5
            bins = np.histogram(yy, bins=50, range=(-2.5, 2.5))[0]
            cov = np.nonzero(bins >= 3)[0]
            s.append(f"{x0:.1f}:{(cov.min()*0.1-2.5):+.1f}..{(cov.max()*0.1-2.4):+.1f}" if len(cov) else f"{x0:.1f}:none")
        else:
            s.append(f"{x0:.1f}:0pts")
    print("   ground y-extent (bins>=3pts) by |x| from body center:", " ".join(s))
    # near-nose min range by height: nearest point ahead of nose in corridor per band
    cor = (sgn * bx > 0.465) & (np.abs(by) <= 0.29)
    for lab, lo, hi in (("ground", -0.08, 0.08), ("leg", 0.15, 0.5), ("body/top", 0.5, 1.2), ("above", 1.2, 9)):
        sel = cor & (h >= lo) & (h < hi)
        print(f"   corridor nearest [{lab}] beyond nose: " + (f"{(sgn*bx[sel]).min()-0.465:.2f} m ({sel.sum()} pts)" if sel.any() else "none"))
