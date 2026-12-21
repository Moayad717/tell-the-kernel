#!/usr/bin/env bash
# session_custom_kernel.sh - everything that needs the +pinwheel kernel, in one command.
# Run it once, on the custom kernel, on AC power, with the browser and VS Code closed:
#
#   ./runner/session_custom_kernel.sh
#
# Order: load the module, the safe module tests, the cold security redo (40 runs),
# the neighbour test (18 runs), reps 4 and 5 of the arms (22 runs), unload.
# It stops at the first problem and says STOP. Every stage skips runs already done, so
# after a stop, fix the cause and run it again. Progress is also written to
# experiments/hardware-evaluation/data/.session_last.log
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
exec > >(tee -a experiments/hardware-evaluation/data/.session_last.log) 2>&1
sudo -v
# keep the sudo timestamp alive for the whole session (about 2 hours)
(while true; do sudo -n true 2> /dev/null || exit; sleep 60; done) &
keep=$!
trap 'kill $keep 2> /dev/null || true' EXIT
echo "=== session start $(date -Is), kernel $(uname -r)"
./runner/sweep_olmoe_arms.sh setup
./runner/sweep_olmoe_arms.sh tests
./runner/sweep_security_neighbour.sh sweep security
./runner/sweep_security_neighbour.sh sweep neighbour
REPS=5 ./runner/sweep_olmoe_arms.sh sweep
./runner/sweep_olmoe_arms.sh finish
echo "=== session done $(date -Is). Now: sudo reboot (it returns to the normal kernel)"
