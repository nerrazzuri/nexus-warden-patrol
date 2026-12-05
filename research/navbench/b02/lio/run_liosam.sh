#!/usr/bin/env bash
# R-LIO: LIO-SAM (ros2 branch 237878d, research workspace on E) on a field bag via play_fl.py, with the built-in IMU's
# orientation estimated by imu_filter_madgwick (imu_tools 2.1.6, GPL-3.0, research tool only) WITHOUT magnetometer:
# 6-axis estimate, yaw relative -- NOT a measured 9-axis orientation. Acceleration scaled g -> m/s^2 by the player.
# Usage: run_liosam.sh OUTDIR BAG [RATE] [T0] [DUR]   ROS domain 93, localhost only, SHM-only DDS. Research only.
set -u
OUT=$1; BAG=$2; RATE=${3:-0.5}; T0=${4:-0}; DUR=${5:-0}; CFG=${6:-liosam_airy96.yaml}; ROTZ=${7:-0}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p $OUT
export ROS_DOMAIN_ID=93 ROS_LOCALHOST_ONLY=1 FASTRTPS_DEFAULT_PROFILES_FILE=$HERE/fastdds_shm.xml RMW_IMPLEMENTATION=rmw_fastrtps_cpp
unset PYTHONPATH
set +u; source /opt/ros/humble/setup.bash
source /media/liang/E/navbench-wt/ws-lio/install/setup.bash; set -u
for b in fastlio_mapping lio_sam_imagePr lio_sam_mapOpti imu_filter_madg; do
  if pgrep -x $b >/dev/null; then echo "ABORT: a $b process is already running"; exit 3; fi
done
L=/media/liang/E/navbench-wt/ws-lio/install/lio_sam/lib/lio_sam
M=/media/liang/E/navbench-wt/ws-lio/install/imu_filter_madgwick/lib/imu_filter_madgwick/imu_filter_madgwick_node
PIDS=()
nice -n 10 $M --ros-args --params-file $HERE/madgwick.yaml -r imu/data_raw:=/fl/imu -r imu/data:=/fl/imu_filtered \
  > $OUT/madgwick.log 2>&1 & PIDS+=($!)
for n in imuPreintegration imageProjection featureExtraction mapOptimization; do
  nice -n 10 $L/lio_sam_$n --ros-args --params-file $HERE/$CFG > $OUT/$n.log 2>&1 & PIDS+=($!)
done
# base_link -> lidar_link identity (upstream launch gets it from robot_state_publisher; only transformFusion uses it)
nice -n 10 ros2 run tf2_ros static_transform_publisher --frame-id base_link --child-frame-id lidar_link > $OUT/tf.log 2>&1 & PIDS+=($!)
trap 'kill -INT ${PIDS[*]} 2>/dev/null; sleep 2; kill -9 ${PIDS[*]} 2>/dev/null' EXIT
sleep 4
nice -n 10 python3 $HERE/play_fl.py --bag "$BAG" --rate $RATE --t0 $T0 --dur $DUR --acc-scale 9.80511 --rot-z-deg $ROTZ \
  --odom-topic /lio_sam/mapping/odometry --odom-best-effort --out $OUT/traj.csv > $OUT/player.log 2>&1
RC=$?
for i in ${!PIDS[@]}; do echo "pid ${PIDS[$i]} peak RSS MB: $(awk '/VmHWM/{print int($2/1024)}' /proc/${PIDS[$i]}/status 2>/dev/null)"; done
echo "player exit $RC"; tail -1 $OUT/player.log
