#!/usr/bin/env bash
# run_remaining.sh - everything left for paper 2, unattended, in this order:
#   1. Gemma round 2 (plan_round2.md): GSM8K to 300 questions and all of HumanEval, KH and KHB1   ~9 h
#   2. Qwen3-30B-A3B (plan_qwen3_30b.md), if download_qwen3_30b.sh has fetched it:
#      a function check of the patch on this model, the speed runs, GSM8K accuracy                ~6 h
# Waits for AC power. Resumable: after any stop (power cut, reboot), start it again and finished
# work is skipped. Start it from this folder with:
#
#   systemd-run --user --unit=pw-remaining --working-directory="$PWD" \
#     -p StandardOutput=append:"$PWD/remaining.log" -p StandardError=append:"$PWD/remaining.log" ./run_remaining.sh
#
# Watch:  tail -f remaining.log  (moved to data/remaining.log after the 19 Dec run)        Stop:  systemctl --user stop pw-remaining
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
cd "$here" || exit 1
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"

on_ac() { [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ]; }
say() { echo "== $(date '+%F %T') $*"; }

wait_ac() { on_ac || say "waiting for AC power"; until on_ac; do sleep 60; done; }

retry() { # run a step up to 40 times, waiting for AC power before each try
  local try
  for try in $(seq 40); do
    wait_ac
    "$@" && return 0
    say "step stopped (try $try): $*; again in 120 s"
    sleep 120
  done
  return 1
}

qwen_check() { # does the patch work on qwen3moe? lock, routing hook, hint and bias all report
  local log="$here/data/qwen3_30b/check.log" bin
  bin="$(dirname "$LLAMA_BIN")/llama-completion"
  mkdir -p "$here/data/qwen3_30b"
  [ -f "$here/data/qwen3_30b/check.ok" ] && return 0
  python3 -c "import os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); os.posix_fadvise(fd,0,0,os.POSIX_FADV_DONTNEED)" "$MODEL_qwen3_30b"
  timeout 1200 systemd-run --user --scope --quiet -p MemoryMax=6144M -p MemorySwapMax=0 -- \
    taskset -c 0,2,4,6,8,10 "$bin" -m "$MODEL_qwen3_30b" -no-cnv -n 24 -t 6 -tb 6 -c 1024 --temp 0 --seed 1 --no-repack \
    -p $'<|im_start|>user\nWhat is 17 times 23?<|im_end|>\n<|im_start|>assistant\n' \
    --moe-map "$repo/experiments/page-traces/results/maps/expert_map_qwen3_30b.csv" \
    --pin-list "$repo/controller/pin_list_qwen3_30b_dense.csv" --pin-mib 856 --moe-hint --moe-bias 1 > "$log" 2>&1
  local moe
  moe=$(grep -o 'moe: decode.*' "$log" | tail -1)
  echo "check: $moe"
  grep -q 'pin: locked' "$log" || { say "QWEN CHECK FAILED: nothing locked (see $log)"; return 1; }
  [[ $moe =~ picked\ [1-9] ]] || { say "QWEN CHECK FAILED: the routing hook saw no picks (see $log)"; return 1; }
  [[ $moe =~ changed_by_bias\ [1-9] ]] || { say "QWEN CHECK FAILED: the bias changed nothing (see $log)"; return 1; }
  touch "$here/data/qwen3_30b/check.ok"
  say "Qwen check passed"
}

say "start"
retry ./run_acc.sh round2 || say "Gemma round 2 did not finish"
TASK=gsm8k ./run_acc.sh summary > /dev/null
python3 acc_client.py summary2 > /dev/null 2>&1

if [ -n "${MODEL_qwen3_30b:-}" ] && [ -f "${MODEL_qwen3_30b:-/none}" ]; then
  wait_ac
  if qwen_check; then
    export MOE_MODEL=qwen3_30b
    export ARMS_SPEED="S0 S KH KHB0.5 KHB1 KHB2 KHB4"
    retry ./run_moe.sh speed || say "Qwen speed runs did not finish"
    python3 summarize.py > /dev/null
    retry ./run_acc.sh qwen || say "Qwen accuracy did not finish"
  fi
else
  say "Qwen3-30B not downloaded: skipped (run download_qwen3_30b.sh, then start this script again)"
fi
say "all done"
