#!/usr/bin/env bash
# Offline lane: SF4 final full regression (commit 766aa190), then the rest of the extrinsic sweep.
cd "$(dirname "$0")/../.."
G="env GATE_LOAD=100000 research/navbench/gate.sh"   # offline: results do not depend on load; gate on memory only
R=$PWD/runs/navigation-benchmark/sf4fix-r3
W=/media/liang/E/navbench-wt/sf4fix
mkdir -p $R
echo "SF4 HEAD $(git -C $W rev-parse --short HEAD) status: $(git -C $W status --short | grep -vc '^?? research')" > $R/HEAD.txt
for P in robot-agent contract core site-node; do
  D=packages/$P/tests; [ "$P" = core ] && D=tests
  rm -rf /dev/shm/sf4b/r3-$P
  ( cd $W && env GATE_LOAD=100000 $OLDPWD/research/navbench/gate.sh env -u PYTHONPATH -u AMENT_PREFIX_PATH nice -n 15 .venv/bin/python -m pytest $D -q -p no:cacheprovider \
      --basetemp=/dev/shm/sf4b/r3-$P --junitxml=$R/$P-junit.xml ) > $R/$P.log 2>&1
  echo "$P exit $? $(tail -1 $R/$P.log)"
done
echo "START ext $(date +%FT%T)"
$G research/navbench/b01/run_ext.sh > runs/navigation-benchmark/b01-ext.log 2>&1
echo "END ext exit $? $(date +%FT%T)"
