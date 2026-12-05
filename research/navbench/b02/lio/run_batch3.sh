#!/usr/bin/env bash
# R-LIO batch 3: LIO-SAM ros2 (237878d) on the three E-B02-LIO-01 bags, sequential, rate 0.5, domain 93.
# Variant rz90: cloud rotated +90 deg about the lidar spin axis (the native frame puts gravity on x = pitch 90 deg and
# LIO-SAM's IMU preintegration aborts with gtsam IndeterminantLinearSystemException at x4 -- liosam-smoke2/-noise10).
# IMU orientation: imu_filter_madgwick 6-axis (no magnetometer). Loop closure = upstream default (on) -> this is the
# MAPPING output (/lio_sam/mapping/odometry), not a pure odometry. Consistency vs on-robot Super-LIO only.
set -u
cd "$(dirname "$0")/../../../.."
R=$PWD; L=$R/research/navbench/b02/lio; OUT=$R/runs/navigation-benchmark/b02-lio
ev() { env -u PYTHONPATH bash -c "set +u; source /opt/ros/humble/setup.bash; python3 $L/eval_traj.py --cand $1 --bag '$2' --out $3" > /dev/null 2>&1; }
while read -r NAME BAG; do
  O=$OUT/liosam-rz90-$NAME; mkdir -p $O
  [ -s $O/eval.json ] || { $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp R-LIO-liosam-rz90-$NAME --cap B02 --layer L1-replay --out $O --input "{\"bag\":\"$BAG\"}" --config "LIO-SAM ros2 237878d, liosam_airy96_rz90.yaml, madgwick 6-axis, rate 0.5, SHM DDS, loop closure on" --notes "Front lidar + built-in IMU (g->m/s^2), production extrinsic (read-only copy) x Rz90. Consistency vs on-robot Super-LIO only; yaw from a 6-axis filter is relative." -- $L/run_liosam.sh $O/run "$BAG" 0.5 0 0 liosam_airy96_rz90.yaml 90; ev $O/run/traj.csv "$BAG" $O/eval.json; }
  echo "DONE $NAME $(date +%T)"
done <<EOF
ROUTE2 /media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512/lidar
NARROW1120 /media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/narrow-1120-175638
PLAZAV4 /media/liang/E/archive/D1_Max/field-c40221/bags-1105/plaza-v4-152945-cut/lidar
EOF
