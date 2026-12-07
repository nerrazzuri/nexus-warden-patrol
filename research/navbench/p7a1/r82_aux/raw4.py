import sqlite3, sys, numpy as np
from rosbags.typesys import Stores, get_typestore
ts = get_typestore(Stores.ROS2_HUMBLE)
con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro&immutable=1", uri=True)
tid = {n: i for i, n in con.execute("select id,name from topics")}
for topic, sx, sgn in (("/front_lidar", 0.4043, 1.0), ("/rear_lidar", -0.4043, -1.0)):
    d = con.execute("select data from messages where topic_id=? limit 1 offset 20", (tid[topic],)).fetchone()[0]
    m = ts.deserialize_cdr(d, "sensor_msgs/msg/PointCloud2")
    a = np.frombuffer(bytes(m.data), dtype=np.dtype({"names": ["x","y","z"], "formats": ["f4"]*3, "offsets": [0,4,8], "itemsize": m.point_step}))
    p = np.stack([a["x"], a["y"], a["z"]], 1).astype(float); p = p[np.isfinite(p).all(1)]
    r = np.linalg.norm(p, axis=1); H = 0.46 if sgn > 0 else 0.537
    s = r < 0.6
    bx = sgn * p[s, 2] + sx; by = sgn * p[s, 1]; h = -p[s, 0] + (-H) * -1 - 0  # height above ground = up + H
    h = -p[s, 0] + H
    print(topic, "pts with range<0.6:", int(s.sum()))
    if s.any():
        print("   base x range %.2f..%.2f  |y| range %.2f..%.2f  height %.2f..%.2f" % (bx.min(), bx.max(), np.abs(by).min(), np.abs(by).max(), h.min(), h.max()))
        H2, xe, ye = np.histogram2d(np.abs(by), h, bins=[[0,0.2,0.3,0.4,0.6,1.0],[-0.1,0.08,0.15,0.3,0.5,0.8,1.2]])
        print("   counts |y| bins [0,.2,.3,.4,.6,1] x height bins [-.1,.08,.15,.3,.5,.8,1.2]:"); print(H2.astype(int))
