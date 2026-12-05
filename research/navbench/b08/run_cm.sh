#!/usr/bin/env bash
# E-B08-CM-01: Nav2 Humble collision_monitor (stop zone 0.2 m ahead + footprint approach 1.2 s) between controller
# and bridge, on the production stack (params unchanged otherwise), band policy strict. With / without the agent's
# ObstacleGuard. Compare with E-B05-CTRL-01 prod guard / noguard. ROS domain 88 (CTRL uses 87), nice 10.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b08-cm-r2   # r1 (b08-cm) ran under high load: PROVISIONAL
PF=$R/research/navbench/params/params-cm.yaml
export NAVBENCH_DOMAIN=${NAVBENCH_DOMAIN:-88}   # overridable; run_cl.py also locks the domain
for G in guard noguard; do
  D=$OUT/$G; [ -s $D/cl.json ] && { echo "skip $G (done)"; continue; }
  [ -e $D/RUNNING ] && { echo "skip $G (running elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  EXTRA=(); [ "$G" = noguard ] && EXTRA+=(--no-guard)
  mkdir -p $OUT/$G
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B08-CM-01r2-$G --cap B08 --layer L2-sim \
    --out $OUT/$G --input "{\"params\":\"$PF\",\"launch\":\"research/navbench/b08/nexwar_nav2_cm.launch.py\"}" \
    --config "navbench nav2, strict, n=$N seed 2000, CM stop 0.2 m front + approach 1.2 s on /nexwar/obs_occ, $G" \
    --notes "Research launch copy; deploy files untouched. Sim kinematic body; not real braking." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --policy strict -n $N \
      --params $PF --launch $R/research/navbench/b08/nexwar_nav2_cm.launch.py "${EXTRA[@]}" \
      --json $OUT/$G/cl.json
  rm -f $D/RUNNING
done
