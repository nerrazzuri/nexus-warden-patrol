#!/usr/bin/env bash
# Run one planner variant over a prepared query set. Isolated DDS domain; nice 10; planner_server is single-threaded.
# usage: run_variant.sh <prep_dir> <variant> <out_dir>
set -u
PREP=$(realpath "$1"); VAR=$2; OUT=$(realpath -m "$3")
ROOT=$(cd "$(dirname "$0")/../../.." && pwd)
mkdir -p "$OUT"
env -u PYTHONPATH "$ROOT/research/.venv/bin/python" "$ROOT/research/navbench/b04/make_params.py" --variant "$VAR" --out "$OUT/params.yaml" > "$OUT/params-changes.txt"
set +u; source /opt/ros/humble/setup.bash; set -u
export ROS_DOMAIN_ID=87 ROS_LOCALHOST_ONLY=1 NAVBENCH_PARAMS="$OUT/params.yaml" NAVBENCH_MAP="$PREP/map.yaml"
nice -n 10 ros2 launch "$ROOT/research/navbench/b04/planner_only.launch.py" > "$OUT/launch.log" 2>&1 &
LPID=$!
sleep 6
nice -n 10 python3 "$ROOT/research/navbench/b04/nav2_plan_client.py" "$PREP/queries.json" "$OUT/results.jsonl" 15
RC=$?
kill -INT $LPID; sleep 3; kill -TERM $LPID 2>/dev/null; wait $LPID 2>/dev/null
# stop only our own nodes: processes whose environment carries this run's NAVBENCH_PARAMS (never match by cmdline)
for pid in $(pgrep -u "$USER" -f "map_server|planner_server|lifecycle_manager|static_transform_publisher"); do
  if tr '\0' '\n' < /proc/$pid/environ 2>/dev/null | grep -qx "NAVBENCH_PARAMS=$OUT/params.yaml"; then kill -TERM $pid; fi
done
exit $RC
