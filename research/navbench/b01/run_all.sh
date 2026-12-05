#!/usr/bin/env bash
# E-B01-BAND-01 full runs (sequential, nice 19, single process, single BLAS thread). Research only.
set -u
cd "$(dirname "$0")/../../.."
PY="env -u PYTHONPATH research/.venv/bin/python"
OUT=runs/navigation-benchmark/b01-band
LID=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/rearcal-dog/lidars.json
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
F1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out/frames.json
B_P1=/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-patrol1-cut-145530-150230
B_R2=/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512
B_NA="/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/narrow-1120-175638"

run() {  # name dataset_id lidar_bag nav_bag(or -) frames frames_note
  local name=$1 ds=$2 lb=$3 nb=$4 fr=$5 frn=$6
  local navarg=()
  [ "$nb" != "-" ] && navarg=(--nav-bag "$nb")
  echo "=== $name $(date +%T) load $(cut -d' ' -f1-3 /proc/loadavg)"
  $PY research/navbench/ledger.py run --exp "E-B01-BAND-01-$name" --cap B01 --layer L1-replay \
    --out "$OUT/$name/log" \
    --input "{\"dataset\":\"$ds\",\"bag\":\"$lb\",\"nav_bag\":\"$nb\"}" \
    --input "{\"frames\":\"$frn\",\"path\":\"$fr\"}" \
    --input "{\"lidars\":\"rearcal-dog 2026-10-08 calibrated\",\"path\":\"$LID\"}" \
    --config "full bag; tick=0.1s eval_every=1 rear=calibrated policies=legacy,strict,sealed probes=F06,F10,TL05,TR05,R02" \
    --notes "receive-clock sync; production code unmodified; no ground truth" -- \
    nice -n 19 env -u PYTHONPATH OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 research/.venv/bin/python -u \
      research/navbench/b01/band_replay.py --lidar-bag "$lb" "${navarg[@]}" --frames "$fr" --lidars "$LID" \
      --out "$OUT/$name"
  $PY research/navbench/b01/sanity.py "$OUT/$name" > /dev/null
}

run AVOIDP1 C40221-1105-AVOIDP1 "$B_P1/lidar" "$B_P1/nav" "$F1105" "MAP-PLAZA-V2 stand-in (11-05 map not local)"
run NARROW C40221-1120-NARROW "$B_NA" - "$F1120" "MAP-1120-2"
run AVOIDR2 C40221-1105-AVOIDR2 "$B_R2/lidar" "$B_R2/nav" "$F1105" "MAP-PLAZA-V2 stand-in (11-05 map not local)"
echo "=== all done $(date +%T)"
