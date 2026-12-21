#!/usr/bin/env bash
# sweep_lock_fraction.sh - how much to lock, and other prompts. Plan: experiments/hardware-evaluation/plans/lock-fraction-and-prompts.md
#
# Normal kernel, AC power, nothing else running. No module. sudo is used by record_run.sh.
#
#   ./runner/sweep_lock_fraction.sh plan          what would run
#   ./runner/sweep_lock_fraction.sh sweep         all 66 runs (about 70 minutes). Safe to run again: skips done runs
#   ./runner/sweep_lock_fraction.sh sweep a       only the lock-fraction part (30 runs)
#   ./runner/sweep_lock_fraction.sh sweep b       only the prompt part (36 runs)
#   ./runner/sweep_lock_fraction.sh plan c        part c (plan: experiments/hardware-evaluation/plans/prompts-more-models.md):
#   ./runner/sweep_lock_fraction.sh sweep c       the four prompts on the four other models that have the cliff,
#                                                 stock and K at 75%, 3 reps, about 3 hours. Own done file.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
data="${ROBUST_DATA:-$repo/experiments/hardware-evaluation/data}"
done_file="$data/sweep_lock_fraction_done.txt"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"

PART_C=0
[ "${2:-}" = c ] && PART_C=1
if [ "$PART_C" = 1 ]; then
  MODELS="${MODELS:-qwen3_1_7b qwen35_4b qwen3 qwen35_9b}"
  done_file="$data/sweep_prompts_done.txt"
else
  MODELS="${MODELS:-tinyllama qwen3_4b}"
fi
REPS="${REPS:-3}"
FRACS="${FRACS:-25 50 75 85}"
declare -A TOKENS=([tinyllama]=120 [qwen3_4b]=60 [qwen3_1_7b]=120 [qwen35_4b]=60 [qwen3]=40 [qwen35_9b]=40) # as sweep_models.sh
declare -A PROMPT_OF=(
  [q1]="Explain how a hash table works and give a small example in Python."
  [q2]="What were the main causes of the French Revolution? Answer in a few paragraphs."
  [q3]="Write a short story about a lighthouse keeper who finds a message in a bottle.")

die() { echo "STOP: $*" >&2; exit 1; }
file_of() { local v="MODEL_$1"; echo "${!v}"; }
size_mib() { echo $(($(stat -c %s "$(file_of "$1")") / 1048576)); }
cap_of() { echo $(($(size_mib "$1") * 70 / 100)); }
list_of() { echo "$repo/controller/pin_list_$1_K.csv"; }

# one run. args: model arm(S|K) frac prompt_id soft(0|1) ; sets last_out and last_status
one() {
  local m=$1 arm=$2 frac=$3 pid=$4 soft=$5 out card locked want rc=0
  local -a vars=(MODEL="$m" EXPERIMENT=hardware-evaluation CAP_MIB="$(cap_of "$m")" N_TOKENS="${TOKENS[$m]}" TAG=official PROMPT_ID="$pid")
  [ "$pid" = p00 ] || vars+=(PROMPT_TEXT="${PROMPT_OF[$pid]}")
  want=$(($(cap_of "$m") * frac / 100))
  if [ "$arm" = K ]; then vars+=(PIN_LIST="$(list_of "$m")" PIN_MIB="$want" PIN_TAG="K$frac"); fi
  env "${vars[@]}" "${RECORD_RUN:-$repo/runner/record_run.sh}" > "$data/.sweep_lock_fraction_last.log" 2>&1 || rc=$?
  out="$(sed -n 's/^done: //p' "$data/.sweep_lock_fraction_last.log" | tail -1)"
  last_out=$out; last_status=ok
  if [ "$rc" != 0 ] || [ -z "$out" ] || [ ! -f "$out/run_card.txt" ]; then
    if [ "$soft" = 1 ]; then last_status=failed; echo "  $m K$frac FAILED (record_run exit $rc), recorded, going on"; return 0; fi
    tail -n 20 "$data/.sweep_lock_fraction_last.log" >&2; die "record_run.sh failed for $m $arm $frac $pid"
  fi
  card="$out/run_card.txt"
  field() { sed -n "s/^$1: //p" "$card" | tail -1; }
  if [ "$(field exit_code)" != 0 ] || [ "$(field tok_per_s)" = NA ]; then
    if [ "$soft" = 1 ]; then last_status=failed; echo "  $m K$frac FAILED (exit $(field exit_code)), recorded, going on"; return 0; fi
    die "model exit code $(field exit_code) or no speed, see $out/output.txt"
  fi
  [ "$(field model_file_cached_before_mib)" != NA ] && [ "$(field model_file_cached_before_mib)" -le 64 ] ||
    die "model file not cold: $(field model_file_cached_before_mib) MiB cached ($out)"
  if [ "$arm" = K ]; then
    locked="$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9]*\)\..*/\1/p' "$out/output.txt" | tail -1)"
    if [ -z "$locked" ] || [ "$locked" -lt $((want * 9 / 10)) ]; then
      if [ "$soft" = 1 ]; then last_status=failed; echo "  $m K$frac lock short: ${locked:-nothing} of $want MiB, recorded, going on"; return 0; fi
      die "wanted about $want MiB locked, got '${locked:-nothing}' ($out/output.txt)"
    fi
  fi
  printf '  %-10s %-4s %-4s tok/s=%-6s major_faults=%-8s read_mib=%s\n' "$m" "$arm$frac" "$pid" \
    "$(field tok_per_s)" "$(field major_faults)" "$(field read_mib)"
}

# the list of runs, in order. Reps are the outer loop.
specs() { # prints: kind model arm frac prompt
  local m f q
  if [ "$PART_C" = 1 ]; then # p00 is rerun in this session: only ratios inside one session are compared
    for q in p00 q1 q2 q3; do for m in $MODELS; do echo "c $m S 0 $q"; echo "c $m K 75 $q"; done; done
    return
  fi
  for m in $MODELS; do
    echo "a $m S 0 p00"
    for f in $FRACS; do echo "a $m K $f p00"; done
  done
  for q in q1 q2 q3; do for m in $MODELS; do echo "b $m S 0 $q"; echo "b $m K 75 $q"; done; done
}

case "${1:-}" in
  plan)
    n=$(specs | wc -l)
    for m in $MODELS; do echo "$m: file $(size_mib "$m") MiB, cap $(cap_of "$m"), tokens ${TOKENS[$m]}"; done
    echo "$((n * REPS)) runs ($n settings x $REPS reps)"
    ;;
  sweep)
    which="${2:-all}"
    case "$(uname -r)" in *+pinwheel*) die "this is the custom kernel, run this on the normal one" ;; esac
    [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "not on AC power"
    for m in $MODELS; do [ -f "$(list_of "$m")" ] || die "no pin list for $m"; done
    [ "${SKIP_SUDO:-0}" = 1 ] || sudo -v
    mkdir -p "$data"
    touch "$done_file"
    exec 9> /tmp/pinwheel-sweep.lock
    flock -n 9 || die "another sweep is running (lock /tmp/pinwheel-sweep.lock)"
    total=$(($(specs | wc -l) * REPS))
    for rep in $(seq 1 "$REPS"); do
      while read -r kind m arm frac pid; do
        [ "$which" = all ] || [ "$which" = "$kind" ] || continue
        key="$rep $kind $m $arm$frac $pid"
        if grep -q "^$key " "$done_file"; then continue; fi
        [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "AC power lost"
        echo "run $(($(wc -l < "$done_file") + 1))/$total: rep $rep, $kind $m $arm$frac $pid"
        soft=0; [ "$arm" = K ] && [ "$frac" = 85 ] && soft=1
        one "$m" "$arm" "$frac" "$pid" "$soft" < /dev/null
        echo "$key $last_status $(basename "${last_out:-none}")" >> "$done_file"
      done < <(specs)
    done
    echo "sweep finished: $(wc -l < "$done_file") runs listed in $done_file"
    ;;
  *) sed -n '2,10p' "$0"; exit 2 ;;
esac
