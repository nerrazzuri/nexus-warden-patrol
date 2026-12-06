#!/usr/bin/env bash
# R65 step 1b (prereg p6-prereg.md addendum A): R56 SF set under --pace PACE, three arms interleaved per scenario.
# Usage: NAVBENCH_DOMAIN=NN run_r65b.sh CORES PACE TAG
set -u
R=/home/liang/Projects/D1_Max/navigation_research
WT=/media/liang/E/navbench-wt
OUT=$R/runs/navigation-benchmark/p6/r65b-$3
SC_SF=$R/research/navbench/b08/scenarios_sf.json
SF17=sfb_FO_S1.5,sfb_LA_S1.5,sfb_FO_S2.5,sfb_LA_S2.5,sfb_FO_S3.5,sfb_LA_S3.5,sfb_FO_S8,sfb_LA_S8,sfb_RO_S2.5,sfb_PASS_S2.5,sfb_RO_S8,sfb_PASS_S8,sfd_oncoming,sfd_oncoming_y,sfd_cross,sfd_cross_y,sfd_cross_fast
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
declare -A A=(
  [dev_sf9]="--src $WT/sf9dev --policy legacy"
  [base_legacy]="--src $WT/sf9dev-base --policy legacy"
  [base_strict]="--src $WT/sf9dev-base --policy strict")
IFS=, read -ra SCS <<< "$SF17"
for S in "${SCS[@]}"; do
  for V in dev_sf9 base_legacy base_strict; do
    D=$OUT/$V/$S
    [ -s "$D/cl.json" ] && { echo "skip $V $S"; continue; }
    mkdir -p "$D"
    while pgrep -f "[m]j_eval.py" >/dev/null; do echo "$(date +%T) X2 mj_eval running, wait" >&2; sleep 60; done
    GATE_LOAD=12 $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run \
      --exp "E-P6-R65B-$3-$V-$S" --cap B08 --layer L2-sim --out "$D" --input "{\"variant\":\"$V\",\"scenario\":\"$S\",\"pace\":$2}" \
      --config "r55_run.py + run_cl_dev --metrics --pace $2 ${A[$V]} -n 3 --seed 2000 --only $S --movers2 domain $NAVBENCH_DOMAIN" \
      --notes "stage 6 R65 step 1b; prereg p6-prereg.md addendum A; sim kinematic body, scripted people; not real braking" -- \
      taskset -c "$1" nice -n 10 $R/.venv/bin/python $R/research/navbench/p5/r55_run.py ${A[$V]} -n 3 --seed 2000 \
      --extra $SC_SF --only $S --movers2 --metrics --pace $2 --json "$D/cl.json" | tail -1 | cut -c1-120
    echo "DONE $V $S $(date +%T)"
  done
done
