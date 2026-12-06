#!/usr/bin/env bash
# R63 fit decomposition lane, sites sequential. Usage: run_r63fit.sh SITE[,SITE..]
set -u
R=/home/liang/Projects/D1_Max/navigation_research; H=$R/research/navbench/p6; O=$R/runs/navigation-benchmark/p6/r63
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
mkdir -p $O
IFS=, read -ra SITES <<< "$1"
for S in "${SITES[@]}"; do
  [ -s "$O/$S.jsonl" ] && { echo "skip $S"; continue; }
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-P6-R63-FITDECOMP-$S --cap B02 --layer offline-analysis \
    --out "$O/$S.run" --input "{\"site\":\"$S\",\"rows\":\"p5/r53/$S/r53.jsonl u3 STILL\"}" \
    --config "r63_fitdecomp.py: prod wall P_FR (rearcal-dog), Matcher sigma 0.1/0.2/0.3, local opt +-0.3m/+-3deg" \
    --notes "R63 low-load: decompose 2D-check rejection of R53 still rows (score / pose precision / map representation / clutter); production constants unchanged" -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 $PY $H/r63_fitdecomp.py --site "$S" --map "${MAP[$S]}" --bag "${BAG[$S]}" --out "$O/$S.jsonl" | tail -1 | cut -c1-200
  echo "DONE R63FIT $S $(date +%H:%M:%S)"
done
