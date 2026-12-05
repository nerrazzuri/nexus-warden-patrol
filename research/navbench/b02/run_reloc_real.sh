#!/usr/bin/env bash
# R-RELOC E-B02-RELOC-02: real independent queries (11-05 bags vs. the 11-04 PLAZA2 v2 map), no truth.
# Pinned to 4 cores (KISS-Matcher spawns its own thread pool), nice 15, sequential.
set -u
cd "$(dirname "$0")/../../.."
PY=/media/liang/E/navbench-wt/venv-b01/bin/python
MAP=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2
A=/media/liang/E/archive/D1_Max/field-c40221/bags-1105
for N in avoid-route2-150512 avoid-patrol1-cut-145530-150230 plaza-v4-152945-cut; do
  O=runs/navigation-benchmark/b02-reloc-real/$N
  [ -s $O/summary.json ] && continue
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B02-RELOC-02-$N --cap B02 --layer offline-analysis \
    --out $O --input "{\"map\":\"$MAP\",\"bag\":\"$A/$N\"}" \
    --config "reloc_real.py every 10 s; R02/R03/R05/R05k(kf 5 m, r 25 m)/R06n (no SC); common small_gicp gate; tau sweep 0.6-0.9 (none adopted)" \
    --notes "No truth. Reference = production /tf pose (frame unresolved for this map) + frame-independent LIO pair consistency. SC excluded (licence)." -- \
    env OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 nice -n 15 taskset -c 20-23 $PY research/navbench/b02/reloc_real.py --map $MAP \
      --bag $A/$N/lidar --nav $A/$N/nav --every 10 --out $O
  echo "DONE $N $(date +%T)"
done
