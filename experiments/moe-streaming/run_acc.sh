#!/usr/bin/env bash
# run_acc.sh - GSM8K accuracy of the cache-aware router bonus, Gemma-4-26B-A4B under a 6 GiB limit.
# Plan and predictions: experiments/moe-streaming/plan_accuracy.md (written before these runs).
#
#   ./run_acc.sh plan       print the blocks, run nothing
#   ./run_acc.sh run        run every block (resumable: answered questions are skipped)
#   ./run_acc.sh night      like run, but waits for AC power and resumes after a stop (for overnight)
#   ./run_acc.sh summary    write results/accuracy.md
#   ./run_acc.sh smoke ARM  3 questions on one arm into data/acc_smoke/, for testing
#
# Questions go in blocks of $BLOCK. Every arm answers block 1, then every arm answers block 2, and
# so on, so an early stop leaves all arms with the same questions. Per block and arm: cold start
# (fadvise), one llama-server in a systemd scope with MemoryMax and no swap, the client sends the
# block's questions one at a time, the server is stopped. No sudo needed.
#
# Round 2 (plan_round2.md): TASK=gsm8k|humaneval, START=first question, and arms ending in U (KHU)
# run without the memory limit. ./run_acc.sh round2 runs the whole round 2 chain.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
SERVER="$(dirname "$LLAMA_BIN")/llama-server"
MOE_MODEL="${MOE_MODEL:-gemma4_26b}" # or qwen3_30b (plan_qwen3_30b.md)
case $MOE_MODEL in
  gemma4_26b) MODEL="${MODEL_gemma4_26b:?add MODEL_gemma4_26b to shared/model_paths.env}" PIN_MIB=1802 ;;
  qwen3_30b) MODEL="${MODEL_qwen3_30b:?run download_qwen3_30b.sh first}" PIN_MIB=856 ;;
  *) echo "unknown MOE_MODEL $MOE_MODEL"; exit 1 ;;
esac
export MOE_MODEL
MAP="$repo/experiments/page-traces/results/maps/expert_map_$MOE_MODEL.csv"
PIN="$repo/controller/pin_list_${MOE_MODEL}_dense.csv"
CAP="${CAP:-6144}"
N="${N:-100}" # fixed before the run (plan_accuracy.md): 4 blocks of 25
START="${START:-0}"
TASK="${TASK:-gsm8k}"
accdir() { # must match acc_client.py's OUT
  local base="$here/data"
  [ "$MOE_MODEL" = gemma4_26b ] || base="$here/data/$MOE_MODEL"
  case $TASK in gsm8k) ACCDIR="$base/acc" ;; *) ACCDIR="$base/acc_$TASK" ;; esac
  [ -n "${ACC_OUT:-}" ] && ACCDIR="$ACC_OUT" # a separate folder (plan_remeasure.md)
  mkdir -p "$ACCDIR"
}
accdir
export TASK
BLOCK="${BLOCK:-25}"
ARMS="${ARMS:-KH KHB0.5 KHB1 KHB2 KHB4}"
PORT="${PORT:-8091}"
CPUS="0,2,4,6,8,10"
LOGDIR="$here/data/acc_logs"
[ "$MOE_MODEL" = gemma4_26b ] || LOGDIR="$here/data/$MOE_MODEL/acc_logs"
mkdir -p "$LOGDIR" "$ACCDIR"
export PORT

flags_of() {
  local a=$1 f=" --moe-map $MAP"
  case $a in K*) f+=" --pin-list $PIN --pin-mib $PIN_MIB" ;; esac
  case $a in *H*) f+=" --moe-hint" ;; esac
  case $a in *B*) f+=" --moe-bias ${a##*B}" ;; esac
  echo "$f"
}

die() { echo "STOP: $*" >&2; exit 1; }
on_ac() { [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ]; }

checks() {
  [ "${SMOKE_ON_BATTERY:-0}" = 1 ] || on_ac || die "not on AC power" # SMOKE_ON_BATTERY: smoke tests only
  case "$(uname -r)" in *+pinwheel*) die "custom kernel: boot the normal one" ;; esac
  [ -x "$SERVER" ] || die "no llama-server in $(dirname "$SERVER")"
  "$SERVER" --help 2>&1 | grep -c -- --moe-bias > /dev/null || die "llama-server is built without the MoE patch"
  [ -f "$HOME/.cache/pinwheel-moe-acc/gsm8k/test.jsonl" ] || die "GSM8K test set missing"
  [ "$TASK" != humaneval ] || [ -f "$HOME/.cache/pinwheel-moe-acc/humaneval/HumanEval.jsonl.gz" ] || die "HumanEval missing"
  ! curl -s "http://127.0.0.1:$PORT/health" > /dev/null || die "something already listens on port $PORT"
}

cold() {
  if fuser "$MODEL" > /dev/null 2>&1; then die "another process has the model file open"; fi
  python3 -c "import os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); os.posix_fadvise(fd,0,0,os.POSIX_FADV_DONTNEED)" "$MODEL"
}

UNIT=""
stop_server() {
  [ -n "$UNIT" ] && systemctl --user stop "$UNIT.scope" 2> /dev/null
  UNIT=""
  for _ in $(seq 30); do fuser "$MODEL" > /dev/null 2>&1 || return 0; sleep 1; done
}
trap stop_server EXIT

start_server() { # arm log
  local arm=$1 log=$2
  UNIT="pw-acc-$$-$RANDOM"
  read -r -a f <<< "$(flags_of "$arm")"
  local mem="${CAP}M"
  if [[ $arm == *U ]]; then # no memory limit: only for arms without a bias, whose output does not depend on memory
    [[ $arm == *B* ]] && die "a bias arm cannot run without the memory limit"
    mem=infinity
  fi
  cold
  # --cache-ram 0: the server's prompt cache (8 GiB by default) keeps every finished request's
  # state in anonymous memory. Under the 6 GiB limit it squeezed the page cache and got the server
  # killed (19 Dec, round 2, KHB1 blocks 100 and 125). It does not change any answer.
  systemd-run --user --scope --quiet --unit="$UNIT" -p "MemoryMax=$mem" -p MemorySwapMax=0 -- \
    taskset -c "$CPUS" "$SERVER" -m "$MODEL" --host 127.0.0.1 --port "$PORT" -np 1 -c 2048 -t 6 -tb 6 \
    --no-repack --no-warmup --no-webui --cache-ram 0 "${f[@]}" > "$log" 2>&1 &
  for _ in $(seq 600); do
    curl -s "http://127.0.0.1:$PORT/health" 2> /dev/null | grep -q '"ok"' && return 0
    sleep 1
  done
  stop_server
  tail -20 "$log"
  die "server did not come up ($arm)"
}

blocks() { local s; for ((s = START; s < N; s += BLOCK)); do echo "$s $((s + BLOCK < N ? s + BLOCK : N))"; done; }

answered() { # arm start end -> how many of that range are in the arm's file
  python3 - "$ACCDIR" "$1" "$2" "$3" << 'EOF'
import json, os, sys
d, arm, s, e = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
p = os.path.join(d, f"{arm}.jsonl")
pos = {json.loads(l)["pos"] for l in open(p)} if os.path.exists(p) else set()
print(sum(1 for i in range(s, e) if i in pos))
EOF
}

run_all() {
  checks
  local s e arm log
  while read -r s e; do
    for arm in $ARMS; do
      [ "$(answered "$arm" "$s" "$e")" -ge $((e - s)) ] && continue
      on_ac || die "not on AC power"
      log="$LOGDIR/$(date +%Y%m%d_%H%M%S)_${TASK}_${arm}_q${s}-${e}.log"
      echo "== $(date '+%F %T') $TASK $arm questions $s to $((e - 1))"
      start_server "$arm" "$log"
      python3 "$here/acc_client.py" ask "$arm" "$s" "$e" || { stop_server; die "client failed ($arm $s-$e)"; }
      stop_server
    done
  done < <(blocks)
  [ "$TASK" = gsm8k ] && [ "$START" = 0 ] && [ -z "${ACC_OUT:-}" ] && [ "$MOE_MODEL" = gemma4_26b ] && python3 "$here/acc_client.py" summary > /dev/null
  echo "== $(date '+%F %T') all blocks done ($TASK, arms $ARMS, questions $START to $((N - 1)))"
}

case "${1:-}" in
  plan) blocks | while read -r s e; do for a in $ARMS; do echo "$a q$s-$((e - 1)) flags:$(flags_of "$a")"; done; done ;;
  run) run_all ;;
  night)
    for attempt in $(seq 40); do
      until on_ac; do sleep 60; done
      echo "== $(date '+%F %T') on AC power, starting (attempt $attempt)"
      ( run_all ) && exit 0
      echo "== $(date '+%F %T') stopped, waiting 120 s"
      sleep 120
    done ;;
  summary) python3 "$here/acc_client.py" summary ;;
  qwen) # plan_qwen3_30b.md accuracy part: identity check, then GSM8K 0 to 199, KH(U) and KHB1
    [ "$MOE_MODEL" = qwen3_30b ] || die "run as MOE_MODEL=qwen3_30b ./run_acc.sh qwen"
    step() { ( TASK=$1 ARMS=$2 START=$3 N=$4 && export TASK && accdir && run_all ) || exit 1; }
    step gsm8k "KH" 0 25
    step gsm8k "KHU" 0 25
    if python3 "$here/acc_client.py" identity; then KHARM=KHU; else
      echo "== identity check FAILED: KH runs with the memory limit from here on"; KHARM=KH; fi
    step gsm8k "$KHARM KHB1" 0 200
    python3 "$here/acc_client.py" summary2 > /dev/null
    echo "== $(date '+%F %T') qwen accuracy done" ;;
  round2night) # round2, waiting for AC power and resuming after a stop
    for attempt in $(seq 40); do
      until on_ac; do sleep 60; done
      echo "== $(date '+%F %T') on AC power, round 2 (attempt $attempt)"
      "$0" round2 && exit 0
      echo "== $(date '+%F %T') stopped, waiting 120 s"
      sleep 120
    done ;;
  round2) # plan_round2.md, in this order; resumable
    step() { ( TASK=$1 ARMS=$2 START=$3 N=$4 && export TASK && accdir && run_all ) || exit 1; }
    on_ac || die "not on AC power"
    step gsm8k KHU 0 25                     # identity check against the capped KH answers
    if python3 "$here/acc_client.py" identity; then KHARM=KHU; else
      echo "== identity check FAILED: KH runs with the memory limit from here on (plan_round2.md)"; KHARM=KH; fi
    step gsm8k "$KHARM KHB1" 100 300        # GSM8K questions 100 to 299
    step humaneval "KH" 0 25                # speed baseline with the limit, and a second identity check
    step humaneval "$KHARM KHB1" 0 164      # all of HumanEval
    python3 "$here/acc_client.py" summary2 > /dev/null
    TASK=humaneval python3 "$here/acc_client.py" identity
    echo "== $(date '+%F %T') round 2 done" ;;
  smoke)
    checks
    arm=${2:-KH}
    start_server "$arm" "$LOGDIR/smoke_${arm}.log"
    ( cd "$here" && mkdir -p data/acc_smoke && python3 - "$arm" << 'EOF'
import sys, importlib.util, os
spec = importlib.util.spec_from_file_location("c", "acc_client.py"); c = importlib.util.module_from_spec(spec); spec.loader.exec_module(c)
c.OUT = os.path.join(os.getcwd(), "data", "acc_smoke")
c.ask(sys.argv[1], 0, 3)
EOF
    )
    stop_server ;;
  *) sed -n '2,15p' "$0"; exit 2 ;;
esac
