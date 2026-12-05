#!/usr/bin/env bash
# E-B01-EXT-01: extrinsic sensitivity of per-frame perception (user 12-05 review §5). Same bag, same frames, same
# objects and placements; only the mount the methods see is perturbed (paired against perturb 0). Reference mount =
# PLAZA2 frames.json (a reference, not truth). Ranges are the user's test ranges, NOT calibration acceptance criteria.
# Offline single-thread replay, sequential, nice 19. prod + elev proxy only (Patchwork++ deferred in round 1).
set -u
cd "$(dirname "$0")/../../.."
PY=/media/liang/E/navbench-wt/venv-b01/bin/python
OUT=runs/navigation-benchmark/b01-ext
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
BAG=/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-patrol1-cut-145530-150230/lidar
run() {  # name roll,pitch,yaw,dx,dy,dz
  [ -s $OUT/$1/seg.json ] && { echo "skip $1 (done)"; return; }
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B01-EXT-01-$1 --cap B01 --layer L1-replay \
    --out $OUT/$1 --input "{\"bag\":\"$BAG\",\"frames\":\"$F1105\"}" --config "perturb $2 (deg,deg,deg,m,m,m); stride 20, max 150; methods prod,elev" \
    --notes "Extrinsic sensitivity, paired vs perturb 0. Constructed truth (ray-consistent insertion with the reference mount)." -- \
    env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 nice -n 19 $PY research/navbench/b01/seg_bench.py --bag "$BAG" --frames "$F1105" \
      --stride 20 --max-frames 150 --methods prod,elev --perturb="$2" --out $OUT/$1/seg.json
}
run base 0,0,0,0,0,0
for a in 0.25 0.5 1 2; do
  for s in "" -; do
    run roll$s$a $s$a,0,0,0,0,0
    run pitch$s$a 0,$s$a,0,0,0,0
    run yaw$s$a 0,0,$s$a,0,0,0
  done
done
for d in 0.01 0.02 0.05; do
  for s in "" -; do
    run dz$s$d 0,0,0,0,0,$s$d
    run dx$s$d 0,0,0,$s$d,0,0
    run dy$s$d 0,0,0,0,$s$d,0
  done
done
