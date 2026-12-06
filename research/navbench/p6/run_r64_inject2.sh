#!/usr/bin/env bash
# R64 step 3b (prereg addendum D; copy of run_r64_inject.sh with output inject-T<T>): in-memory fault injection on C-G1 (and C-F1), fixed SHA unchanged.
# Usage: NAVBENCH_DOMAIN=NN run_r64_inject.sh CORES SCENARIO SEED T ARMS(CG1,CF1) KINDS(ack_session,...)
set -u
R=/home/liang/Projects/D1_Max/navigation_research
WT=/media/liang/E/navbench-wt; RES=$WT/r64-res; W=$WT/r64-c; PY=$R/.venv/bin/python
SC=$R/runs/navigation-benchmark/p6/r64/r64_scenarios.json
OUT=$R/runs/navigation-benchmark/p6/r64/inject-T$4
: "${NAVBENCH_DOMAIN:?}"; export NAVBENCH_DOMAIN
IFS=, read -ra ARMS <<< "$5"; IFS=, read -ra KINDS <<< "$6"
for K in "${KINDS[@]}"; do for V in "${ARMS[@]}"; do
  D=$OUT/$V/$K-$2-s$3; [ -s "$D/cl.json" ] && continue; mkdir -p "$D"
  U=front; [ $V = CG1 ] && U=guard
  ENVS=(NEXWAR_D62_OPTION2=1 NEXWAR_D62_UNKNOWN=$U NEXWAR_D62_LOG=$D/exec.jsonl NAVBENCH_RESEARCH=$RES R64_INJECT=$K R64_INJECT_T=$4 R64_INJECT_LOG=$D/inject.jsonl)
  echo "{\"arm\":\"$V\",\"src\":\"$W\",\"head\":\"$(git -C $W rev-parse HEAD)\",\"dirty\":$(git -C $W status --porcelain | wc -l),\"res_head\":\"$(git -C $RES rev-parse HEAD)\",\"inject\":\"$K\",\"T\":$4}" > "$D/provenance.json"
  GATE_LOAD=12 $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run \
    --exp "E-P6-R64-INJ-$V-$K-$2-s$3" --cap B08 --layer L2-sim --out "$D" \
    --input "{\"arm\":\"$V\",\"inject\":\"$K\",\"T\":$4,\"scenario\":\"$2\",\"seed\":$3}" \
    --config "r64_inject.py -> d62_bench_run.py --src $W --policy legacy --metrics --pace 1.0 -n 1 --seed $3 --only $2 ${ENVS[*]}" \
    --notes "stage 6 R64 step 3 injection; prereg addendum C; research in-memory only; isolated sim" -- \
    env "${ENVS[@]}" taskset -c "$1" nice -n 10 $PY $R/research/navbench/p6/r64_inject.py --src $W --params $W/deploy/nav2/params.yaml \
    --policy legacy --metrics --pace 1.0 -n 1 --seed $3 --extra $SC --only $2 --json "$D/cl.json" | tail -1 | cut -c1-120
  echo "DONE $V $K $(date +%T)"
done; done
