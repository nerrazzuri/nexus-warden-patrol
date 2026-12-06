#!/usr/bin/env bash
# R64 INVALID same-seed re-run (prereg addendum B validity rule; copy of run_r64.sh, arms from R64_ARMS): selected arms interleaved per scenario, paced 1.0.
# Usage: NAVBENCH_DOMAIN=NN run_r64.sh CORES STEP SEED N SC1,SC2,..   (output runs/.../p6/r64/<STEP>/<arm>/<scenario>-s<SEED>/)
set -u
R=/home/liang/Projects/D1_Max/navigation_research
WT=/media/liang/E/navbench-wt
RES=$WT/r64-res                                   # frozen research harness @c834d7f7
PY=$R/.venv/bin/python
SC=$R/runs/navigation-benchmark/p6/r64/r64_scenarios.json   # frozen copy, sha256 aef1fa0d
OUT=$R/runs/navigation-benchmark/p6/r64/$2
: "${NAVBENCH_DOMAIN:?set NAVBENCH_DOMAIN}"; export NAVBENCH_DOMAIN
COMMON="--policy legacy --metrics --pace 1.0 -n $4 --seed $3 --extra $SC"
ARMS="${R64_ARMS:?set R64_ARMS}"
IFS=, read -ra SCS <<< "$5"
for S in "${SCS[@]}"; do
  for V in $ARMS; do
    D=$OUT/$V/$S-s$3
    [ -s "$D/cl.json" ] && { echo "skip $V $S"; continue; }
    mkdir -p "$D"
    while pgrep -f "[m]j_eval.py" >/dev/null; do echo "$(date +%T) X2 mj_eval running, wait" >&2; sleep 60; done
    case $V in
      A)  W=$WT/sf10a;  ENVS=();  CMD=($PY $RES/research/navbench/p5/r55_run.py) ;;
      B)  W=$WT/sf10b;  ENVS=();  CMD=($PY $RES/research/navbench/p5/r55_run.py) ;;
      B1) W=$WT/r64-b1; ENVS=();  CMD=($PY $RES/research/navbench/p5/r55_run.py) ;;
      CF1) W=$WT/r64-c; ENVS=(NEXWAR_D62_OPTION2=1 NEXWAR_D62_UNKNOWN=front NEXWAR_D62_LOG=$D/exec.jsonl NAVBENCH_RESEARCH=$RES)
           CMD=($PY $W/tools/d62_bench_run.py) ;;
      CG1) W=$WT/r64-c; ENVS=(NEXWAR_D62_OPTION2=1 NEXWAR_D62_UNKNOWN=guard NEXWAR_D62_LOG=$D/exec.jsonl NAVBENCH_RESEARCH=$RES)
           CMD=($PY $W/tools/d62_bench_run.py) ;;
    esac
    HEADSHA=$(git -C $W rev-parse HEAD); DIRTY=$(git -C $W status --porcelain | wc -l)
    echo "{\"arm\":\"$V\",\"src\":\"$W\",\"head\":\"$HEADSHA\",\"dirty\":$DIRTY,\"res_head\":\"$(git -C $RES rev-parse HEAD)\",\"env\":\"${ENVS[*]}\"}" > "$D/provenance.json"
    GATE_LOAD=12 $R/research/navbench/gate.sh $R/research/.venv/bin/python $R/research/navbench/ledger.py run \
      --exp "E-P6-R64-$2-$V-$S-s$3" --cap B04 --layer L2-sim --out "$D" \
      --input "{\"arm\":\"$V\",\"scenario\":\"$S\",\"seed\":$3,\"n\":$4,\"pace\":1.0,\"src_head\":\"$HEADSHA\"}" \
      --config "${CMD[*]##*/} --src $W --params $W/deploy/nav2/params.yaml $COMMON --only $S ${ENVS[*]} domain $NAVBENCH_DOMAIN" \
      --notes "stage 6 R64 (D61/D62 handoff); prereg p6-prereg.md addendum B; sim kinematic body; loc session simulated for C" -- \
      env "${ENVS[@]}" taskset -c "$1" nice -n 10 "${CMD[@]}" --src $W --params $W/deploy/nav2/params.yaml $COMMON --only $S \
      --json "$D/cl.json" | tail -1 | cut -c1-120
    echo "DONE $V $S s$3 $(date +%T)"
  done
done
