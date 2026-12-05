#!/usr/bin/env bash
# Wait until the machine is quiet enough, then run the command. Research only.
# Gate: 1-min load < GATE_LOAD (default 24 on 28 cores) AND MemAvailable >= GATE_MEM_GB (default 10).
# Checked every 60 s; each wait is logged to stderr with load and memory.
GATE_LOAD=${GATE_LOAD:-24}
GATE_MEM_GB=${GATE_MEM_GB:-10}
while :; do
  l=$(cut -d' ' -f1 /proc/loadavg)
  m=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)
  if awk -v l="$l" -v g="$GATE_LOAD" 'BEGIN{exit !(l<g)}' && [ "$m" -ge "$GATE_MEM_GB" ]; then break; fi
  echo "$(date +%FT%T) gate wait: load1=$l memAvailGB=$m ($*)" >&2
  sleep 60
done
echo "$(date +%FT%T) gate open: load1=$l memAvailGB=$m -> $*" >&2
exec "$@"
