#!/usr/bin/env bash
# run_sf2.sh = run_sf.sh restricted to the 17 R-SF scenarios (--only); same outputs / markers. R-SF-01 (stage 4, R-SF1/9/11): band policies + SF9 boundary + geometric yield, Nav2 closed loop (prod params), the 17
# research scenarios in research/navbench/b08/scenarios_sf.json (movers that hold / yield / move while the robot stands:
# run_cl_dev.py --movers2), per-tick metrics + truth judge on. n=3 seeds from 2000.
# Variants:
#   strict        production code, band strict (research baseline / bench default family)
#   legacy        production code, band legacy (field default)
#   sf9fix        SF9 fix branch (safety/sf9-departure-turn e8e5f260), band legacy
#   watch         research fourth band policy (sf_policies.py)
#   strict_y3     strict + geometric yield, TTC 3 s
#   watch_y3      watch + geometric yield, TTC 3 s
# Parallel-safe like run_metric.sh. Needs NAVBENCH_DOMAIN; ORDER=fwd|rev.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b08/sf01
SF9=/media/liang/E/navbench-wt/sf9fix
SC=$R/research/navbench/b08/scenarios_sf.json
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
declare -A ARGS=(
  [strict]="--policy strict"
  [legacy]="--policy legacy"
  [sf9fix]="--policy legacy --src $SF9"
  [watch]="--policy watch"
  [strict_y3]="--policy strict --yield-ttc 3"
  [watch_y3]="--policy watch --yield-ttc 3")
LIST=(strict legacy sf9fix watch strict_y3 watch_y3)
[ "${ORDER:-fwd}" = rev ] && { R2=(); for ((i=${#LIST[@]}-1; i>=0; i--)); do R2+=("${LIST[$i]}"); done; LIST=("${R2[@]}"); }
for V in "${LIST[@]}"; do
  D=$OUT/$V
  [ -s $D/cl.json ] && { echo "skip $V (done)"; continue; }
  # own marker: RUNNING files in legacy..watch_y3 only hold off the first lane (run_sf.sh ran ALL scenarios)
  { [ -e $D/RUNNING2 ] || [ -e $D/stdout.txt ]; } && { echo "skip $V (started elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING2
  $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp R-SF-01-$V --cap B08 --layer L2-sim \
    --out $D --input "{\"scenarios\":\"$SC\",\"params\":\"deploy/nav2/params.yaml\"}" \
    --config "navbench nav2 + run_cl_dev --movers2 --metrics, ${ARGS[$V]}, n=$N seed 2000, 17 R-SF scenarios, domain $NAVBENCH_DOMAIN" \
    --notes "R-SF1/9/11 research prototypes (in memory, research only). Sim: kinematic body, scripted people; not real braking." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl_dev.py ${ARGS[$V]} -n $N --params $R/deploy/nav2/params.yaml \
      --extra $SC --only sfb_FO_S1.5,sfb_LA_S1.5,sfb_FO_S2.5,sfb_LA_S2.5,sfb_FO_S3.5,sfb_LA_S3.5,sfb_FO_S8,sfb_LA_S8,sfb_RO_S2.5,sfb_PASS_S2.5,sfb_RO_S8,sfb_PASS_S8,sfd_oncoming,sfd_oncoming_y,sfd_cross,sfd_cross_y,sfd_cross_fast --movers2 --metrics --json $D/cl.json
  rm -f $D/RUNNING2 $D/RUNNING
  echo "DONE $V $(date +%T)"
done
