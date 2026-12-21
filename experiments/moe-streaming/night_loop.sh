#!/usr/bin/env bash
# night_loop.sh - keep ./run_moe.sh all going unattended: wait for AC power (and for no other heavy
# job, such as an image download, to be running), run, and if it stopped because power was lost,
# wait and resume. run_moe.sh skips finished runs, so resuming is safe. Stops when everything is done.
#   nohup setsid ./night_loop.sh >> night.log 2>&1 < /dev/null &
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$here" || exit 1
ac() { cat /sys/class/power_supply/A*/online 2> /dev/null | head -1; }
busy() { pgrep -a -x curl | grep -q raspios; } # a real curl process only, not a shell whose text mentions it
for attempt in $(seq 1 30); do
  until [ "$(ac)" = 1 ] && ! busy; do sleep 60; done
  echo "== $(date '+%F %H:%M:%S') on AC power, starting (attempt $attempt)"
  sleep 120 # let the CPU frequency settle after the charger comes back
  [ "$(ac)" = 1 ] || continue
  ./run_moe.sh all && { echo "== $(date '+%F %H:%M:%S') all done"; exit 0; }
  echo "== $(date '+%F %H:%M:%S') stopped, waiting for AC power to resume"
  sleep 60
done
