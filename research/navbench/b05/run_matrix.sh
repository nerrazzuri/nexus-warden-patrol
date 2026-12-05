#!/usr/bin/env bash
# E-B05-CL-01 matrix: 23 scenarios x n seeds x {legacy, strict, sealed (base), legacy (SF9 fix)}.
# Sequential; isolated ROS domain 87, localhost only; nice 10.
set -u
cd "$(dirname "$0")/../../.."
N=${N:-3}
OUT=runs/navigation-benchmark/b05/cl01
export NAVBENCH_DOMAIN=87
for V in legacy strict sealed legacy-sf9fix; do
  POL=${V%%-*}; SRC=$PWD
  [ "$V" = legacy-sf9fix ] && SRC=/media/liang/E/navbench-wt/sf9fix
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B05-CL-01-$V --cap B05 --layer L2-sim \
    --out $OUT/$V --notes "tools/navbench nav2 backend (production Nav2 params + agent bridge/guard), measured lidar cones, 15 repo + 8 research scenarios x $N seeds, band=$POL, src=$SRC. Kinematic sim, not braking/terrain evidence." -- \
    nice -n 10 .venv/bin/python research/navbench/b05/run_cl.py --src $SRC --policy $POL -n $N --json $OUT/$V/cl.json
done
