#!/usr/bin/env bash
# R65 step 1b INVALID re-run (prereg addendum A: speed ratio outside [0.5,1.05] -> same seed once). Usage: run_r65b_rerun.sh CORES PACE TAG SEED SC1,SC2,..
set -u
R=/home/liang/Projects/D1_Max/navigation_research
WT=/media/liang/E/navbench-wt
OUT=$R/runs/navigation-benchmark/p6/r65b-$3-rerun
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
IFS=, read -ra SCS <<< "$5"
for S in "${SCS[@]}"; do
  V=base_legacy; D=$OUT/$V/$S; mkdir -p "$D"
  [ -s "$D/cl.json" ] && continue
  GATE_LOAD=12 $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run \
    --exp "E-P6-R65B-$3-RERUN-$V-$S-s$4" --cap B08 --layer L2-sim --out "$D" --input "{\"variant\":\"$V\",\"scenario\":\"$S\",\"pace\":$2,\"seed\":$4}" \
    --config "r55_run.py + run_cl_dev --metrics --pace $2 --src $WT/sf9dev-base --policy legacy -n 1 --seed $4 --only $S --movers2 domain $NAVBENCH_DOMAIN" \
    --notes "stage 6 R65 1b INVALID re-run (ratio<0.5), same seed once" -- \
    taskset -c "$1" nice -n 10 $R/.venv/bin/python $R/research/navbench/p5/r55_run.py --src $WT/sf9dev-base --policy legacy -n 1 --seed $4 \
    --extra $R/research/navbench/b08/scenarios_sf.json --only $S --movers2 --metrics --pace $2 --json "$D/cl.json" | tail -1 | cut -c1-120
  echo "DONE $V $S $(date +%T)"
done
