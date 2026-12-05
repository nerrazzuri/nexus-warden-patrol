#!/usr/bin/env bash
# CI-1 baseline: the same 4 pytest groups as .github/workflows/ci.yml, in this worktree's isolated venv,
# sequential, nice 19. Does not change any test or marker (strict xfail stays).
set -u
# CI runners have no ROS: strip the sourced ROS environment (otherwise ROS's launch_testing pytest plugin
# breaks collection). Note: ffmpeg / mosquitto present on this host may make some tests run that CI skips.
if [ -z "${NAVBENCH_CLEAN:-}" ]; then
  exec env -i NAVBENCH_CLEAN=1 HOME="$HOME" LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin "$0" "$@"
fi
cd "$(dirname "$0")/../.."
. .venv/bin/activate
OUT=runs/navigation-benchmark/ci1-r2
declare -A P=(
  [contract]="packages/contract/tests packages/adapter-sim/tests packages/adapter-d1max/tests packages/localizer/tests"
  [agent]="packages/robot-agent/tests"
  [site]="packages/site-node/tests"
  [core]="tests")
for g in contract agent core site; do
  python research/navbench/ledger.py run --exp CI1-$g --cap B07-B10 --layer CI-1 --out $OUT/$g \
    --notes "CI-1 baseline group $g at research HEAD (=61adc848 + research files only)" -- \
    nice -n 19 python -m pytest -p no:cacheprovider --tb=short -q --durations=15 \
      --junitxml=$OUT/$g/junit.xml ${P[$g]}
done
