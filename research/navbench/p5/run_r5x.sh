#!/usr/bin/env bash
# R55 / R56 closed-loop lane (pre-registered: docs/research/navigation-benchmark/work/p5-r55-r56-prereg.md).
# Usage: NAVBENCH_DOMAIN=NN run_r5x.sh VARIANT[,VARIANT..]
# Variants: r55_A r55_B r55_BFP | r56_base_legacy r56_dev_sf9 r56_base_strict | r56x_<same> (extra seeds 2003.., 4 scenarios)
set -u
R=/home/liang/Projects/D1_Max/navigation_research
WT=/media/liang/E/navbench-wt
OUT=$R/runs/navigation-benchmark/p5
SC_SF=$R/research/navbench/b08/scenarios_sf.json
SF17=sfb_FO_S1.5,sfb_LA_S1.5,sfb_FO_S2.5,sfb_LA_S2.5,sfb_FO_S3.5,sfb_LA_S3.5,sfb_FO_S8,sfb_LA_S8,sfb_RO_S2.5,sfb_PASS_S2.5,sfb_RO_S8,sfb_PASS_S8,sfd_oncoming,sfd_oncoming_y,sfd_cross,sfd_cross_y,sfd_cross_fast
SFX=sfb_LA_S1.5,sfd_oncoming,sfd_cross,sfd_cross_fast
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
declare -A A=(
  [r55_A]="--src $WT/sf10a --policy legacy -n 3 --seed 2000 --params $WT/sf10a/deploy/nav2/params.yaml"
  [r55_B]="--src $WT/sf10b --policy legacy -n 3 --seed 2000 --params $WT/sf10b/deploy/nav2/params.yaml"
  [r55_BFP]="--src $WT/sf10b --policy legacy -n 3 --seed 2000 --params $WT/sf10b/deploy/nav2/params.yaml --set nexwar_agent.bridges.nav2_nav:PATH_CONTROLLER='FollowPath'"
  [r56_base_legacy]="--src $WT/sf9dev-base --policy legacy -n 3 --seed 2000 --extra $SC_SF --only $SF17 --movers2"
  [r56_dev_sf9]="--src $WT/sf9dev --policy legacy -n 3 --seed 2000 --extra $SC_SF --only $SF17 --movers2"
  [r56_base_strict]="--src $WT/sf9dev-base --policy strict -n 3 --seed 2000 --extra $SC_SF --only $SF17 --movers2"
  [r56x_base_legacy]="--src $WT/sf9dev-base --policy legacy -n 3 --seed 2003 --extra $SC_SF --only $SFX --movers2"
  [r56x_dev_sf9]="--src $WT/sf9dev --policy legacy -n 3 --seed 2003 --extra $SC_SF --only $SFX --movers2"
  [r56x_base_strict]="--src $WT/sf9dev-base --policy strict -n 3 --seed 2003 --extra $SC_SF --only $SFX --movers2")
IFS=, read -ra LIST <<< "$1"
for V in "${LIST[@]}"; do
  D=$OUT/${V%%_*}/${V#*_}
  [ -s "$D/cl.json" ] && { echo "skip $V"; continue; }
  mkdir -p "$D"
  # do not start while X2 training runs or the box is loaded (prereg); gate.sh re-checks every 60 s
  while pgrep -f "mj_eval.py" >/dev/null; do echo "$(date +%T) X2 mj_eval running, wait" >&2; sleep 60; done
  GATE_LOAD=12 $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp "E-P5-$V" --cap B08 \
    --layer L2-sim --out "$D" --input "{\"variant\":\"$V\"}" --config "r55_run.py (observe-only goal log) + run_cl_dev --metrics ${A[$V]} domain $NAVBENCH_DOMAIN" \
    --notes "phase 5 ${V%%_*}; prereg p5-r55-r56-prereg.md; sim kinematic body, scripted people; not real braking" -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/p5/r55_run.py ${A[$V]} --metrics --json "$D/cl.json"
  echo "DONE $V $(date +%T)"
done
