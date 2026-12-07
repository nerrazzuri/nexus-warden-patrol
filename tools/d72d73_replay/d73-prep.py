"""D73 冒烟准备:取录包窗口开头最近的历史引擎输出当先验(不是真值),按生产 reloc_config 生成参数。"""
import json, math, sqlite3, sys
from pathlib import Path
sys.path.insert(0, "/home/liang/Projects/D1_Max/wt-7a/packages/localizer/src")
sys.path.insert(0, "/home/liang/Projects/D1_Max/wt-7a/packages/contract/src")
from nexwar_localizer import slioloc as L
from rclpy.serialization import deserialize_message
from nav_msgs.msg import Odometry
db, t0, out = sys.argv[1], float(sys.argv[2]), Path(sys.argv[3])
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
tid = {n: i for i, n in con.execute("SELECT id, name FROM topics")}
tmin = con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
lo = int(tmin + t0 * 1e9)
ts, raw = con.execute("SELECT timestamp, data FROM messages WHERE topic_id=? AND timestamp>=? "
                      "ORDER BY timestamp LIMIT 1", (tid["/nexwar_loc/lio/odom"], lo)).fetchone()
m = deserialize_message(bytes(raw), Odometry)
p, q = m.pose.pose.position, m.pose.pose.orientation
x, y, z, w = q.x, q.y, q.z, q.w
roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
pitch = math.asin(max(-1, min(1, 2 * (w * y - z * x))))
yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
import numpy as np
from nexwar_localizer.superlio import quat_to_mat
init = list(L.init_param((p.x, p.y, p.z), np.asarray(quat_to_mat((x, y, z, w)))))   # 生产规则:度,横滚俯仰 0
base = Path("/home/liang/Projects/D1_Max/wt-7a/deploy/superlio/nexwar.yaml").read_text()
cfg = L.reloc_config(base, map_dir=Path(sys.argv[4]),
                     src_dir=Path("/media/liang/E/navbench-wt/d72-ws/src/Super-LIO/src/super_lio"),
                     init=init)
(out / "reloc.yaml").write_text(cfg)
(out / "prior.json").write_text(json.dumps({"source": "历史 /nexwar_loc/lio/odom(生产引擎当时输出,不是真值)",
    "bag_ts": ts, "stamp_ns": m.header.stamp.sec * 10**9 + m.header.stamp.nanosec, "init": init}))
print(json.dumps(init))
