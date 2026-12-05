#!/usr/bin/env bash
# E-B05-CL-01 r2: low-load rerun of the band-policy matrix (r1 in cl01/: legacy/strict load unrecorded, sealed and
# sf9fix under high load -> PROVISIONAL). Same code, scenarios, seeds; adds late-tick instrumentation. Domain 92.
set -u
cd "$(dirname "$0")/../../.."
N=${N:-3}
OUT=runs/navigation-benchmark/b05/cl01-r2
export NAVBENCH_DOMAIN=${NAVBENCH_DOMAIN:-92}   # overridable; run_cl.py also locks the domain
for V in legacy strict sealed legacy-sf9fix; do
  D=$OUT/$V; [ -s $D/cl.json ] && { echo "skip $V (done)"; continue; }
  [ -e $D/RUNNING ] && { echo "skip $V (running elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  POL=${V%%-*}; SRC=$PWD
  [ "$V" = legacy-sf9fix ] && SRC=/media/liang/E/navbench-wt/sf9fix
  mkdir -p $OUT/$V
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B05-CL-01r2-$V --cap B05 --layer L2-sim \
    --out $OUT/$V --notes "Low-load rerun. tools/navbench nav2 backend, measured lidar cones, 15 repo + extra scenarios x $N seeds, band=$POL, src=$SRC. Kinematic sim, not braking/terrain evidence." -- \
    nice -n 10 .venv/bin/python research/navbench/b05/run_cl.py --src $SRC --policy $POL -n $N --json $OUT/$V/cl.json
  rm -f $D/RUNNING
done
