#!/usr/bin/env python3
"""Send every query in queries.json to the Nav2 planner_server (ComputePathToPose, use_start=True) and write
results.jsonl: status, planner-reported planning_time, client wall time, path poses (x, y, yaw).
Run with the system ROS python (source /opt/ros/humble/setup.bash) in an isolated ROS_DOMAIN_ID."""
import json
import math
import sys
import time

import rclpy
from geometry_msgs.msg import PoseStamped
from nav2_msgs.action import ComputePathToPose
from rclpy.action import ActionClient
from rclpy.node import Node


def pose(node, x, y, yaw):
    p = PoseStamped()
    p.header.frame_id = "map"
    p.header.stamp = node.get_clock().now().to_msg()
    p.pose.position.x, p.pose.position.y = float(x), float(y)
    p.pose.orientation.z, p.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
    return p


def yaw_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


def main():
    qfile, out, timeout = sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 15.0
    qs = json.load(open(qfile))["queries"]
    rclpy.init()
    node = Node("navbench_plan_client")
    ac = ActionClient(node, ComputePathToPose, "compute_path_to_pose")
    t_wait = time.time()
    while not ac.wait_for_server(timeout_sec=1.0):
        if time.time() - t_wait > 60:
            print("planner_server not available", file=sys.stderr)
            return 2
    time.sleep(2.0)                     # let the costmap receive the latched map
    with open(out, "w") as f:
        for q in qs:
            g = ComputePathToPose.Goal()
            g.start = pose(node, *q["start"])
            g.goal = pose(node, *q["goal"])
            g.use_start = True
            g.planner_id = "GridBased"
            t0 = time.time()
            fut = ac.send_goal_async(g)
            rclpy.spin_until_future_complete(node, fut, timeout_sec=timeout)
            rec = {"id": q["id"]}
            gh = fut.result() if fut.done() else None
            if gh is None or not gh.accepted:
                rec.update(status="not_accepted", wall_s=round(time.time() - t0, 3))
            else:
                rf = gh.get_result_async()
                rclpy.spin_until_future_complete(node, rf, timeout_sec=timeout)
                if not rf.done():
                    gh.cancel_goal_async()
                    rec.update(status="client_timeout", wall_s=round(time.time() - t0, 3))
                else:
                    res = rf.result()
                    path = res.result.path.poses
                    pt = res.result.planning_time
                    rec.update(status={4: "succeeded", 5: "canceled", 6: "aborted"}.get(res.status, str(res.status)),
                               wall_s=round(time.time() - t0, 3),
                               planning_time_s=round(pt.sec + pt.nanosec * 1e-9, 4),
                               poses=[[round(p.pose.position.x, 3), round(p.pose.position.y, 3),
                                       round(yaw_of(p.pose.orientation), 4)] for p in path])
            f.write(json.dumps(rec) + "\n")
            f.flush()
    node.destroy_node()
    rclpy.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
