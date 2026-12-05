#!/usr/bin/env bash
# Real-time closed-loop lane (user 12-05: run after X2_Movement, low load). Each batch waits at the gate.
cd "$(dirname "$0")/../.."
G=research/navbench/gate.sh
for s in research/navbench/b05/run_ctrl.sh research/navbench/b08/run_cm.sh research/navbench/b01/run_stvl.sh \
         research/navbench/b07/run_rec.sh research/navbench/b05/run_matrix_r2.sh; do
  echo "START $s $(date +%FT%T)"
  $G $s
  echo "END $s exit $? $(date +%FT%T)"
done
