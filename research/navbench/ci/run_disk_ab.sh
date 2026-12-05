#!/usr/bin/env bash
# CI site-failure A/B: same 94 failed test IDs, same root-fs basetemp, only the disk sampler differs
# (research plugin patches shutil.disk_usage to used=0.50 vs 0.95). Mirrors run_ci1.sh's env -i.
set -u
if [ -z "${NAVBENCH_CLEAN:-}" ]; then
  exec env -i NAVBENCH_CLEAN=1 HOME="$HOME" LANG=C.UTF-8 PATH=/usr/local/bin:/usr/bin:/bin "$0" "$@"
fi
cd "$(dirname "$0")/../../.."
. .venv/bin/activate
OUT=runs/navigation-benchmark/ci1-diskab
BT=/tmp/claude-1000/s/465347536984/navbench-diskab
IDS=$(cat runs/navigation-benchmark/ci1-r2/site-failed-ids.txt)
for U in 0.50 0.95; do
  rm -rf "$BT"
  NAVBENCH_FAKE_DISK_USED=$U PYTHONPATH=research/navbench/ci python research/navbench/ledger.py run \
    --exp CI1-site-diskab-$U --cap B10 --layer CI-1 --out $OUT/used-$U \
    --notes "94 CI1-site failed IDs re-run; shutil.disk_usage patched to used=$U by research plugin (not in repo); basetemp on root fs" -- \
    nice -n 19 python -m pytest -p no:cacheprovider -p fake_disk_plugin --basetemp="$BT" --tb=line -q \
      --junitxml=$OUT/used-$U/junit.xml $IDS
done
rm -rf "$BT"
