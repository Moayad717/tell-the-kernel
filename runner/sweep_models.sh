#!/usr/bin/env bash
# sweep_models.sh - "lock what every token uses" on seven models (plan: experiments/hardware-evaluation/plans/model-study.md).
#
# Needs no custom kernel and no module. Run it on the NORMAL kernel (the one of the cliff study and the watcher study),
# on AC power, with nothing else running. sudo is used by record_run.sh to drop the page cache and
# start the recorder, as in every earlier sweep.
#
#   ./runner/sweep_models.sh lists    build the pin lists (already in the repo, rebuilds them identically)
#   ./runner/sweep_models.sh plan     print what would run, and for how long, without running anything
#   ./runner/sweep_models.sh sweep    the official runs. Safe to run again: it skips what is done.
#   MODELS="tinyllama qwen3_4b" ./runner/sweep_models.sh sweep    only some models
#   CAP_PCT=50 MODELS=gemma4_e4b ./runner/sweep_models.sh sweep   a different cap (percent of the file, default 70)
#
# Arms per model: S stock, K the lock list without the sparsely read tables, and for models whose
# token_embd is NOT tied to the output layer also L, the old list of the simple-fixes study (token_embd first).
# Cap = 70% of the model file, lock = 75% of the cap (the shape of the simple-fixes study). Reps are the outer loop.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
maps="$repo/experiments/page-traces/results/maps"
data="$repo/experiments/hardware-evaluation/data"
PCT="${CAP_PCT:-70}" # the cap as a percentage of the model file. 70 is the plan of the first study
done_file="$data/sweep_models_done.txt"
[ "$PCT" = 70 ] || done_file="$data/sweep_models_done_cap${PCT}.txt"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"

# key  tokens   (more tokens for the fast models so that the load does not dominate)
MODELS="${MODELS:-tinyllama qwen3_1_7b qwen3_4b qwen35_4b qwen3 qwen35_9b gemma4_e4b}"
REPS="${REPS:-3}"
declare -A TOKENS=([tinyllama]=120 [qwen3_1_7b]=120 [qwen3_4b]=60 [qwen35_4b]=60 [qwen3]=40 [qwen35_9b]=40 [gemma4_e4b]=40)

die() { echo "STOP: $*" >&2; exit 1; }

file_of() { local v="MODEL_$1"; echo "${!v}"; }
size_mib() { echo $(($(stat -c %s "$(file_of "$1")") / 1048576)); }
cap_of() { echo $(($(size_mib "$1") * PCT / 100)); }
lock_of() { echo $(($(cap_of "$1") * 75 / 100)); }
list_of() { echo "$repo/controller/pin_list_$1_$2.csv"; } # $2 = L or K
# L and K are the same arm when they lock exactly the same tensors within the lock budget
# (true when token_embd is tied to the output layer, and for Gemma, whose extra tensor sits past the budget)
tied() {
  python3 - "$(list_of "$1" L)" "$(list_of "$1" K)" "$(lock_of "$1")" << 'PY'
import csv, sys
a, b, lim = sys.argv[1], sys.argv[2], float(sys.argv[3])
cut = lambda p: [r['tensor'] for r in csv.DictReader(open(p)) if float(r['cum_mib']) <= lim]
sys.exit(0 if cut(a) == cut(b) else 1)
PY
}
arms_of() { if tied "$1"; then echo "S K"; else echo "S L K"; fi; }

build_lists() {
  for m in $MODELS; do
    python3 "$repo/controller/make_pin_list.py" --tensor-map "$maps/tensor_map_$m.csv" --out "$(list_of "$m" L)" > /dev/null
    python3 "$repo/controller/make_pin_list.py" --tensor-map "$maps/tensor_map_$m.csv" --out "$(list_of "$m" K)" --skip-sparse > /dev/null
  done
}

one() { # model arm rep
  local m=$1 arm=$2 out card locked want
  local -a vars=(MODEL="$m" EXPERIMENT=hardware-evaluation CAP_MIB="$(cap_of "$m")" N_TOKENS="${TOKENS[$m]}" TAG=official)
  if [ "$arm" != S ]; then
    vars+=(PIN_LIST="$(list_of "$m" "$arm")" PIN_MIB="$(lock_of "$m")" PIN_TAG="$arm")
  fi
  env "${vars[@]}" "$repo/runner/record_run.sh" > "$data/.sweep_models_last.log" 2>&1 ||
    { tail -n 20 "$data/.sweep_models_last.log" >&2; die "record_run.sh failed for $m $arm"; }
  out="$(sed -n 's/^done: //p' "$data/.sweep_models_last.log" | tail -1)"
  card="$out/run_card.txt"
  field() { sed -n "s/^$1: //p" "$card" | tail -1; }
  [ "$(field exit_code)" = 0 ] || die "model exit code $(field exit_code), see $out/output.txt"
  [ "$(field tok_per_s)" != NA ] || die "no speed line, see $out/output.txt"
  [ "$(field model_file_cached_before_mib)" != NA ] && [ "$(field model_file_cached_before_mib)" -le 64 ] ||
    die "model file not cold: $(field model_file_cached_before_mib) MiB cached ($out)"
  if [ "$arm" != S ]; then
    want="$(lock_of "$m")"
    locked="$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9]*\)\..*/\1/p' "$out/output.txt" | tail -1)"
    [ -n "$locked" ] && [ "$locked" -ge $((want * 9 / 10)) ] ||
      die "wanted about $want MiB locked, got '${locked:-nothing}' ($out/output.txt)"
  fi
  printf '  %-12s %-2s tok/s=%-6s major_faults=%-8s read_mib=%s\n' "$m" "$arm" \
    "$(field tok_per_s)" "$(field major_faults)" "$(field read_mib)"
  last_out=$out
}

case "${1:-}" in
  lists)
    build_lists
    for m in $MODELS; do
      printf '%-12s file %5d MiB  cap %5d  lock %5d  tokens %3d  arms: %s\n' "$m" "$(size_mib "$m")" "$(cap_of "$m")" "$(lock_of "$m")" "${TOKENS[$m]}" "$(arms_of "$m")"
    done
    ;;
  plan)
    n=0
    for m in $MODELS; do
      printf '%-12s file %5d MiB  cap %5d  lock %5d  tokens %3d  arms: %s\n' "$m" "$(size_mib "$m")" "$(cap_of "$m")" "$(lock_of "$m")" "${TOKENS[$m]}" "$(arms_of "$m")"
      n=$((n + REPS * $(wc -w <<< "$(arms_of "$m")")))
    done
    echo "$n runs"
    ;;
  sweep)
    case "$(uname -r)" in *+pinwheel*) [ "${KERNEL_OK:-0}" = 1 ] || die "this is the custom kernel. The cliff study and the watcher study ran on the normal one: reboot into it (or KERNEL_OK=1 to run here anyway)" ;; esac
    [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "not on AC power"
    for m in $MODELS; do [ -f "$(list_of "$m" K)" ] || die "no pin lists: run '$0 lists'"; done
    exec 9>/tmp/pinwheel-sweep.lock
    flock -n 9 || die "another sweep is running (lock /tmp/pinwheel-sweep.lock)"
    sudo -v
    mkdir -p "$data"
    touch "$done_file"
    total=0
    for m in $MODELS; do total=$((total + REPS * $(wc -w <<< "$(arms_of "$m")"))); done
    for rep in $(seq 1 "$REPS"); do
      for m in $MODELS; do
        for arm in $(arms_of "$m"); do
          if grep -q "^$rep $m $arm " "$done_file"; then continue; fi
          [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "AC power lost"
          echo "run $(($(wc -l < "$done_file") + 1))/$total: rep $rep, $m $arm"
          one "$m" "$arm"
          echo "$rep $m $arm $(basename "$last_out")" >> "$done_file"
        done
      done
    done
    echo "sweep finished: $(wc -l < "$done_file") runs listed in $done_file"
    ;;
  *)
    sed -n '2,16p' "$0"
    exit 2
    ;;
esac
