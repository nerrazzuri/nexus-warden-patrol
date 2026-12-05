#!/usr/bin/env bash
# E-B01-STVL-01: Nav2 STVL 2.3.4 (apt deb extracted to an overlay on E, not installed) replacing the LOCAL costmap
# obstacle layer, fed by the same production perception outputs (/nexwar/obs_occ marks, /nexwar/obs_free frustum
# clears). guard / noguard; baseline = E-B05-CTRL-01 prod guard / noguard (same params otherwise).
# RUN ONLY AT LOW LOAD (user 12-05): check loadavg.log first; results under high load are PROVISIONAL.
# ROS domain 90, nice 10.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b01-stvl
OVL=/media/liang/E/navbench-wt/overlay-stvl/root/opt/ros/humble
export NAVBENCH_DOMAIN=${NAVBENCH_DOMAIN:-90}   # overridable; run_cl.py also locks the domain
for G in guard noguard; do
  D=$OUT/$G; [ -s $D/cl.json ] && { echo "skip $G (done)"; continue; }
  [ -e $D/RUNNING ] && { echo "skip $G (running elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  EXTRA=(); [ "$G" = noguard ] && EXTRA+=(--no-guard); mkdir -p $OUT/$G
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B01-STVL-01-$G --cap B01 --layer L2-sim \
    --out $OUT/$G --notes "STVL 2.3.4 local costmap layer over production perception outputs; band strict; $G; $N seeds. Not an independent perception chain; voxel_decay 3 s untuned." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --policy strict -n $N \
      --params $R/research/navbench/params/params-stvl.yaml --overlay $OVL "${EXTRA[@]}" --json $OUT/$G/cl.json
  rm -f $D/RUNNING
done
