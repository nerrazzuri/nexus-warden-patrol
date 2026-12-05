#!/usr/bin/env bash
# E-B01-SEG-01: ground segmentation / obstacle classification candidates (prod / Patchwork++ / elev proxy).
set -u
cd "$(dirname "$0")/../../.."
PY=/media/liang/E/navbench-wt/venv-b01/bin/python
OUT=runs/navigation-benchmark/b01-seg-v3
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
F1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out/frames.json
A=/media/liang/E/archive/D1_Max/field-c40221/bags-1105
run() {
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B01-SEG-01v3-$1 --cap B01 --layer L1-replay \
    --out $OUT/$1 --input "{\"bag\":\"$2\"}" --config "stride 20, max 150 frames; objects box/low10-25/person/hole at 1/2/3 m x 0/+-15 deg; terrain ramp5/10/15 step10/20 pitch+-4" \
    --notes "Constructed truth by ray-consistent insertion into real front-lidar scans; pwpp = upstream pypatchworkpp 1.4.1; elev = own proxy. Front lidar only." -- \
    env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 nice -n 15 $PY research/navbench/b01/seg_bench.py --bag "$2" --frames "$3" \
      --stride 20 --max-frames 150 --out $OUT/$1/seg.json
}
run AVOIDP1 $A/avoid-patrol1-cut-145530-150230/lidar $F1105
run PEOPLE $A/people-w74-160950/ros $F1105
run NARROW "/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/narrow-1120-175638" $F1120
run AVOIDP1-FHALLIN $A/avoid-patrol1-cut-145530-150230/lidar /home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/indoor-lc/frames.json   # frames sensitivity (PLAZA2 replay defect)
