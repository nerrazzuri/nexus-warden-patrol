#!/usr/bin/env bash
# R65 step 1 (prereg p6-prereg.md §4): reproduce sfd_cross seed 2004 - dev_sf9 / base_legacy / base_strict, 5 repeats
# each, SAME seed, sequential, interleaved by repeat (rep1: dev, legacy, strict; rep2: ...) so drift over time hits all arms.
# Usage: NAVBENCH_DOMAIN=NN run_r65.sh CORES
set -u
R=/home/liang/Projects/D1_Max/navigation_research
WT=/media/liang/E/navbench-wt
OUT=$R/runs/navigation-benchmark/p6/r65
SC_SF=$R/research/navbench/b08/scenarios_sf.json
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
declare -A A=(
  [dev_sf9]="--src $WT/sf9dev --policy legacy"
  [base_legacy]="--src $WT/sf9dev-base --policy legacy"
  [base_strict]="--src $WT/sf9dev-base --policy strict")
for k in 1 2 3 4 5; do
  for V in dev_sf9 base_legacy base_strict; do
    D=$OUT/$V/rep$k
    [ -s "$D/cl.json" ] && { echo "skip $V rep$k"; continue; }
    mkdir -p "$D"
    while pgrep -f "[m]j_eval.py" >/dev/null; do echo "$(date +%T) X2 mj_eval running, wait" >&2; sleep 60; done
    GATE_LOAD=12 $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run \
      --exp "E-P6-R65-SFDCROSS2004-$V-rep$k" --cap B08 --layer L2-sim --out "$D" --input "{\"variant\":\"$V\",\"rep\":$k}" \
      --config "r55_run.py + run_cl_dev --metrics ${A[$V]} -n 1 --seed 2004 --only sfd_cross --movers2 domain $NAVBENCH_DOMAIN" \
      --notes "stage 6 R65 step 1; prereg p6-prereg.md; sim kinematic body, scripted people; not real braking" -- \
      taskset -c "$1" nice -n 10 $R/.venv/bin/python $R/research/navbench/p5/r55_run.py ${A[$V]} -n 1 --seed 2004 \
      --extra $SC_SF --only sfd_cross --movers2 --metrics --json "$D/cl.json" | tail -1 | cut -c1-160
    echo "DONE $V rep$k $(date +%T)"
  done
done
