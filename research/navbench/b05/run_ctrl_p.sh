#!/usr/bin/env bash
# E-B05-CTRL-01, parallel-safe version of run_ctrl.sh (same runs, same arguments): skips a variant whose cl.json
# exists (done) or whose dir already has stdout.txt or RUNNING (started elsewhere). Domain from NAVBENCH_DOMAIN,
# order from ORDER=fwd|rev so two lanes can share the list.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b05/ctrl01
P=$R/runs/navigation-benchmark/b05/ctrl-params
OVL=/media/liang/E/navbench-wt/overlay-graceful/root/opt/ros/humble
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
LIST=(); for G in guard noguard; do for C in prod mppi rpp dwb shim_rpp graceful; do LIST+=("$G/$C"); done; done
[ "${ORDER:-fwd}" = rev ] && { R2=(); for ((i=${#LIST[@]}-1; i>=0; i--)); do R2+=("${LIST[$i]}"); done; LIST=("${R2[@]}"); }
for GC in "${LIST[@]}"; do
  G=${GC%/*}; C=${GC#*/}; D=$OUT/$G/$C
  [ -s $D/cl.json ] && { echo "skip $GC (done)"; continue; }
  { [ -e $D/RUNNING ] || [ -e $D/stdout.txt ]; } && { echo "skip $GC (started elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  PF=$P/params-$C.yaml; [ "$C" = prod ] && PF=$R/deploy/nav2/params.yaml
  EXTRA=(); [ "$C" = graceful ] && EXTRA+=(--overlay $OVL); [ "$G" = noguard ] && EXTRA+=(--no-guard)
  $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B05-CTRL-01-$G-$C --cap B05 --layer L2-sim \
    --out $D --input "{\"params\":\"$PF\"}" \
    --config "navbench nav2 backend, policy strict, n=$N seed 2000, 16 repo + 9 extra scenarios, $G, domain $NAVBENCH_DOMAIN" \
    --notes "Controller under all controller slots (prod = deploy/nav2/params.yaml unchanged). Sim: kinematic body, measured lidar cones; not real braking." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --policy strict -n $N --params $PF "${EXTRA[@]}" \
      --json $D/cl.json
  rm -f $D/RUNNING
  echo "DONE $GC $(date +%T)"
done
