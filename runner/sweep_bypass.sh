#!/usr/bin/env bash
# sweep_bypass.sh - what a bypass system gives up. Plan: experiments/bypass-comparison/plan.md
#
# Normal kernel, AC power, nothing else running. No module, no recorder. sudo is used only to
# drop the page cache before each run.
#
#   ./runner/sweep_bypass.sh plan            what would run
#   ./runner/sweep_bypass.sh sweep           all three experiments (42 runs). Safe to run again: skips done runs
#   ./runner/sweep_bypass.sh sweep e1        only one of e1 e2 e3
#   MODEL=tinyllama NO_DROP=1 ./runner/sweep_bypass.sh sweep   a quick dry run, results tagged dev
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
MODEL="${MODEL:-olmoe}"
REPS="${REPS:-3}"
E1_TOKENS="${E1_TOKENS:-150}"
NO_DROP="${NO_DROP:-0}"
TAG=official
[ "$MODEL" != olmoe ] || [ "$NO_DROP" = 1 ] && TAG=dev
out_root="$repo/experiments/bypass-comparison/data/bypass"
csv="$repo/experiments/bypass-comparison/results/bypass_runs.csv"
done_file="$out_root/done_${MODEL}_${TAG}.txt"
mv_var="MODEL_$MODEL"
model_path="${!mv_var}"
size_mib=$(($(stat -c %s "$model_path") / 1048576))
START_MIB=$((size_mib * 125 / 100))
SHRINK_MIB=$((size_mib * 312 / 1000))
PAIR_MIB=$((size_mib * 150 / 100))
SHRINK_AFTER_BYTES="${SHRINK_AFTER_BYTES:-300}" # bytes of generated text on stdout, about 50 tokens
PROMPT="Write a detailed history of the printing press and its effects on European society."
LLAMA="$LLAMA_BIN"
PLIST="$repo/controller/pin_list_${MODEL}_heldout242.csv"
[ -f "$PLIST" ] || PLIST="$repo/controller/pin_list_${MODEL}_K.csv"
PIN_MIB=$((size_mib * 6 / 100))

die() { echo "STOP: $*" >&2; exit 1; }

arm_flags() { # arm -> llama flags
  case $1 in
    S) echo "" ;;
    P) echo "--pin-list $PLIST --pin-mib $PIN_MIB" ;;
    B) echo "--load-mode dio" ;;
  esac
}

drop() { [ "$NO_DROP" = 1 ] || sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'; }

cg_of() { systemctl --user show -p ControlGroup --value "$1.scope" 2> /dev/null; }

# start one model inside a scope, its pid in START_PID (not echoed: a subshell could not wait for it). args: unit cap_mib cores threads tokens arm outdir name
start_model() {
  local unit=$1 cap=$2 cores=$3 thr=$4 ntok=$5 arm=$6 dir=$7 name=$8
  # shellcheck disable=SC2046
  systemd-run --user --scope --quiet --unit="$unit" -p "MemoryMax=${cap}M" -p MemorySwapMax=0 -- \
    stdbuf -oL taskset -c "$cores" "$LLAMA" -m "$model_path" -p "$PROMPT" -n "$ntok" --ignore-eos -no-cnv \
    -t "$thr" -tb "$thr" -c 1024 --temp 0 --seed 1 --no-repack $(arm_flags "$arm") \
    > "$dir/$name.out" 2> "$dir/$name.err" &
  START_PID=$!
}

tokps() { grep -E "common_perf_print: +eval time" "$1" | sed -n 's/.*( *[0-9.]* ms per token, *\([0-9.]*\) tokens per second).*/\1/p' | tail -1 || true; }

# poll the cgroup of a unit until it is gone, keeping the last memory.events and memory.peak
poll_cgroup() { # unit dir
  local cg=""
  for _ in $(seq 1 50); do cg="$(cg_of "$1")"; [ -n "$cg" ] && break; sleep 0.1; done
  [ -n "$cg" ] || return 0
  while [ -d "/sys/fs/cgroup$cg" ]; do
    cp "/sys/fs/cgroup$cg/memory.events" "$2/memory.events" 2> /dev/null || true
    cp "/sys/fs/cgroup$cg/memory.peak" "$2/memory.peak" 2> /dev/null || true
    sleep 0.3
  done
}

# OOM kills of a unit: the journal says so ("Failed with result 'oom-kill'"). The cgroup is gone the
# moment the model dies, so memory.events (polled) can miss it. systemd-run also reports exit 0
# for a task killed by a signal, so "did it finish" is judged from llama.cpp's own closing report.
oom_of() { # dir unit
  local n; n="$(journalctl --user --since "-30 min" --no-pager 2> /dev/null | grep -c "$2.scope: Failed with result 'oom-kill'" || true)"
  [ "${n:-0}" -gt 0 ] && { echo "$n"; return; }
  sed -n 's/^oom_kill //p' "$1/memory.events" 2> /dev/null | tail -1
}
finished() { grep -q "common_perf_print: *total time" "$1"; }
state() { if finished "$1"; then echo done; else echo "killed($2)"; fi; }
peak_of() { local p; p="$(cat "$1/memory.peak" 2> /dev/null || echo 0)"; echo $((p / 1048576)); }

row() { # exp arm cond rep exit wall tokps oom peak extra
  mkdir -p "$(dirname "$csv")"
  [ -f "$csv" ] || echo "tag,model,exp,arm,cond,rep,exit,wall_s,tok_per_s,oom_kill,peak_mib,extra" > "$csv"
  echo "$TAG,$MODEL,$1,$2,$3,$4,$5,$6,$7,${8:-0},${9:-0},${10:-}" >> "$csv"
  printf '  %-3s %-2s %-8s rep %s exit=%-4s wall=%ss tok/s=%-6s oom=%s peak=%s MiB %s\n' "$1" "$2" "$3" "$4" "$5" "$6" "$7" "${8:-0}" "${9:-0}" "${10:-}"
}

now() { date +%s.%N; }

run_e1() { # arm cond rep   cond = shrink | control
  local arm=$1 cond=$2 rep=$3 dir unit pid t0 t1 ex shrink_s="" extra=""
  dir="$out_root/e1_${MODEL}_${arm}_${cond}_r${rep}_$TAG"; rm -rf "$dir"; mkdir -p "$dir"
  unit="pwbypass-$$-e1-$(date +%s)"
  drop
  t0=$(now)
  start_model "$unit" "$START_MIB" 0,2,4,6,8,10 6 "$E1_TOKENS" "$arm" "$dir" model; pid=$START_PID
  poll_cgroup "$unit" "$dir" &
  local poller=$!
  if [ "$cond" = shrink ]; then
    # wait until the model has written enough text, or has died
    while kill -0 "$pid" 2> /dev/null && [ "$(stat -c %s "$dir/model.out" 2> /dev/null || echo 0)" -lt "$SHRINK_AFTER_BYTES" ]; do sleep 0.2; done
    if kill -0 "$pid" 2> /dev/null; then
      local c0 c1; c0=$(now)
      # written directly (systemd's own write can be cut short and then nothing is reclaimed or killed
      # until the model next allocates, which a model with all its memory already allocated never does)
      local cgp; cgp="/sys/fs/cgroup$(cg_of "$unit")"
      if timeout 120 bash -c 'echo "$0" > "$1/memory.max"' "${SHRINK_MIB}M" "$cgp" 2> "$dir/shrink.err"; then
        c1=$(now); shrink_s=$(printf '%.1f' "$(echo "$c1 - $c0" | bc -l)"); extra="shrink_took_${shrink_s}s"
      else extra="shrink_call_failed"; fi
    else extra="died_before_shrink"; fi
  fi
  ex=0; wait "$pid" || ex=$?
  t1=$(now); wait "$poller" 2> /dev/null || true
  row e1 "$arm" "$cond" "$rep" "$(state "$dir/model.err" "$ex")" "$(printf '%.1f' "$(echo "$t1 - $t0" | bc -l)")" "$(tokps "$dir/model.err")" "$(oom_of "$dir" "$unit")" "$(peak_of "$dir")" "$extra"
  echo "$arm $cond $rep" >> "$done_file.e1"
}

run_e2() { # arm rep
  local arm=$1 rep=$2 dir unit t0 t1 ex1=0 ex2=0 p1 p2
  dir="$out_root/e2_${MODEL}_${arm}_r${rep}_$TAG"; rm -rf "$dir"; mkdir -p "$dir"
  unit="pwbypass-$$-e2-$(date +%s)"
  drop
  t0=$(now)
  # one scope holds both processes
  # shellcheck disable=SC2046
  systemd-run --user --scope --quiet --unit="$unit" -p "MemoryMax=${PAIR_MIB}M" -p MemorySwapMax=0 -- bash -c '
    for k in a b; do
      if [ $k = a ]; then cores=0,2,4; else cores=6,8,10; fi
      taskset -c $cores "$0" -m "$1" -p "$2" -n 60 --ignore-eos -no-cnv -t 3 -tb 3 -c 1024 --temp 0 --seed 1 --no-repack $3 > "$4/$k.out" 2> "$4/$k.err" &
      echo $! > "$4/$k.pid"
    done
    ec=0; for p in $(cat "$4/a.pid" "$4/b.pid"); do wait $p || echo "exit $p $?" >> "$4/exits.txt"; done' \
    "$LLAMA" "$model_path" "$PROMPT" "$(arm_flags "$arm")" "$dir" &
  local top=$!
  poll_cgroup "$unit" "$dir" &
  local poller=$!
  wait "$top" || true
  t1=$(now); wait "$poller" 2> /dev/null || true
  p1="$(tokps "$dir/a.err")"; p2="$(tokps "$dir/b.err")"
  ex1=done; ex2=done
  finished "$dir/a.err" || ex1=killed; finished "$dir/b.err" || ex2=killed
  row e2 "$arm" pair "$rep" "a_$ex1/b_$ex2" "$(printf '%.1f' "$(echo "$t1 - $t0" | bc -l)")" "${p1:-NA}/${p2:-NA}" "$(oom_of "$dir" "$unit")" "$(peak_of "$dir")"
  echo "$arm pair $rep" >> "$done_file.e2"
}

run_e3_pair() { # arm rep : cold then warm
  local arm=$1 rep=$2 dir unit pid t0 t1 cond ex
  for cond in cold warm; do
    dir="$out_root/e3_${MODEL}_${arm}_${cond}_r${rep}_$TAG"; rm -rf "$dir"; mkdir -p "$dir"
    unit="pwbypass-$$-e3$cond-$(date +%s)"
    [ "$cond" = cold ] && drop
    t0=$(now)
    start_model "$unit" "$PAIR_MIB" 0,2,4,6,8,10 6 1 "$arm" "$dir" model; pid=$START_PID
    poll_cgroup "$unit" "$dir" &
    local poller=$!
    ex=0; wait "$pid" || ex=$?
    t1=$(now); wait "$poller" 2> /dev/null || true
    row e3 "$arm" "$cond" "$rep" "$(state "$dir/model.err" "$ex")" "$(printf '%.2f' "$(echo "$t1 - $t0" | bc -l)")" NA "$(oom_of "$dir" "$unit")" "$(peak_of "$dir")"
  done
  echo "$arm restart $rep" >> "$done_file.e3"
}

done_has() { grep -qx "$2" "$done_file.$1" 2> /dev/null; }

plan() {
  echo "model $MODEL, file $size_mib MiB: e1 start cap $START_MIB, shrink to $SHRINK_MIB; e2 pair cap $PAIR_MIB; e3 cap $PAIR_MIB; lock $PIN_MIB MiB from $(basename "$PLIST")"
  echo "e1: $((REPS * 6)) runs (S P B x shrink control), e2: $((REPS * 2)) runs (S B), e3: $((REPS * 6)) runs (S P B x cold warm)"
}

case "${1:-}" in
  plan) plan ;;
  sweep)
    which="${2:-all}"
    case "$(uname -r)" in *+pinwheel*) die "this is the custom kernel, run on the normal one" ;; esac
    [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "not on AC power"
    command -v bc > /dev/null || die "bc is needed"
    [ -f "$PLIST" ] || die "no pin list $PLIST"
    [ "$NO_DROP" = 1 ] || sudo -v
    mkdir -p "$out_root"
    exec 9> /tmp/pinwheel-sweep.lock
    flock -n 9 || die "another sweep is running"
    plan
    for rep in $(seq 1 "$REPS"); do
      if [ "$which" = all ] || [ "$which" = e1 ]; then
        for arm in ${ARMS:-S P B}; do for cond in ${CONDS:-shrink control}; do
          done_has e1 "$arm $cond $rep" || run_e1 "$arm" "$cond" "$rep"
        done; done
      fi
      if [ "$which" = all ] || [ "$which" = e2 ]; then
        for arm in S B; do done_has e2 "$arm pair $rep" || run_e2 "$arm" "$rep"; done
      fi
      if [ "$which" = all ] || [ "$which" = e3 ]; then
        for arm in ${ARMS:-S P B}; do done_has e3 "$arm restart $rep" || run_e3_pair "$arm" "$rep"; done
      fi
    done
    echo "sweep finished. Rows in $csv"
    ;;
  *) sed -n '2,11p' "$0"; exit 2 ;;
esac
