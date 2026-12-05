#!/usr/bin/env bash
# E-B05-CTRL-01-planned: Nexus Warden's own planned navigation (navbench backend "planned", no Nav2), production
# guard, band strict, same 25 scenarios / seeds as E-B05-CTRL-01. Listed SEPARATELY from Nav2 MPPI->RPP (user 12-05).
# The planned backend steps on the simulated clock (no wall-clock waits), so system load slows it but does not
# change its results; Nav2 runs wait on the wall clock and must be run at low load. nice 19.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b05/ctrl01/guard/planned
mkdir -p $OUT
$R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp E-B05-CTRL-01-guard-planned --cap B05 --layer L2-sim \
  --out $OUT --config "navbench planned backend, policy strict, n=$N seed 2000, 16 repo + 9 extra scenarios, guard" \
  --notes "Nexus Warden planned navigation (no Nav2). Sim: kinematic body, measured lidar cones; not real braking." -- \
  nice -n 19 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --backend planned --policy strict -n $N --json $OUT/cl.json
