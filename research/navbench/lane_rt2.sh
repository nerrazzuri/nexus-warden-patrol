#!/usr/bin/env bash
# Second real-time lane (X2_Movement moved off this box, user 12-05): CM, STVL, recovery, band matrix in parallel
# with lane_rt.sh's controller batch (different ROS domains). Scripts skip variants done/running elsewhere.
cd "$(dirname "$0")/../.."
G=research/navbench/gate.sh
for s in research/navbench/b08/run_cm.sh research/navbench/b01/run_stvl.sh research/navbench/b07/run_rec.sh \
         research/navbench/b05/run_matrix_r2.sh; do
  echo "START $s $(date +%FT%T)"
  $G $s
  echo "END $s exit $? $(date +%FT%T)"
done
