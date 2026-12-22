#!/usr/bin/env bash
# sweep_bounded_cache.sh - the lock against a bounded-cache bypass (plan: experiments/bounded-cache/plan.md).
#
# Same setup as the six-model study (runner/sweep_models.sh): cap 70% of the file, lock 75% of the cap,
# same prompt and flags, cold file before every run. Run it on the NORMAL kernel, on AC power, with
# nothing else running. sudo is used by record_run.sh to drop the page cache and start the recorder.
#
#   ./runner/sweep_bounded_cache.sh plan      print what would run
#   ./runner/sweep_bounded_cache.sh all       every stage below, in order (the usual way). Safe to run again: it skips what is done.
#   ./runner/sweep_bounded_cache.sh sweep     stage 1: TinyLlama and Qwen3-8B, arms S K KH KD KDS B (plan sections 2 to 8)
#   ./runner/sweep_bounded_cache.sh models    stage 2: the four other models with the cliff, arms S K KD B (9.2)
#   ./runner/sweep_bounded_cache.sh prompt    stage 3: a second prompt on TinyLlama and Qwen3-8B, arms S K KD B (9.4)
#   ./runner/sweep_bounded_cache.sh sharing   stage 4: two copies of Qwen3-8B on one file (9.3, runner/sharing_test.sh)
#
# Arms: S stock, K the lock (K list, 75% of the cap), KH the lock plus read-ahead hints (--hint-ahead-mib,
# plan section 7), KD the lock plus next-layer hints and finished-layer drops (--kd, plan section 8), KDS the same
# with the share-safe drop (--kd-pageout), B the bounded-cache bypass (--bc-* flags in the
# llama.cpp patch): a resident set of R MiB read once with O_DIRECT, the other layers streamed with
# O_DIRECT into two layer buffers, 8 reader threads, 1 MiB reads. R from calibration (plan section 6).
# Reps are the outer loop, 3 reps, arms in the order S K KH KD KDS B within a rep.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
data="$repo/experiments/bounded-cache/data"
done_file="$data/sweep_done.txt"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"

REPS="${REPS:-3}"
CORE_MODELS="tinyllama qwen3"
CORE_ARMS="S K KH KD KDS B"                                  # plan sections 2 to 8
MORE_MODELS="qwen3_1_7b qwen3_4b qwen35_4b qwen35_9b"         # plan section 9.2
MORE_ARMS="S K KD B"
PROMPT2="q1"                                                  # plan section 9.4
PROMPT2_TEXT="Explain how a hash table works and give a small example in Python."
declare -A TOKENS=([tinyllama]=120 [qwen3]=40 [qwen3_1_7b]=120 [qwen3_4b]=60 [qwen35_4b]=60 [qwen35_9b]=40)
# B's resident MiB and KD's lock: calibrated (sections 6 and 8) on the two core models, the rule of 9.1 on the others
declare -A RES=([tinyllama]=320 [qwen3]=2880 [qwen3_1_7b]=482 [qwen3_4b]=1314 [qwen35_4b]=1466 [qwen35_9b]=3294)
declare -A KDLOCK=([tinyllama]=320 [qwen3]=2880 [qwen3_1_7b]=482 [qwen3_4b]=1314 [qwen35_4b]=1466 [qwen35_9b]=3294)
declare -A HINT=([tinyllama]=8 [qwen3]=64) # KH's hint window in MiB, plan section 7
KDDEPTH=1

die() { echo "STOP: $*" >&2; exit 1; }
file_of() { local v="MODEL_$1"; echo "${!v}"; }
size_mib() { echo $(($(stat -c %s "$(file_of "$1")") / 1048576)); }
cap_of() { echo $(($(size_mib "$1") * 70 / 100)); }
lock_of() { echo $(($(cap_of "$1") * 75 / 100)); }
list_of() { echo "$repo/controller/pin_list_$1_K.csv"; }

one() { # model arm [prompt id]
  local m=$1 arm=$2 pid=${3:-p00} out card locked want suffix=""
  local -a vars=(MODEL="$m" EXPERIMENT=bounded-cache CAP_MIB="$(cap_of "$m")" N_TOKENS="${TOKENS[$m]}" TAG=official)
  if [ "$pid" != p00 ]; then
    vars+=(PROMPT_TEXT="$PROMPT2_TEXT" PROMPT_ID="$pid")
    suffix="_$pid"
    [ "$arm" = B ] || vars+=(RUN_SUFFIX="$pid")
  fi
  case "$arm" in
    K) vars+=(PIN_LIST="$(list_of "$m")" PIN_MIB="$(lock_of "$m")" PIN_TAG=K) ;;
    KH) vars+=(PIN_LIST="$(list_of "$m")" PIN_MIB="$(lock_of "$m")" PIN_TAG=KH
      EXTRA_ARGS="--hint-ahead-mib ${HINT[$m]} --hint-threads 8 --hint-kib 128") ;;
    KD) vars+=(PIN_LIST="$repo/experiments/bounded-cache/lists/pin_list_${m}_O.csv" PIN_MIB="${KDLOCK[$m]}" PIN_TAG=KD
      EXTRA_ARGS="--kd --kd-depth $KDDEPTH --hint-threads 8 --hint-kib 128") ;;
    KDS) vars+=(PIN_LIST="$repo/experiments/bounded-cache/lists/pin_list_${m}_O.csv" PIN_MIB="${KDLOCK[$m]}" PIN_TAG=KDS
      EXTRA_ARGS="--kd --kd-pageout --kd-depth $KDDEPTH --hint-threads 8 --hint-kib 128") ;;
    B) vars+=(RUN_SUFFIX="bc${RES[$m]}$suffix"
      EXTRA_ARGS="--bc-list $(list_of "$m") --bc-resident-mib ${RES[$m]} --bc-threads 8 --bc-chunk-kib 1024") ;;
  esac
  env "${vars[@]}" "$repo/runner/record_run.sh" > "$data/.sweep_last.log" 2>&1 ||
    { tail -n 20 "$data/.sweep_last.log" >&2; die "record_run.sh failed for $m $arm"; }
  out="$(sed -n 's/^done: //p' "$data/.sweep_last.log" | tail -1)"
  card="$out/run_card.txt"
  field() { sed -n "s/^$1: //p" "$card" | tail -1; }
  [ "$(field exit_code)" = 0 ] || die "model exit code $(field exit_code), see $out/output.txt"
  [ "$(field tok_per_s)" != NA ] || die "no speed line, see $out/output.txt"
  [ "$(field model_file_cached_before_mib)" != NA ] && [ "$(field model_file_cached_before_mib)" -le 64 ] ||
    die "model file not cold: $(field model_file_cached_before_mib) MiB cached ($out)"
  case "$arm" in
    K | KH | KD | KDS)
      want="$(lock_of "$m")"
      case "$arm" in KD | KDS) want="${KDLOCK[$m]}" ;; esac
      locked="$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9]*\)\..*/\1/p' "$out/output.txt" | tail -1)"
      [ -n "$locked" ] && [ "$locked" -ge $((want * 9 / 10)) ] ||
        die "wanted about $want MiB locked, got '${locked:-nothing}' ($out/output.txt)"
      if [ "$arm" = KH ]; then grep -q '^dh: unlocked_mib' "$out/output.txt" || die "no hint report in $out/output.txt"; fi
      case "$arm" in KD | KDS) grep -q '^kd: streamed_layers' "$out/output.txt" || die "no KD report in $out/output.txt" ;; esac
      if [ "$arm" = KDS ]; then grep -q '^kd: drop PAGEOUT' "$out/output.txt" || die "KDS did not use PAGEOUT ($out/output.txt)"; fi
      ;;
    B)
      grep -q '^bc: resident_mib' "$out/output.txt" || die "no bounded-cache report in $out/output.txt"
      grep -q 'io_errors 0 ' "$out/output.txt" || die "bounded-cache read errors, see $out/output.txt"
      ;;
  esac
  printf '  %-10s %s tok/s=%-6s read_mib=%-7s peak_mib=%-5s oom=%s\n' "$m" "$arm" \
    "$(field tok_per_s)" "$(field read_mib)" "$(field memory_peak_mib)" "$(field oom_kill)"
  last_out=$out
}

preflight() {
  case "$(uname -r)" in *+pinwheel*) [ "${KERNEL_OK:-0}" = 1 ] || die "this is the custom kernel: reboot into the normal one" ;; esac
  [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "not on AC power"
  for m in $MORE_MODELS; do case "${RES[$m]}" in R_*) die "no resident size for $m yet (plan 9.1)" ;; esac; done
  exec 9>/tmp/pinwheel-sweep.lock
  flock -n 9 || die "another sweep is running (lock /tmp/pinwheel-sweep.lock)"
  sudo -v
  mkdir -p "$data"
}

stage() { # name models arms prompt done_file
  local name=$1 models=$2 arms=$3 pid=$4 df=$5 total rep m arm
  touch "$df"
  total=$((REPS * $(wc -w <<< "$models") * $(wc -w <<< "$arms")))
  echo "== $name: $total runs"
  for rep in $(seq 1 "$REPS"); do
    for m in $models; do
      for arm in $arms; do
        if grep -q "^$rep $m $arm " "$df"; then continue; fi
        [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "AC power lost"
        sudo -v
        echo "$name run $(($(wc -l < "$df") + 1))/$total: rep $rep, $m $arm"
        one "$m" "$arm" "$pid"
        echo "$rep $m $arm $(basename "$last_out")" >> "$df"
      done
    done
  done
}

sharing() {
  local df="$data/sharing_done.txt" rep arm out
  touch "$df"
  echo "== sharing: 10 runs"
  for rep in $(seq 1 "$REPS"); do
    for arm in KD2 KDS2 B2; do
      if grep -q "^$rep $arm " "$df"; then continue; fi
      sudo -v
      "$repo/runner/sharing_test.sh" "$arm" | tee "$data/.sharing_last.log"
      out="$(sed -n 's/^done: //p' "$data/.sharing_last.log" | tail -1)"
      echo "$rep $arm $(basename "$out")" >> "$df"
    done
  done
  if ! grep -q "^1 B2big " "$df"; then
    sudo -v
    "$repo/runner/sharing_test.sh" B2big | tee "$data/.sharing_last.log"
    echo "1 B2big $(basename "$(sed -n 's/^done: //p' "$data/.sharing_last.log" | tail -1)")" >> "$df"
  fi
}

case "${1:-}" in
  plan)
    for m in $CORE_MODELS $MORE_MODELS; do
      printf '%-11s file %5d MiB  cap %5d  lock %5d  KH %4s  KD lock %5s  B resident %5s  tokens %3d\n' "$m" "$(size_mib "$m")" \
        "$(cap_of "$m")" "$(lock_of "$m")" "${HINT[$m]:--}" "${KDLOCK[$m]}" "${RES[$m]}" "${TOKENS[$m]}"
    done
    echo "core $((REPS * 2 * 6)) runs, models $((REPS * 4 * 4)), prompt $((REPS * 2 * 4)), sharing $((REPS * 3 + 1))"
    ;;
  sweep) preflight; stage core "$CORE_MODELS" "$CORE_ARMS" p00 "$done_file" ;;
  models) preflight; stage models "$MORE_MODELS" "$MORE_ARMS" p00 "$data/sweep_more_models_done.txt" ;;
  prompt) preflight; stage prompt "$CORE_MODELS" "$MORE_ARMS" "$PROMPT2" "$data/sweep_prompt_done.txt" ;;
  sharing) preflight; sharing ;;
  all)
    preflight
    stage core "$CORE_MODELS" "$CORE_ARMS" p00 "$done_file"
    stage models "$MORE_MODELS" "$MORE_ARMS" p00 "$data/sweep_more_models_done.txt"
    stage prompt "$CORE_MODELS" "$MORE_ARMS" "$PROMPT2" "$data/sweep_prompt_done.txt"
    sharing
    echo "all stages finished"
    ;;
  *)
    sed -n '2,20p' "$0"
    exit 2
    ;;
esac
