#!/usr/bin/env bash
# re-run B04 evaluation (eval-v2: tangent heading fill for NavFn/Theta*, start-zone split) for given maps
set -u
cd "$(dirname "$0")/../../.."
declare -A MAPS=(
  [SD1203]=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
  [MALL3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
  [OFFICE3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/site/maps/office-c40221/3
  [HALL-OUT]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/outdoor-lc
  [HALL-IN]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/indoor-lc
  [PLAZA2]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2)
R=runs/navigation-benchmark/b04
for M in "$@"; do
  ARGS=""; for V in prod_lattice lattice_noreverse hybrid_reeds smac2d navfn_astar thetastar; do ARGS="$ARGS $V=$R/$M/$V/results.jsonl"; done
  env -u PYTHONPATH research/.venv/bin/python research/navbench/ledger.py run --exp E-B04-EVAL2-$M --cap B04 --layer offline-analysis \
    --out $R/$M/eval2/log --notes "eval-v2: tangent heading fill for planners that publish yaw 0; oracle collisions split start zone (first SKIP_START_M=0.5 m, skipped by production route_check) vs rest" -- \
    nice -n 15 research/.venv/bin/python research/navbench/b04/evaluate.py --map-dir ${MAPS[$M]} --queries $R/$M/prep/queries.json --results $ARGS --out $R/$M/eval2
done
