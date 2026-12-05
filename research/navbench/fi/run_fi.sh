#!/usr/bin/env bash
# R-B09 E-B09-FI-02: closed-loop fault injection (L2 sim, prod Nav2 params, legacy band = field default), one fault per
# run at goal + 4 s, scenarios open_straight / c1_box / person_cross (fault x hazard combinations), n=3 seeds.
# Dual faults (two at once) NOT implemented. Stall model = agent nav.step skipped; asyncio background tasks still run.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD; D=$R/runs/navigation-benchmark/b09-fi/fi02; mkdir -p $D
export NAVBENCH_DOMAIN=${NAVBENCH_DOMAIN:-98}
for F in nav2kill_ctl@4 nav2kill_all@4 stall:0.5@4 stall:2@4 stall:5@4 crash@4; do
  N=$(echo $F | tr ':@' '__')
  [ -s $D/$N.json ] && { echo "skip $N"; continue; }
  research/.venv/bin/python research/navbench/ledger.py run --exp E-B09-FI-02-$N --cap B09 --layer L2-sim --out $D/$N \
    --config "run_cl_fi.py --policy legacy -n 3 --only open_straight,c1_box,person_cross --fault $F; prod Nav2 params" \
    --notes "Research fault injection in the closed-loop sim. Safe stop and task recovery reported separately. Not a robot test." -- \
    nice -n 5 python3 research/navbench/b05/run_cl_fi.py --policy legacy -n 3 --only open_straight,c1_box,person_cross \
      --fault $F --json $D/$N.json
  echo "DONE $N $(date +%T)"
done
