#!/usr/bin/env bash
# E-B01-EXT-01 noise-floor control: perturb 0, methods refit the ground with RANSAC seed i+K (scene/truth fit
# unchanged). Measures how much the per-frame RANSAC sampling alone moves the metrics, so extrinsic effects in
# run_ext.sh can be read against it. Same bag, frames and settings as run_ext.sh. Sequential, nice 19.
set -u
cd "$(dirname "$0")/../../.."
PY=/media/liang/E/navbench-wt/venv-b01/bin/python
OUT=runs/navigation-benchmark/b01-ext
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
BAG=/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-patrol1-cut-145530-150230/lidar
for k in 1 2 3 4 5; do
  n=seed$k
  [ -s $OUT/$n/seg.json ] && { echo "skip $n (done)"; continue; }
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B01-EXT-01-$n --cap B01 --layer L1-replay \
    --out $OUT/$n --input "{\"bag\":\"$BAG\",\"frames\":\"$F1105\"}" --config "perturb 0; RANSAC seed offset $k; stride 20, max 150; methods prod,elev" \
    --notes "Noise-floor control for the extrinsic sweep (same frames/objects; only the methods' ground-fit seed changes)." -- \
    env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 nice -n 19 $PY research/navbench/b01/seg_bench.py --bag "$BAG" --frames "$F1105" \
      --stride 20 --max-frames 150 --methods prod,elev --perturb 0,0,0,0,0,0 --seed-offset $k --out $OUT/$n/seg.json
done
