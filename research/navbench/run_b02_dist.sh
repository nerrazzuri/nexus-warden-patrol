#!/usr/bin/env bash
# E-B02-DIST-01 over the real maps (sequential, nice 19)
set -u
cd "$(dirname "$0")/../.."
PY="env -u PYTHONPATH research/.venv/bin/python"
declare -A MAPS=(
  [SD1203]=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
  [MALL3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
  [HALL-OUT]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/outdoor-lc
  [HALL-IN]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/indoor-lc
  [PLAZA2]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2)
for M in SD1203 MALL3 HALL-IN HALL-OUT PLAZA2; do
  PROBE=""; [ $M = SD1203 ] && PROBE="--probe=-1.92,-4.70;-0.53,-5.76;-1.29,0.23"   # C, A, B sensor positions
  $PY research/navbench/ledger.py run --exp E-B02-DIST-01-$M --cap B02 --layer offline-analysis \
    --out runs/navigation-benchmark/b02-dist/$M --input "{\"map\":\"${MAPS[$M]}\"}" \
    --config "res=0.3 radius=30 yaw_step=5 step=4 max_pos=250 free_weight=1" \
    --notes "virtual scans from map: alias rate is a LOWER bound of real ambiguity" -- \
    nice -n 19 research/.venv/bin/python research/navbench/b02_distinct.py --map ${MAPS[$M]} \
      --out runs/navigation-benchmark/b02-dist/$M --max-pos 250 $PROBE
done
