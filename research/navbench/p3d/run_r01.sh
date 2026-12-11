#!/usr/bin/env bash
# 3D-R01-1: run the frozen U3 on the fixed sample, one unit at a time, each in its own bounded scope (prereg §1).
# Usage: run_r01.sh FIXTURE OUT_ROOT CORES [UNIT ...]   (no UNIT = all units in FIXTURE/q)
set -u
FX=$1; OUT=$2; CORES=$3; shift 3
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
H=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
UNITS=("$@"); [ ${#UNITS[@]} -eq 0 ] && UNITS=($(ls "$FX/q"))
guard() {   # stop condition: MemAvailable < 4 GiB or PSI full avg10 > 40
  local av ps; av=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
  ps=$(awk '/^full/{split($2,a,"=");print int(a[2])}' /proc/pressure/memory)
  echo "$(date +%T) avail_gib=$av psi_full_avg10=$ps swap_used_kib=$(awk '/SwapTotal/{t=$2}/SwapFree/{f=$2}END{print t-f}' /proc/meminfo)" >> "$OUT/resources.log"
  [ "$av" -ge 4 ] && [ "$ps" -le 40 ]
}
for U in "${UNITS[@]}"; do
  M=${U##*__on__}
  guard || { sleep 10; guard || { echo "STOP guard before $U" | tee -a "$OUT/resources.log"; exit 3; }; }
  [ -s "$OUT/$U/u3.jsonl" ] && { echo "skip $U"; continue; }
  /usr/bin/time -v -o "$OUT/$U.time-v.txt" timeout 1800 systemd-run --user --scope --quiet -p MemoryMax=3G -p MemorySwapMax=0 \
    env OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=2 nice -n 15 taskset -c "$CORES" \
    "$PY" -B "$H/u3_ref.py" --map "$FX/maps/$M" --queries "$FX/q/$U" --out "$OUT/$U"
  echo "$U rc=$? $(date +%T)" | tee -a "$OUT/units.log"
done
guard; true
