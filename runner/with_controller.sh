#!/usr/bin/env bash
# with_controller.sh - starts the controller, then becomes the model.
#
# record_run.sh runs this INSIDE the model's systemd scope, so the controller
# is in the model's cgroup from its first instruction: whatever it reads in to
# pin is charged to the same cap as the model. (A watcher outside the cgroup
# already cost one invalid result, docs/research-log.md 2026-11-01.) `exec` keeps
# this process's pid for the model, so record_run.sh finds it as before.
#
# usage: with_controller.sh PIDFILE LOGFILE controller-command... -- model-command...
set -euo pipefail

pidfile="$1"
logfile="$2"
shift 2
ctl=()
while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do
  ctl+=("$1")
  shift
done
[ "${1:-}" = "--" ] && shift

# core 14: a physical core neither the model (0,2,..,10) nor the recorder (12) uses
taskset -c 14 "${ctl[@]}" > "$logfile" 2>&1 &
echo "$!" > "$pidfile"
exec "$@"
