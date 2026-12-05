#!/usr/bin/env bash
# R-ELEV / E-B06-ELEV-02 (round 2): world-fixed objects, causal paired maps, E01/E02/E04/E05, state accounting,
# pose-drift injection. Sequential, nice 10, GPU (desktop RTX 4060; Orin not measured).
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
PY=/media/liang/E/navbench-wt/venv-b06/bin/python
LIB=/media/liang/E/navbench-wt/venv-b06/lib/python3.10/site-packages/nvidia
export LD_LIBRARY_PATH=$LIB/cuda_nvrtc/lib:$LIB/cuda_runtime/lib:$LIB/cublas/lib:$LIB/curand/lib:$LIB/cusparse/lib:$LIB/cusolver/lib:$LIB/cufft/lib:$LIB/nvjitlink/lib
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
F1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out/frames.json
P3="/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/patrol3-1120-173434"
R2=/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512/lidar
run() {  # name bag frames extra-args...
  local N=$1 B=$2 F=$3; shift 3
  [ -s $R/runs/navigation-benchmark/b06-elev2/$N/elev.json ] && { echo "skip $N"; return; }
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B06-ELEV-02-$N --cap B06 --layer L1-replay \
    --out $R/runs/navigation-benchmark/b06-elev2/$N --input "{\"bag\":\"$B\",\"frames\":\"$F\"}" \
    --config "elev_bench2: upstream elevation_mapping_cupy 20a8a26b core_param + weights.dat, map_length 10; world-fixed objects every 6 m; eval every 2nd scan while moving; $*" \
    --notes "Live LIO poses. Constructed objects (ray-consistent, object frame). prod_view = production ObstacleView (legacy band, latency_s 0). GPU RTX 4060; Orin not measured." -- \
    env OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 nice -n 10 $PY $R/research/navbench/b06/elev_bench2.py --bag "$B" --frames $F \
      --out $R/runs/navigation-benchmark/b06-elev2/$N/elev.json "$@"
  echo "DONE $N $(date +%T)"
}
run ROUTE2 "$R2" $F1105 --review 40
run PATROL3 "$P3" $F1120 --review 40
run ROUTE2-yaw1 "$R2" $F1105 --yaw-drift-deg-per-10m 1.0
run ROUTE2-yaw3 "$R2" $F1105 --yaw-drift-deg-per-10m 3.0
run ROUTE2-xy2 "$R2" $F1105 --xy-drift-pct 2.0
