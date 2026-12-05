#!/usr/bin/env bash
# R-METRIC-01 (stage 4): the E-B05-CTRL-01 closed loop again, same 24 scenarios / seeds 2000.. / sim, with the per-tick
# recorder + independent geometric judge on (run_cl.py --metrics; research/navbench/b05/metrics.py, observe only).
# Variants: guard/{prod (= deploy/nav2/params.yaml, MPPI->RPP fallback; research provisional baseline), mppi, rpp, dwb,
# planned (own planned navigation, no Nav2)} and noguard/prod (controller's own commands; isolated sim only).
# Parallel-safe: skips a variant whose cl.json exists or that another lane started. Needs NAVBENCH_DOMAIN; ORDER=fwd|rev.
set -u
cd "$(dirname "$0")/../../.."
R=$PWD
N=${N:-3}
OUT=$R/runs/navigation-benchmark/b05/metric01
P=$R/runs/navigation-benchmark/b05/ctrl-params
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
LIST=(guard/prod guard/mppi guard/rpp guard/dwb noguard/prod guard/planned)
[ "${ORDER:-fwd}" = rev ] && { R2=(); for ((i=${#LIST[@]}-1; i>=0; i--)); do R2+=("${LIST[$i]}"); done; LIST=("${R2[@]}"); }
for GC in "${LIST[@]}"; do
  G=${GC%/*}; C=${GC#*/}; D=$OUT/$G/$C
  [ -s $D/cl.json ] && { echo "skip $GC (done)"; continue; }
  { [ -e $D/RUNNING ] || [ -e $D/stdout.txt ]; } && { echo "skip $GC (started elsewhere)"; continue; }
  mkdir -p $D; echo $$ > $D/RUNNING
  PF=$P/params-$C.yaml; [ "$C" = prod ] || [ "$C" = planned ] && PF=$R/deploy/nav2/params.yaml
  EXTRA=(); [ "$G" = noguard ] && EXTRA+=(--no-guard); [ "$C" = planned ] && EXTRA+=(--backend planned)
  $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run --exp R-METRIC-01-$G-$C --cap B05 --layer L2-sim \
    --out $D --input "{\"params\":\"$PF\"}" \
    --config "navbench closed loop + metrics.py judge, policy strict, n=$N seed 2000, 24 scenarios, $G, domain $NAVBENCH_DOMAIN" \
    --notes "Per-tick raw/sent/executed + truth judge (physical body, H=0.35+|v|/1.5). Sim: kinematic body; not real braking." -- \
    nice -n 10 $R/.venv/bin/python $R/research/navbench/b05/run_cl.py --policy strict -n $N --params $PF --metrics "${EXTRA[@]}" \
      --json $D/cl.json
  rm -f $D/RUNNING
  echo "DONE $GC $(date +%T)"
done
