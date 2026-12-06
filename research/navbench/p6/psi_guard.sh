#!/usr/bin/env bash
# Stage-6 resource guard (provisional, same thresholds as the validated phase-5 guard): stop ONLY the listed user units
# of this research lane when user@1000 memory PSI some avg10 > 40 on two consecutive 5 s reads, or MemAvailable < 4 GiB.
# Never touches other units / processes. Exits when none of the listed units is active.
# Usage: psi_guard.sh LOGFILE UNIT [UNIT...]
LOG=$1; shift
P=/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/memory.pressure
hot=0
while :; do
  act=0; for u in "$@"; do systemctl --user is-active -q "$u" && act=1; done
  [ $act = 0 ] && { echo "$(date +%T) no unit active, exit" >> "$LOG"; exit 0; }
  a=$(awk '/^some/{split($2,x,"=");print x[2]}' $P); m=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
  if awk "BEGIN{exit !($a>40)}" || [ "$m" -lt 4 ]; then hot=$((hot+1)); else hot=0; fi
  if [ $hot -ge 2 ]; then
    echo "$(date +%T) STOP psi_avg10=$a memavail_gib=$m units=$*" >> "$LOG"
    for u in "$@"; do systemctl --user stop "$u"; done; exit 1
  fi
  sleep 5
done
