#!/usr/bin/env bash
# sweep_cliff_edge.sh - where the cliff starts: caps 95, 90 and 85%, stock and lock, with stock at 100% as the same-session reference.
# Plan: experiments/hardware-evaluation/plans/cliff-edge.md (written before the runs).
#
# Normal kernel, AC power, nothing else running. sudo is used by record_run.sh (drop_caches, recorder).
#
#   ./runner/sweep_cliff_edge.sh plan     what would run, with caps in MiB
#   ./runner/sweep_cliff_edge.sh sweep    all 42 runs (about 70 minutes). Safe to run again: skips done runs
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
data="${ROBUST_DATA:-$repo/experiments/hardware-evaluation/data}"
done_file="$data/sweep_cliff_edge_done.txt"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"

MODELS="${MODELS:-tinyllama qwen3}"
REPS="${REPS:-3}"
# cap base as in the original cliff runs (runner/pilot_cap_sweep.sh): cap MiB = pct * base / 100 + 68
declare -A BASE=([tinyllama]=637 [qwen3]=5004)
declare -A TOKENS=([tinyllama]=200 [qwen3]=100)
declare -A S_CAPS=([tinyllama]="100 95 90 85" [qwen3]="100 95 90 85")
K_CAPS="95 90 85"
LOCK_PCT=75 # share of the cap locked, as in the model study

die() { echo "STOP: $*" >&2; exit 1; }
cap_mib() { echo $(($2 * ${BASE[$1]} / 100 + 68)); }
list_of() { echo "$repo/controller/pin_list_$1_K.csv"; }

# one run. args: model arm(S|K) cap_pct ; sets last_out
one() {
  local m=$1 arm=$2 pct=$3 cap out card locked want rc=0
  cap=$(cap_mib "$m" "$pct")
  local -a vars=(MODEL="$m" EXPERIMENT=hardware-evaluation CAP_MIB="$cap" N_TOKENS="${TOKENS[$m]}" TAG=official PROMPT_ID=p00)
  want=$((cap * LOCK_PCT / 100))
  if [ "$arm" = K ]; then vars+=(PIN_LIST="$(list_of "$m")" PIN_MIB="$want" PIN_TAG="K$LOCK_PCT"); fi
  env "${vars[@]}" "${RECORD_RUN:-$repo/runner/record_run.sh}" > "$data/.sweep_cliff_edge_last.log" 2>&1 || rc=$?
  out="$(sed -n 's/^done: //p' "$data/.sweep_cliff_edge_last.log" | tail -1)"
  last_out=$out
  if [ "$rc" != 0 ] || [ -z "$out" ] || [ ! -f "$out/run_card.txt" ]; then
    tail -n 20 "$data/.sweep_cliff_edge_last.log" >&2; die "record_run.sh failed for $m $arm $pct%"
  fi
  card="$out/run_card.txt"
  field() { sed -n "s/^$1: //p" "$card" | tail -1; }
  [ "$(field exit_code)" = 0 ] && [ "$(field tok_per_s)" != NA ] || die "model exit code $(field exit_code) or no speed, see $out/output.txt"
  [ "$(field model_file_cached_before_mib)" != NA ] && [ "$(field model_file_cached_before_mib)" -le 64 ] ||
    die "model file not cold: $(field model_file_cached_before_mib) MiB cached ($out)"
  if [ "$arm" = K ]; then
    locked="$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9]*\)\..*/\1/p' "$out/output.txt" | tail -1)"
    [ -n "$locked" ] && [ "$locked" -ge $((want * 9 / 10)) ] || die "wanted about $want MiB locked, got '${locked:-nothing}' ($out/output.txt)"
  fi
  printf '  %-10s %-2s %3s%% (%5s MiB)  tok/s=%-7s major_faults=%-9s read_mib=%s\n' "$m" "$arm" "$pct" "$cap" \
    "$(field tok_per_s)" "$(field major_faults)" "$(field read_mib)"
}

specs() { # model arm pct, in run order inside one rep: per model, caps from high to low, K after S at the same cap
  local m c
  for m in $MODELS; do
    for c in ${S_CAPS[$m]}; do
      echo "$m S $c"
      case " $K_CAPS " in *" $c "*) echo "$m K $c" ;; esac
    done
  done
}

case "${1:-}" in
  plan)
    for m in $MODELS; do
      printf '%s: %s tokens, caps' "$m" "${TOKENS[$m]}"
      for c in ${S_CAPS[$m]}; do printf ' %s%%=%sMiB' "$c" "$(cap_mib "$m" "$c")"; done
      printf ', K at %s with %s%% of the cap locked\n' "$K_CAPS" "$LOCK_PCT"
    done
    n=$(specs | wc -l)
    echo "$((n * REPS)) runs ($n settings x $REPS reps)"
    ;;
  sweep)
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
      while read -r m arm pct; do
        key="$rep $m $arm $pct"
        if grep -q "^$key " "$done_file"; then continue; fi
        [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "AC power lost"
        echo "run $(($(wc -l < "$done_file") + 1))/$total: rep $rep, $m $arm $pct%"
        one "$m" "$arm" "$pct" < /dev/null
        echo "$key ok $(basename "$last_out")" >> "$done_file"
      done < <(specs)
    done
    echo "sweep finished: $(wc -l < "$done_file") runs listed in $done_file"
    ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
