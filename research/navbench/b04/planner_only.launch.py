"""Research-only launch: map_server + planner_server (+ global_costmap inside it) + lifecycle manager + static TF.
Params come from a file derived from deploy/nav2/params.yaml (see make_params.py). Run in an isolated ROS_DOMAIN_ID."""
import os
from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    params = os.environ["NAVBENCH_PARAMS"]
    map_yaml = os.environ["NAVBENCH_MAP"]
    return LaunchDescription([
        Node(package="tf2_ros", executable="static_transform_publisher", name="tf_map_odom",
             arguments=["--frame-id", "map", "--child-frame-id", "odom"]),
        Node(package="tf2_ros", executable="static_transform_publisher", name="tf_odom_base",
             arguments=["--frame-id", "odom", "--child-frame-id", "base_link"]),
        Node(package="nav2_map_server", executable="map_server", name="map_server", output="screen",
             parameters=[{"yaml_filename": map_yaml, "use_sim_time": False}]),
        Node(package="nav2_planner", executable="planner_server", name="planner_server", output="screen",
             parameters=[params]),
        Node(package="nav2_lifecycle_manager", executable="lifecycle_manager", name="lifecycle_manager_bench",
             output="screen",
             parameters=[{"use_sim_time": False, "autostart": True, "node_names": ["map_server", "planner_server"]}]),
    ])
