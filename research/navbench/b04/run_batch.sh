#!/usr/bin/env bash
# E-B04-PLAN-01: offline single-shot planning on real site maps, production Smac Lattice + candidates,
# scored by the independent oracle. Sequential; one planner_server at a time; isolated DDS domain 87.
set -u
ROOT=$(cd "$(dirname "$0")/../../.." && pwd); cd "$ROOT"
PY="env -u PYTHONPATH research/.venv/bin/python"
RUNS=runs/navigation-benchmark/b04
declare -A MAPS=(
  [SD1203]=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
  [MALL3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
  [OFFICE3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/site/maps/office-c40221/3
  [HALL-OUT]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/outdoor-lc
  [HALL-IN]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/indoor-lc
  [PLAZA2]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2)
VARIANTS="prod_lattice lattice_noreverse hybrid_reeds smac2d navfn_astar thetastar"
for M in SD1203 MALL3 OFFICE3 HALL-OUT HALL-IN PLAZA2; do
  D=${MAPS[$M]}; P=$RUNS/$M/prep
  mkdir -p $P
  $PY research/navbench/ledger.py run --exp E-B04-PREP-$M --cap B04 --layer offline-analysis --out $P/log \
    --input "{\"map\":\"$M\",\"path\":\"$D\"}" --config "starts=8 per_start=pass:6,reject:3,undetermined:2 oracle_res=0.1 seed=7" -- \
    nice -n 10 research/.venv/bin/python research/navbench/b04/prepare.py --map-dir $D --out $P --starts 8
  ARGS=""
  for V in $VARIANTS; do
    O=$RUNS/$M/$V
    $PY research/navbench/ledger.py run --exp E-B04-PLAN-$M-$V --cap B04 --layer offline-analysis --out $O/log \
      --input "{\"map\":\"$M\",\"path\":\"$D\"}" --input "{\"queries\":\"$P/queries.json\"}" \
      --config "variant=$V derived from deploy/nav2/params.yaml (see $O/params-changes.txt)" \
      --notes "ROS_DOMAIN_ID=87 ROS_LOCALHOST_ONLY=1; static map only (no obstacle layer)" -- \
      timeout 3600 research/navbench/b04/run_variant.sh $P $V $O
    ARGS="$ARGS $V=$O/results.jsonl"
  done
  $PY research/navbench/ledger.py run --exp E-B04-EVAL-$M --cap B04 --layer offline-analysis --out $RUNS/$M/eval/log -- \
    research/.venv/bin/python research/navbench/b04/evaluate.py --map-dir $D --queries $P/queries.json --results $ARGS --out $RUNS/$M/eval
done
