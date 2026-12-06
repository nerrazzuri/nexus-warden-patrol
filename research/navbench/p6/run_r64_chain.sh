#!/usr/bin/env bash
# R64 order after the smoke lane (prereg addenda B/C): step 3 injection, then step 2 key scenarios seeds 2001, 2002.
set -u
P=/home/liang/Projects/D1_Max/navigation_research/research/navbench/p6
SC8=roadnet_L,d61_roadnet_bypass,d61_roadnet_closed,deep_box,long_route_90s,road_closure_alt,narrow_backout,u_trap
while systemctl --user is-active -q r64; do sleep 30; done
echo "chain start $(date +%T)"
$P/run_r64_inject.sh 16-27 long_route_90s 2000 8 CG1,CF1 ack_session,ack_map,ack_epoch,ack_drop,no_verifier
$P/run_r64.sh 16-27 key 2001 1 $SC8
$P/run_r64.sh 16-27 key 2002 1 $SC8
echo "chain end $(date +%T)"
