#!/usr/bin/env bash
# R-REC E-B07-REC-02 (stage 4): recovery ablation extended to n=6 seeds (2000-2005), with per-run recovery events
# (run_cl_fi.py --rec-events, observe only) and a BT reference: production BT only (noladder) and the UPSTREAM Nav2 BT
# with Spin (sim-only research launch; it also has no MPPI->RPP fallback). Policy strict (as E-B07-REC-01).
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-6}
OUT=$R/runs/navigation-benchmark/b07-rec2
M=nexwar_agent.bridges.nav2_nav
ONLY=u_trap,dead_end,goal_unreachable,narrow_backout,road_closure_alt,door_085,corridor_120,sf9_side_person_turn_L,l_corner,two_side_boxes
UB=$R/research/navbench/b07/nexwar_nav2_upstreambt.launch.py
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
declare -A SETS=(
  [prod]=""
  [noladder]="--set $M:RECOVER_AFTER_S=1e9 --set $M:EDGE_TRIES=0 --set $M:UTURN_MAX=0"
  [upstreambt_noladder]="--launch $UB --set $M:RECOVER_AFTER_S=1e9 --set $M:EDGE_TRIES=0 --set $M:UTURN_MAX=0"
  [fast10]="--set $M:RECOVER_AFTER_S=10.0"
  [no_uturn]="--set $M:UTURN_MAX=0"
  [no_edge]="--set $M:EDGE_TRIES=0")
LIST=(prod noladder upstreambt_noladder fast10 no_uturn no_edge)
[ "${ORDER:-fwd}" = rev ] && { R2=(); for ((i=${#LIST[@]}-1; i>=0; i--)); do R2+=("${LIST[$i]}"); done; LIST=("${R2[@]}"); }
for V in "${LIST[@]}"; do
  D=$OUT/$V
  [ -s $D/cl.json ] && { echo "skip $V (done)"; continue; }
  { [ -e $D/RUNNING ] || [ -e $D/stdout.txt ]; } && { echo "skip $V (started elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B07-REC-02-$V --cap B07 --layer L2-sim \
    --out $D --input "{\"only\":\"$ONLY\"}" --config "run_cl_fi.py --rec-events, strict, n=$N seed 2000, $V: ${SETS[$V]}, domain $NAVBENCH_DOMAIN" \
    --notes "In-memory constant overrides / sim-only research launch. Sim kinematic body; not real braking or gait." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl_fi.py --policy strict -n $N --only $ONLY ${SETS[$V]} \
      --params $R/deploy/nav2/params.yaml --rec-events --json $D/cl.json
  rm -f $D/RUNNING
  echo "DONE $V $(date +%T)"
done
