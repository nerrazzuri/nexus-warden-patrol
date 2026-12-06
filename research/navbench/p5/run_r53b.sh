#!/usr/bin/env bash
# R53 lane (b: scope-cut variant, job = SITE:MODES[:QS]; QS = comma query ids): U3 / production auto / operator prior -> production Super-LIO relocation chain (r53_chain.py), stationary
# sets, 1120 MCAP first. Sequential (Super-LIO 1x must not starve). Usage: run_r53.sh CORES SITE:MODES[;SITE:MODES..]
set -u
R=/home/liang/Projects/D1_Max/navigation_research
H=$R/research/navbench/p5
P0=$R/runs/navigation-benchmark/p0
OUT=$R/runs/navigation-benchmark/p5/r53
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
MALL3=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
M1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out
SD03=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
PL=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2
A=/media/liang/E/archive/D1_Max/field-c40221/bags-1105
B="/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags"
SDBAG=/media/liang/E/navbench-wt/bagviews/nav-20261203-145355  # view: metadata storage_identifier fixed (raw has ""), db3 symlinked read-only
declare -A MAP=([ROUTE2]=$MALL3 [PATROL1]=$MALL3 [PATROL3-1120]=$M1120 [NARROW-1120]=$M1120 [SD1203-POC]=$SD03 [PLAZAV4-plaza2]=$PL)
declare -A BAG=([ROUTE2]=$A/avoid-route2-150512/lidar [PATROL1]=$A/avoid-patrol1-cut-145530-150230/lidar
                [PATROL3-1120]="$B/patrol3-1120-173434" [NARROW-1120]="$B/narrow-1120-175638" [SD1203-POC]=$SDBAG
                [PLAZAV4-plaza2]=$A/plaza-v4-152945-cut/lidar)
set +u; source /opt/ros/humble/setup.bash; set -u
export ROS_DOMAIN_ID=${R53_DOMAIN:-86} RMW_IMPLEMENTATION=rmw_fastrtps_cpp
IFS=';' read -ra JOBS <<< "$2"
for J in "${JOBS[@]}"; do
  IFS=':' read -r S MODES QS <<< "$J"; B0=${S%-static}; QS=${QS:-}
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-P5-R53-CHAIN-$S --cap B02 --layer offline-replay \
    --out $OUT/$S --input "{\"site\":\"$S\",\"modes\":\"$MODES\",\"qs\":\"$QS\"}" --config "r53_chain.py, Super-LIO f89f48d 1x, prod wall P_FR, mcap slicer verified" \
    --notes "R53: U3 seed -> production relocation_node + MapFit + 2D check; reference not independent truth" -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=4 nice -n 10 taskset -c "$1" $PY $H/r53_chain.py --map "${MAP[$B0]}" --bag "${BAG[$B0]}" \
    --ref $P0/ref/$B0 --queries $P0/q/$S --rows $P0/m/$S/rows_L.jsonl --out $OUT/$S --modes $MODES ${QS:+--qs $QS} | tail -1 | cut -c1-200
  echo "DONE R53 $S $(date +%T)"
done
