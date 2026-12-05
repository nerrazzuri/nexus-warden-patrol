#!/usr/bin/env bash
# E-B06-ELEV-01: upstream elevation_mapping_cupy (GPU) vs production per-frame classification. Sequential, nice 10.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
PY=/media/liang/E/navbench-wt/venv-b06/bin/python
LIB=/media/liang/E/navbench-wt/venv-b06/lib/python3.10/site-packages/nvidia
export LD_LIBRARY_PATH=$LIB/cuda_nvrtc/lib:$LIB/cuda_runtime/lib:$LIB/cublas/lib:$LIB/curand/lib:$LIB/cusparse/lib:$LIB/cusolver/lib:$LIB/cufft/lib:$LIB/nvjitlink/lib
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
F1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out/frames.json
run() {  # name bag frames
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B06-ELEV-01-$1 --cap B06 --layer L1-replay \
    --out $R/runs/navigation-benchmark/b06-elev/$1 --input "{\"bag\":\"$2\",\"frames\":\"$3\"}" \
    --config "upstream elevation_mapping_cupy 20a8a26b core_param + weights.dat, map_length 10; objects every 6 m on path; eval every 2nd scan while moving" \
    --notes "Live LIO poses (robot-side, not the desktop replay). Constructed objects (ray-consistent insertion). Production = per-frame classify_full; its ObstacleView memory not modelled. GPU RTX 4060; Orin not measured." -- \
    env OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 nice -n 10 $PY $R/research/navbench/b06/elev_bench.py --bag "$2" --frames $3 \
      --out $R/runs/navigation-benchmark/b06-elev/$1/elev.json
}
run PATROL3 "/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/patrol3-1120-173434" $F1120
run ROUTE2 /media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512/lidar $F1105
