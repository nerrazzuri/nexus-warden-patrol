#!/usr/bin/env bash
# E-B02-RELOC-01 round 1 (virtual queries). Sequential, nice 15, 2 BLAS threads.
set -u
cd "$(dirname "$0")/../../.."
PY=/media/liang/E/navbench-wt/venv-b01/bin/python
declare -A MAPS=(
  [SD1203]=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
  [MALL3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
  [HALL-OUT]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/outdoor-lc
  [HALL-IN]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/indoor-lc
  [PLAZA2]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2)
for M in HALL-IN SD1203 MALL3 PLAZA2 HALL-OUT; do   # unaffected maps first (12-05 replay defect)
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B02-RELOC-01v2-$M --cap B02 --layer offline-analysis \
    --out runs/navigation-benchmark/b02-reloc-v2/$M --input "{\"map\":\"${MAPS[$M]}\"}" \
    --config "v2 off-grid virtual queries n=40 seed=7, SC db 1 m, noise 2cm, dropout 50%; R01 proxy prior N(1m,15deg); R02 5deg; R03 15->2.5deg; R04 upstream SC (b463bb71); R05 kiss_matcher 1.0.2 v0.2 quatro; R06 union; common gate small_gicp GICP" \
    --notes "Truth by construction; virtual scans are optimistic (upper bound for real scans). SC licence CC BY-NC-SA (research only)." -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 nice -n 15 $PY research/navbench/b02/reloc_bench.py --map ${MAPS[$M]} --n 40 \
      --out runs/navigation-benchmark/b02-reloc-v2/$M
done
