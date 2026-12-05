#!/usr/bin/env bash
# E-B02-LIO-01 batch 2: KISS-ICP and FAST-LIO (production extrinsic) on two more field bags, sequential.
set -u
cd "$(dirname "$0")/../../../.."
R=$PWD; L=$R/research/navbench/b02/lio; OUT=$R/runs/navigation-benchmark/b02-lio
ev() { env -u PYTHONPATH bash -c "set +u; source /opt/ros/humble/setup.bash; python3 $L/eval_traj.py --cand $1 --bag '$2' --out $3" > /dev/null 2>&1; }
while read -r NAME BAG; do
  O=$OUT/kissicp-$NAME; mkdir -p $O
  [ -s $O/eval.json ] || { $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B02-LIO-01-kissicp-$NAME --cap B02 --layer L1-replay --out $O --input "{\"bag\":\"$BAG\"}" --config "kiss-icp 1.3.0, defaults + min_range 0.5, 2 threads" --notes "Lidar only. Consistency vs on-robot Super-LIO only." -- env OMP_NUM_THREADS=2 nice -n 10 /media/liang/E/navbench-wt/venv-b01/bin/python $L/run_kissicp.py --bag "$BAG" --out $O/traj.csv; ev $O/traj.csv "$BAG" $O/eval.json; }
  O=$OUT/fastlio-ext-$NAME; mkdir -p $O
  [ -s $O/eval.json ] || { $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B02-LIO-01-fastlio-ext-$NAME --cap B02 --layer L1-replay --out $O --input "{\"bag\":\"$BAG\"}" --config "FAST_LIO ROS2 cc3c9e8, fastlio_rslidar96_ext.yaml, rate 0.5, SHM DDS" --notes "Front lidar + built-in IMU, production extrinsic (read-only copy). Consistency vs on-robot Super-LIO only." -- $L/run_fastlio.sh $O/run "$BAG" 0.5 0 0 fastlio_rslidar96_ext.yaml; ev $O/run/traj.csv "$BAG" $O/eval.json; }
  echo "DONE $NAME $(date +%T)"
done <<LIST
NARROW1120 /media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/narrow-1120-175638
PLAZAV4 /media/liang/E/archive/D1_Max/field-c40221/bags-1105/plaza-v4-152945-cut/lidar
LIST
