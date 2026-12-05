#!/usr/bin/env bash
# E-P0-GLOC T0 lane: production Super-LIO relocation chain per query (t0_chain.py), sites in order, each when its
# queries exist (waits for them). Sequential: Super-LIO must run at 1x without CPU starvation.
# Usage: run_t0.sh CORES SITE[,SITE...]
set -u
cd "$(dirname "$0")"
H=$PWD
R=/home/liang/Projects/D1_Max/navigation_research
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
OUT=$R/runs/navigation-benchmark/p0
CORES=$1; SITES=$2   # SITE may end in -static (stationary query set, same map and bag)
MALL3=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
M1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out
SD03=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
SD02=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261202-1-dn1-dn1-dn1-dn1
A=/media/liang/E/archive/D1_Max/field-c40221/bags-1105
B="/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags"
SDBAG=/media/liang/E/nexwar-bags-2026-12-03/nav-20261203-145355     # bag_slice reads the original db3 read-only
declare -A MAP=([ROUTE2]=$MALL3 [PATROL1]=$MALL3 [PLAZAV4]=$MALL3 [PATROL3-1120]=$M1120 [NARROW-1120]=$M1120
                [SD1203-POC]=$SD03 [SD1203-POC-vs1202]=$SD02 [PLAZAV4-plaza2]=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2)
declare -A BAG=([ROUTE2]=$A/avoid-route2-150512/lidar [PATROL1]=$A/avoid-patrol1-cut-145530-150230/lidar
                [PLAZAV4]=$A/plaza-v4-152945-cut/lidar [PATROL3-1120]="$B/patrol3-1120-173434"
                [NARROW-1120]="$B/narrow-1120-175638" [SD1203-POC]=$SDBAG [SD1203-POC-vs1202]=$SDBAG [PLAZAV4-plaza2]=$A/plaza-v4-152945-cut/lidar)
set +u; source /opt/ros/humble/setup.bash; set -u
export ROS_DOMAIN_ID=${T0_DOMAIN:-85} RMW_IMPLEMENTATION=rmw_fastrtps_cpp
for S in ${SITES//,/ }; do
  B0=${S%-static}; B0=${B0%-amb}
  until [ -s $OUT/q/$S/queries.jsonl ] || [ -e $OUT/q/$S/FAILED ]; do sleep 60; done
  [ -s $OUT/q/$S/queries.jsonl ] || { echo "skip $S (no queries)"; continue; }
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-P0-GLOC-T0-$S --cap B02 \
    --layer offline-replay --out $OUT/t0/${S}${T0_TAG:-} --input "{\"site\":\"$S\"}" --config "modes ${T0_MODES:-auto,prior3} ref0=${T0_REF0:-2}" \
    --notes "Production Super-LIO relocation_node (f89f48d) + MapFit + 2D check per query; reference not independent truth." -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=4 nice -n 10 taskset -c $CORES \
    $PY $H/t0_chain.py --map "${MAP[$B0]}" --bag "${BAG[$B0]}" --ref $OUT/ref/$B0 --queries $OUT/q/$S --out $OUT/t0/${S}${T0_TAG:-} --ref0 ${T0_REF0:-2} --modes ${T0_MODES:-auto,prior3}
  echo "DONE T0 $S $(date +%T)"
done
