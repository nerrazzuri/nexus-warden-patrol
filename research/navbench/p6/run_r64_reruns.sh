#!/usr/bin/env bash
# After the R64 lanes: summary per step, then each INVALID run re-run once with the same seed into <step>-rerun/.
set -u
R=/home/liang/Projects/D1_Max/navigation_research; P=$R/research/navbench/p6; PY=$R/research/.venv/bin/python
for st in smoke key; do $PY $P/r64_summary.py $st --out $R/runs/navigation-benchmark/p6/r64/summary_$st.json > /dev/null; done
$PY $P/r64_rerun_list.py smoke key | while read st arm sc seed; do
  echo "rerun $st $arm $sc $seed"
  R64_ARMS=$arm $P/run_r64_rerun.sh 16-27 $st-rerun $seed 1 $sc < /dev/null
done
echo "reruns end $(date +%T)"
