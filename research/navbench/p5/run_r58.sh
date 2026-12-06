#!/usr/bin/env bash
# R58: ramps (5/10/15 deg, ending in a drop) and 45-deg-walled pits on top of E-B06-ELEV-02 (r58_elev_hf.py).
set -u
R=/home/liang/Projects/D1_Max/navigation_research
PY=/media/liang/E/navbench-wt/venv-b06/bin/python
LIB=/media/liang/E/navbench-wt/venv-b06/lib/python3.10/site-packages/nvidia
export LD_LIBRARY_PATH=$LIB/cuda_nvrtc/lib:$LIB/cuda_runtime/lib:$LIB/cublas/lib:$LIB/curand/lib:$LIB/cusparse/lib:$LIB/cusolver/lib:$LIB/cufft/lib:$LIB/nvjitlink/lib
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
F1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out/frames.json
P3="/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/patrol3-1120-173434"
R2=/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512/lidar
run() {
  local N=$1 B=$2 F=$3; shift 3
  local O=$R/runs/navigation-benchmark/p5/r58/$N
  [ -s $O/elev.json ] && { echo "skip $N"; return; }
  $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-P5-R58-HF-$N --cap B06 --layer L1-replay \
    --out $O --input "{\"bag\":\"$B\"}" --config "r58_elev_hf (elev_bench2 unchanged; ramps 5/10/15 + drop, 45-deg pits, anchors low10/curb12/hole_d50_w30); $*" \
    --notes "Constructed height-field objects, ray-marched. No D1 Max capability profile: ramp detections not judged. GPU RTX 4060." -- \
    env OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 nice -n 10 taskset -c 24-27 $PY $R/research/navbench/p5/r58_elev_hf.py --bag "$B" --frames $F --out $O/elev.json "$@"
  echo "DONE R58 $N $(date +%T)"
}
run ROUTE2 "$R2" $F1105
run PATROL3 "$P3" $F1120
