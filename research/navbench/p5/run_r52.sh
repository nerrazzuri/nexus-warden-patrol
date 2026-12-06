#!/usr/bin/env bash
# R52 lane: production-faithful wall layer + rule-by-rule 2D check on stationary sets. Usage: run_r52.sh CORES SITE[,SITE..]
set -euo pipefail
R=/home/liang/Projects/D1_Max/navigation_research
H=$R/research/navbench/p5
O=$R/runs/navigation-benchmark/p5/r52
Q=$R/runs/navigation-benchmark/p0/q
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
MALL3=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
PL=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2
M1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out
SD03=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
A=/media/liang/E/archive/D1_Max/field-c40221/bags-1105
B="/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags"
SDBAG=/media/liang/E/navbench-wt/bagviews/nav-20261203-145355
declare -A MAP=([ROUTE2-static]=$MALL3 [PATROL1-static]=$MALL3 [PLAZAV4-plaza2-static]=$PL
                [PATROL3-1120-static]=$M1120 [NARROW-1120-static]=$M1120 [SD1203-POC-static]=$SD03)
declare -A BAG=([ROUTE2-static]=$A/avoid-route2-150512/lidar [PATROL1-static]=$A/avoid-patrol1-cut-145530-150230/lidar
                [PLAZAV4-plaza2-static]=$A/plaza-v4-152945-cut/lidar [PATROL3-1120-static]="$B/patrol3-1120-173434"
                [NARROW-1120-static]="$B/narrow-1120-175638" [SD1203-POC-static]=$SDBAG)
IFS=, read -ra SITES <<< "$2"
for S in "${SITES[@]}"; do
  [ -s "$O/$S/rows.jsonl" ] && { echo "skip $S"; continue; }
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-P5-R52-WALL-$S --cap B02 --layer offline-analysis \
    --out "$O/$S" --input "{\"site\":\"$S\"}" --config "r52_wall.py P_FR/P_F, lidars=rearcal-dog (cal 2026-10-08)" \
    --notes "R52: production Perception wall layer (front+calibrated rear, 1 s OR) + per-rule GlobalLocVerifier at the reference (not independent truth)" -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 nice -n 15 taskset -c "$1" $PY $H/r52_wall.py --map "${MAP[$S]}" --bag "${BAG[$S]}" \
    --queries "$Q/$S" --site "$S" --out "$O/$S" | tail -1 | cut -c1-200
  echo "DONE R52 $S $(date +%H:%M:%S)"
done
