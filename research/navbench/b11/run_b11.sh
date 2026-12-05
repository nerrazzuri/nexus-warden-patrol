#!/usr/bin/env bash
# R-B11 E-B11-COMBO-01 (stage 4): small incremental combination on ONE safety baseline, closed loop (L2 sim), prod Nav2
# params, run_cl_dev --metrics, n=3 seed 2000:
#   b0  field baseline: band legacy (field default)
#   b1  b0 + SF9 research patch (/media/liang/E/navbench-wt/sf9fix, CODE_COMPLETE, not merged)
#   b2  b1 + geometric yield (research prototype sf_policies, TTC 3 s)
# on the 24 base scenarios (no-regression), and b2 also on the 17 R-SF scenarios (b0/b1 there = sf01 legacy/sf9fix).
# Elevation map and R06 cannot enter this 2D sim -> not part of this ablation (reported separately, offline).
set -u
cd "$(dirname "$0")/../../.."
R=$PWD; N=${N:-3}; OUT=$R/runs/navigation-benchmark/b11/combo01
SF9=/media/liang/E/navbench-wt/sf9fix; SC=$R/research/navbench/b08/scenarios_sf.json
BASE=$(python3 -c "import json; print(','.join(s['name'] for s in json.load(open('$R/tools/navbench_scenarios.json'))['scenarios']+json.load(open('$R/research/navbench/b05/scenarios_extra.json'))['scenarios']))")
SFS=$(python3 -c "import json; print(','.join(s['name'] for s in json.load(open('$SC'))['scenarios']))")
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
declare -A ARGS=([b0]="--policy legacy" [b1]="--policy legacy --src $SF9" [b2]="--policy legacy --src $SF9 --yield-ttc 3" [b2sf]="--policy legacy --src $SF9 --yield-ttc 3 --movers2")
declare -A ONLY=([b0]="$BASE" [b1]="$BASE" [b2]="$BASE" [b2sf]="$SFS")
# base scenarios come from the default --extra (scenarios_extra.json); the SF set needs --extra scenarios_sf.json
declare -A EXT=([b0]="" [b1]="" [b2]="" [b2sf]="--extra $SC")
LIST=(b0 b1 b2 b2sf)
[ "${ORDER:-fwd}" = rev ] && LIST=(b2sf b2 b1 b0)
for V in "${LIST[@]}"; do
  D=$OUT/$V
  [ -s $D/cl.json ] && { echo "skip $V (done)"; continue; }
  { [ -e $D/RUNNING ] || [ -e $D/stdout.txt ]; } && { echo "skip $V (started elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B11-COMBO-01-$V --cap B11 --layer L2-sim \
    --out $D --config "run_cl_dev --metrics ${ARGS[$V]}, n=$N seed 2000, domain $NAVBENCH_DOMAIN" \
    --notes "Incremental ablation on one safety baseline (research patches in memory / separate worktree). Sim only." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl_dev.py ${ARGS[$V]} -n $N --params $R/deploy/nav2/params.yaml \
      ${EXT[$V]} --only ${ONLY[$V]} --metrics --json $D/cl.json
  rm -f $D/RUNNING
  echo "DONE $V $(date +%T)"
done
