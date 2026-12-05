#!/usr/bin/env bash
# E-B07-REC-01: recovery strategy ablation in the navbench Nav2 closed loop (production stack, strict band policy).
# Production recovery = the AGENT's ladder (nexwar_agent/bridges/nav2_nav.py: replan -> retreat along own track ->
# self-maneuver; corridor U-turn takeover; edge unstick). Route-checked paths go to controller FollowPath directly,
# so the Nav2 BT recovery (clear / wait / BackUp) only acts on NavigateToPose goals.
# Variants override module constants IN MEMORY (run_cl.py --set, recorded in output); no file is changed.
#   prod      : as shipped
#   noladder  : RECOVER_AFTER_S=1e9, EDGE_TRIES=0, UTURN_MAX=0  (only Nav2's own BT recovery left)
#   no_uturn  : UTURN_MAX=0
#   no_edge   : EDGE_TRIES=0
#   fast10    : RECOVER_AFTER_S=10 (ladder starts after 10 s without progress instead of 20 s)
# ROS domain 89 (CTRL 87, CM 88). nice 10.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b07-rec
export NAVBENCH_DOMAIN=${NAVBENCH_DOMAIN:-89}   # overridable; run_cl.py also locks the domain
M=nexwar_agent.bridges.nav2_nav
ONLY=u_trap,dead_end,goal_unreachable,narrow_backout,road_closure_alt,door_085,corridor_120,sf9_side_person_turn_L,l_corner,two_side_boxes
declare -A SETS=(
  [prod]=""
  [noladder]="--set $M:RECOVER_AFTER_S=1e9 --set $M:EDGE_TRIES=0 --set $M:UTURN_MAX=0"
  [no_uturn]="--set $M:UTURN_MAX=0"
  [no_edge]="--set $M:EDGE_TRIES=0"
  [fast10]="--set $M:RECOVER_AFTER_S=10.0")
for V in prod noladder no_uturn no_edge fast10; do
  D=$OUT/$V; [ -s $D/cl.json ] && { echo "skip $V (done)"; continue; }
  [ -e $D/RUNNING ] && { echo "skip $V (running elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  mkdir -p $OUT/$V
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B07-REC-01-$V --cap B07 --layer L2-sim \
    --out $OUT/$V --input "{\"only\":\"$ONLY\"}" --config "navbench nav2, strict, n=$N seed 2000, $V: ${SETS[$V]}" \
    --notes "In-memory constant overrides (research only). Sim kinematic body; not real braking or real gait." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --policy strict -n $N --only $ONLY ${SETS[$V]} \
      --json $OUT/$V/cl.json
  rm -f $D/RUNNING
done
