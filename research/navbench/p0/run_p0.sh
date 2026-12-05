#!/usr/bin/env bash
# E-P0-GLOC driver: for each (NAME MAP BAG): reference (ref_build) -> queries (make_queries) -> methods (run_methods).
# Usage: run_p0.sh LANE CORES   LANE = mall | f1120 | sd | sd02 ; stages skip when their output exists.
set -u
cd "$(dirname "$0")"
H=$PWD
R=/home/liang/Projects/D1_Max/navigation_research
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
OUT=$R/runs/navigation-benchmark/p0
LANE=$1; CORES=$2
MALL3=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3
M1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out
SD03=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
SD02=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261202-1-dn1-dn1-dn1-dn1
A=/media/liang/E/archive/D1_Max/field-c40221/bags-1105
B=/media/liang/New\ Volume/D1_Max-archive/field-c40221/1120/bags
SDBAG=/media/liang/E/navbench-wt/bagviews/nav-20261203-145355   # view: fixed storage_identifier, db3 symlinked (original untouched)
case $LANE in
  mall)  SETS=("ROUTE2|$MALL3|$A/avoid-route2-150512/lidar" "PATROL1|$MALL3|$A/avoid-patrol1-cut-145530-150230/lidar" "PLAZAV4|$MALL3|$A/plaza-v4-152945-cut/lidar") ;;
  f1120) SETS=("PATROL3-1120|$M1120|$B/patrol3-1120-173434" "NARROW-1120|$M1120|$B/narrow-1120-175638") ;;
  sd)    SETS=("SD1203-POC|$SD03|$SDBAG") ;;
  sd02)  SETS=("SD1203-POC-vs1202|$SD02|$SDBAG") ;;
esac
run() {   # EXP OUTDIR CMD...
  local exp=$1 out=$2; shift 2
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp $exp --cap B02 --layer offline-analysis --out $out \
    --input "{\"lane\":\"$LANE\"}" --config "$*" \
    --notes "P0 3D global localisation. Reference = window registration (not independent truth)." -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=4 nice -n 15 taskset -c $CORES "$@"
}
for S in "${SETS[@]}"; do
  IFS='|' read -r NAME MAP BAG <<< "$S"
  REF=$OUT/ref/$NAME; Q=$OUT/q/$NAME; M=$OUT/m/$NAME
  [ -s $REF/summary.json ] || run E-P0-GLOC-REF-$NAME $REF $PY $H/ref_build.py --map "$MAP" --bag "$BAG" --out $REF
  [ -s $REF/summary.json ] || { echo "FAIL ref $NAME"; continue; }
  [ -s $Q/queries.jsonl ] || run E-P0-GLOC-Q-$NAME $Q $PY $H/make_queries.py --map "$MAP" --bag "$BAG" --ref $REF --out $Q
  [ -s $Q/queries.jsonl ] || { echo "FAIL queries $NAME"; continue; }
  [ -s $M/rows_L.jsonl ] || run E-P0-GLOC-M-$NAME $M $PY $H/run_methods.py --map "$MAP" --queries $Q --out $M
  echo "DONE $NAME $(date +%T)"
done
