import sqlite3, sys, numpy as np
from rosbags.typesys import Stores, get_typestore
ts = get_typestore(Stores.ROS2_HUMBLE)
db = sys.argv[1]; off = int(sys.argv[2]); nfr = int(sys.argv[3])
con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
tid = {n: i for i, n in con.execute("select id,name from topics")}
DT = {1: "i1", 2: "u1", 3: "i2", 4: "u2", 5: "i4", 6: "u4", 7: "f4", 8: "f8"}
def frames(topic):
    q = con.execute("select timestamp,data from messages where topic_id=? limit ? offset ?", (tid[topic], nfr, off))
    for t, d in q:
        m = ts.deserialize_cdr(d, "sensor_msgs/msg/PointCloud2")
        dt = np.dtype({"names": [f.name for f in m.fields], "formats": [DT[f.datatype] for f in m.fields],
                       "offsets": [f.offset for f in m.fields], "itemsize": m.point_step})
        a = np.frombuffer(bytes(m.data), dtype=dt, count=m.width * m.height)
        p = np.stack([a["x"], a["y"], a["z"]], 1).astype(float)
        p = p[np.isfinite(p).all(1)]
        yield t, m.header.frame_id, [f.name for f in m.fields], p
HL, HW = 0.465, 0.24
BANDS = [("drop<-0.08", -9, -0.08), ("ground±0.08", -0.08, 0.08), ("low .08-.15", 0.08, 0.15),
         ("leg .15-.5", 0.15, 0.5), ("body/top .5-1.2", 0.5, 1.2), ("above 1.2", 1.2, 99)]
def zones(x, y):
    ax, ay = np.abs(x), np.abs(y)
    return {
      "under_body |x|<=.515,|y|<=.29": (ax <= .515) & (ay <= .29),
      "left side |x|<=.515,.29<y<=1.5": (ax <= .515) & (y > .29) & (y <= 1.5),
      "right side |x|<=.515,.29<-y<=1.5": (ax <= .515) & (-y > .29) & (-y <= 1.5),
      "front 0-0.5 (x .515-1.015,|y|<=1)": (x > .515) & (x <= 1.015) & (ay <= 1.0),
      "front 0.5-2 (x 1.015-2.515,|y|<=1.5)": (x > 1.015) & (x <= 2.515) & (ay <= 1.5),
      "rear 0-0.5": (-x > .515) & (-x <= 1.015) & (ay <= 1.0),
      "rear 0.5-2": (-x > 1.015) & (-x <= 2.515) & (ay <= 1.5),
    }
for topic, sx, sgn in (("/front_lidar", 0.4043, 1.0), ("/rear_lidar", -0.4043, -1.0)):
    for t, fid, names, p in frames(topic):
        up = -p[:, 0]                       # raw X points down (frames.json sensor_up ~ -X)
        # ground height: mode of lowest dense layer
        hist, edges = np.histogram(up[(up < -0.2) & (up > -1.2)], bins=200)
        g = edges[np.argmax(hist)] + (edges[1] - edges[0]) / 2
        h = up - g
        bx = sgn * p[:, 2] + sx; by = sgn * p[:, 1]
        rng = np.linalg.norm(p, axis=1)
        print(f"{topic} t={t} frame_id={fid} fields={names} pts={len(p)} groundZ(rel lidar)={g:+.3f} minRange={rng.min():.3f} "
              f"pts<0.5m={int((rng<0.5).sum())} behind-plane(sgn*z<0)={int((p[:,2]<0).sum())}")
        Zs = zones(bx, by)
        print("   zone".ljust(42) + "".join(b[0].rjust(16) for b in BANDS))
        for k, m in Zs.items():
            print("   " + k.ljust(39) + "".join(str(int((m & (h >= lo) & (h < hi)).sum())).rjust(16) for _, lo, hi in BANDS))
        break
