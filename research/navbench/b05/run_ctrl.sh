#!/usr/bin/env bash
# E-B05-CTRL-01: local-controller comparison in the navbench Nav2 closed loop (real Nav2 1.1.20 plugins).
# Same scenarios, same production agent/route_check, band policy strict; only the Nav2 params file changes.
# Part A: production guard on (what the system would do). Part B: --no-guard (controller alone; route_check
# and the turn-map check stay). Sequential; ROS domain 87, nice 10.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b05/ctrl01
P=$R/runs/navigation-benchmark/b05/ctrl-params
OVL=/media/liang/E/navbench-wt/overlay-graceful/root/opt/ros/humble
export NAVBENCH_DOMAIN=87
for G in guard noguard; do
  for C in prod mppi rpp dwb shim_rpp graceful; do
    PF=$P/params-$C.yaml; [ "$C" = prod ] && PF=$R/deploy/nav2/params.yaml
    EXTRA=(); [ "$C" = graceful ] && EXTRA+=(--overlay $OVL); [ "$G" = noguard ] && EXTRA+=(--no-guard)
    mkdir -p $OUT/$G/$C
    $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B05-CTRL-01-$G-$C --cap B05 --layer L2-sim \
      --out $OUT/$G/$C --input "{\"params\":\"$PF\"}" \
      --config "navbench nav2 backend, policy strict, n=$N seed 2000, 16 repo + 9 extra scenarios, $G" \
      --notes "Controller under all controller slots (prod = deploy/nav2/params.yaml unchanged). Sim: kinematic body, measured lidar cones; not real braking." -- \
      nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --policy strict -n $N --params $PF "${EXTRA[@]}" \
        --json $OUT/$G/$C/cl.json
    echo "DONE $G $C"
  done
done
