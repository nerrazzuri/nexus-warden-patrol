#!/usr/bin/env bash
# R-B03 E-B03-OBS-01: observability per ODD on the three E-B02-LIO bags (candidates = existing LIO replays).
set -u
cd "$(dirname "$0")/../../.."
L=runs/navigation-benchmark/b02-lio
F1105=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2/frames.json
F1120=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1120/mapkf/out/frames.json
run() {  # NAME ODD BAG FRAMES
  local C=()
  for k in fastlio-ext kissicp liosam-rz90; do
    [ -s $L/$k-$1/eval.json ] || continue           # only finished replays (a running one is still writing traj.csv)
    f=$(ls $L/$k-$1/run/traj.csv $L/$k-$1/traj.csv 2>/dev/null | head -1); [ -n "$f" ] && C+=(--cand ${k//-/_}=$f)
  done
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B03-OBS-01-$1 --cap B03 --layer offline-analysis \
    --out runs/navigation-benchmark/b03-obs/$1 --input "{\"bag\":\"$3\"}" --config "observability.py every 0.5 s, ODD $2, ${C[*]}" \
    --notes "No truth; disagreement vs on-robot Super-LIO. First step of R-B03 (detectability), not adaptive-vs-fixed evidence." -- \
    nice -n 15 research/.venv/bin/python research/navbench/b03/observability.py --bag "$3" --frames $4 --odd $2 "${C[@]}" \
      --out runs/navigation-benchmark/b03-obs/$1
}
run ROUTE2 plaza-obstacles /media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512/lidar $F1105
run PLAZAV4 plaza-open /media/liang/E/archive/D1_Max/field-c40221/bags-1105/plaza-v4-152945-cut/lidar $F1105
run NARROW1120 narrow-passage "/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/narrow-1120-175638" $F1120
