#!/usr/bin/env bash
# R62 (stage 6, fills the 5 phase-5 NOT_RUN pairs) WRONG-MAP counterexamples: phase-1 query clouds run against a map of a DIFFERENT site (truth by construction:
# the robot is not in that map -> every acceptance is a confirmed false accept). Frozen U3 / tau 0.7 / amb 0.9.
# Usage: run_r51wm.sh CORES PAIR[,PAIR..]   PAIR = QSITE:MAPKEY
set -euo pipefail
R=/home/liang/Projects/D1_Max/navigation_research
O=$R/runs/navigation-benchmark/p6/r62wm
Q=$R/runs/navigation-benchmark/p0/q
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
declare -A MAP=([MALL3]=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
                [PLAZA2]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2
                [M1120]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out
                [SD03]=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1)
IFS=, read -ra PAIRS <<< "$2"
for P in "${PAIRS[@]}"; do
  S=${P%%:*}; M=${P##*:}; D="$O/${S}__on__${M}"
  [ -s "$D/rows_L.jsonl" ] && { echo "skip $P"; continue; }
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp "E-P6-R62-WRONGMAP-${S}-on-${M}" --cap B02 \
    --layer offline-analysis --out "$D" --input "{\"queries\":\"$S\",\"map\":\"$M\"}" --config "p0/run_methods.py all (frozen U3 evaluated later)" \
    --notes "R62 wrong-map (stage 6): queries of another site; every accept = confirmed false accept (truth by construction)" -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=4 nice -n 15 taskset -c "$1" $PY $R/research/navbench/p0/run_methods.py \
    --map "${MAP[$M]}" --queries "$Q/$S" --out "$D" | tail -1 | cut -c1-160
  echo "DONE R51WM $P $(date +%H:%M:%S)"
done
