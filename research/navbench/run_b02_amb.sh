#!/usr/bin/env bash
# E-B02-AMB-01: full runs (repeat x2 at frame 100, plus window at frame 500). Sequential, nice 10, 4 threads.
set -u
cd "$(dirname "$0")/../.."
BAG=/home/liang/nexwar-bags/2026-12-03/slices/b02-151149
MAP=/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1
LID=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/rearcal-dog/lidars.json
for spec in "r1 100" "r2 100" "w500 500"; do
  set -- $spec
  env -u PYTHONPATH OMP_NUM_THREADS=4 research/.venv/bin/python research/navbench/ledger.py run \
    --exp E-B02-AMB-01-$1 --cap B02 --layer offline-analysis --out runs/navigation-benchmark/b02-amb/$1 \
    --input "{\"dataset\":\"12-03 POC slice b02-151149\",\"path\":\"$BAG\",\"hash\":\"NOT_COMPUTED (derived slice of frozen nav-20261203-145355)\"}" \
    --input "{\"map\":\"20261203-1-dn1\",\"path\":\"$MAP\"}" --input "{\"extrinsic\":\"rearcal-dog lidars.json 2026-10-08\",\"path\":\"$LID\"}" \
    --config "frames=30 start=$2 res=0.2 yaw_step=2 topk=12 bands=0.3-0.9,0.9-1.6,1.6-3,3-8 gicp=small_gicp" \
    --notes "No ground truth: discriminability only. Robot static whole slice (mc_odom disp 0)." -- \
    nice -n 10 research/.venv/bin/python research/navbench/b02_ambiguity.py --bag $BAG --map $MAP --lidars $LID \
      --out runs/navigation-benchmark/b02-amb/$1 --start $2 --frames 30 --yaw-step 2 --topk 12
done
