#!/usr/bin/env bash
# E-B02-LIO-01: FAST-LIO2 (ROS2 branch cc3c9e8, research workspace on E) on a field bag via play_fl.py.
# Usage: run_fastlio.sh OUTDIR BAG [RATE] [T0] [DUR]   ROS domain 93, localhost only. Research only.
set -u
OUT=$1; BAG=$2; RATE=${3:-0.5}; T0=${4:-0}; DUR=${5:-0}; CFG=${6:-fastlio_rslidar96.yaml}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p $OUT
export ROS_DOMAIN_ID=93 ROS_LOCALHOST_ONLY=1 FASTRTPS_DEFAULT_PROFILES_FILE=$HERE/fastdds_shm.xml RMW_IMPLEMENTATION=rmw_fastrtps_cpp
unset PYTHONPATH
set +u; source /opt/ros/humble/setup.bash
source /media/liang/E/navbench-wt/ws-lio/install/setup.bash; set -u
if pgrep -x fastlio_mapping >/dev/null; then echo "ABORT: a fastlio_mapping process is already running"; exit 3; fi
BIN=/media/liang/E/navbench-wt/ws-lio/install/fast_lio/lib/fast_lio/fastlio_mapping
# start the binary directly (nice execs it, so $! is the node itself) and always kill it on exit
nice -n 10 $BIN --ros-args --params-file $HERE/$CFG > $OUT/fastlio.log 2>&1 &
FL=$!
trap 'kill -INT $FL 2>/dev/null; sleep 2; kill -9 $FL 2>/dev/null' EXIT
sleep 3
nice -n 10 python3 $HERE/play_fl.py --bag "$BAG" --rate $RATE --t0 $T0 --dur $DUR --out $OUT/traj.csv > $OUT/player.log 2>&1
RC=$?
echo "fastlio peak RSS MB: $(awk '/VmHWM/{print int($2/1024)}' /proc/$FL/status 2>/dev/null)"
echo "player exit $RC"; tail -1 $OUT/player.log
