#!/usr/bin/env bash
# lock_logits.sh - does the lock change the logits? Plan: plans/lock-logits.md
#
#   ./experiments/hardware-evaluation/lock_logits.sh        both models, a few minutes, no sudo
#   MODELS=tinyllama ./experiments/hardware-evaluation/lock_logits.sh
#
# Stock under the K cap saves the logits (--kl-divergence-base), then K (same cap, lock 75% of
# the cap) is compared against them (--kl-divergence). Results: results/lock_logits.csv and
# results/lock_logits.md. Logs: data/lock_logits/, base logit files: ~/.cache/pinwheel-lock-logits.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"

MODELS="${MODELS:-tinyllama qwen3_4b}"
CPUS="${CPUS:-0,2,4,6,8,10}"
PERPLEXITY="${PERPLEXITY:-$(dirname "$LLAMA_BIN")/llama-perplexity}"
TEXT_COMMIT=c3bfb64
data="$here/data/lock_logits"
KLD_DIR="${KLD_DIR:-$HOME/.cache/pinwheel-lock-logits}" # base logit files, hundreds of MB, kept out of git
res="$here/results"
mkdir -p "$data" "$res" "$KLD_DIR"

die() { echo "STOP: $*" >&2; exit 1; }
file_of() { local v="MODEL_$1"; echo "${!v}"; }
size_mib() { echo $(($(stat -c %s "$(file_of "$1")") / 1048576)); }
cap_of() { echo $(($(size_mib "$1") * 70 / 100)); }
lock_of() { echo $(($(cap_of "$1") * 75 / 100)); }

[ -x "$PERPLEXITY" ] || die "no llama-perplexity at $PERPLEXITY"
"$PERPLEXITY" --help 2>&1 | grep -c -- --pin-list > /dev/null || die "llama-perplexity is not the patched build"
[ "$(ulimit -l)" = unlimited ] || die "memlock is $(ulimit -l), the lock needs unlimited"

text="$data/text.txt"
if [ ! -f "$text" ]; then
  git -C "$repo" show "$TEXT_COMMIT:docs/research-log.md" > "$text.full"
  head -c 40000 "$text.full" > "$text" && rm "$text.full"
fi
text_sha="$(sha256sum "$text" | cut -c1-16)"

# one llama-perplexity run under the cap. args: model arm log
#   S   stock, saves the base logits
#   C   control: stock again, compared with the base (the floor set by the 16-bit storage of the base)
#   K   lock, compared with the base
run() {
  local m=$1 arm=$2 log=$3 base="$KLD_DIR/base_$1.kld"
  local -a cmd=(systemd-run --user --scope --quiet -p "MemoryMax=$(cap_of "$m")M" -p MemorySwapMax=0 --
    taskset -c "$CPUS" "$PERPLEXITY" -m "$(file_of "$m")" -f "$text" -c 128 -b 128 -ub 128 --chunks 32 -t 6 --seed 1 --no-repack)
  if [ "$arm" = S ]; then
    cmd+=(--kl-divergence-base "$base")
  else
    [ -f "$base" ] || die "no base logits for $m"
    cmd+=(--kl-divergence-base "$base" --kl-divergence)
    [ "$arm" = K ] && cmd+=(--pin-list "$repo/controller/pin_list_${m}_K.csv" --pin-mib "$(lock_of "$m")")
  fi
  echo "  $m $arm: cap $(cap_of "$m") MiB$([ "$arm" = K ] && echo ", lock $(lock_of "$m") MiB")"
  "${cmd[@]}" > "$log" 2>&1 || { tail -n 20 "$log" >&2; die "$m $arm failed"; }
}

csv="$res/lock_logits.csv"
echo "model,cap_mib,lock_mib,locked_mib,text_sha,ppl_control,ppl_lock,max_kld_control,mean_kld,max_kld,same_top_pct,rms_dp_lock,rms_dp_control" > "$csv"
get() { sed -n "s/^$1 *: *\([-0-9.e]*\).*/\1/p" "$2" | tail -1; }
for m in $MODELS; do
  [ -f "$(file_of "$m")" ] || die "model $m missing"
  [ -f "$repo/controller/pin_list_${m}_K.csv" ] || die "no pin list for $m"
  run "$m" S "$data/${m}_S.log"
  run "$m" C "$data/${m}_C.log"
  run "$m" K "$data/${m}_K.log"
  locked="$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9.]*\) MiB.*/\1/p' "$data/${m}_K.log" | tail -1)"
  [ -n "$locked" ] || die "$m K: llama.cpp did not print 'pin: locked'"
  awk -v l="$locked" -v w="$(lock_of "$m")" 'BEGIN { exit !(l >= 0.99 * w) }' || die "$m K: locked $locked of $(lock_of "$m") MiB"
  k="$data/${m}_K.log" c="$data/${m}_C.log"
  echo "$m,$(cap_of "$m"),$(lock_of "$m"),$locked,$text_sha,$(get 'Mean PPL(Q)' "$c"),$(get 'Mean PPL(Q)' "$k"),$(get 'Maximum KLD' "$c"),$(get 'Mean *KLD' "$k"),$(get 'Maximum KLD' "$k"),$(get 'Same top p' "$k"),$(get 'RMS Δp' "$k"),$(get 'RMS Δp' "$c")" >> "$csv"
done

python3 - "$csv" "$res/lock_logits.md" << 'PY'
import csv, sys
rows = list(csv.DictReader(open(sys.argv[1])))
f = lambda x: float(x) if x not in ("", None) else float("nan")
out = ["# Lock and logits (plan: plans/lock-logits.md)", "",
       "Control C = stock run again against the saved stock logits: the floor set by the 16-bit storage of the base file.", "",
       "| Model | Cap MiB | Locked MiB | PPL control | PPL lock | Mean KLD lock | Max KLD lock | Max KLD control | Same top % |",
       "|---|---|---|---|---|---|---|---|---|"]
for r in rows:
    out.append(f"| {r['model']} | {r['cap_mib']} | {r['locked_mib']} | {r['ppl_control']} | {r['ppl_lock']} "
               f"| {r['mean_kld']} | {r['max_kld']} | {r['max_kld_control']} | {r['same_top_pct']} |")
l1 = all(abs(f(r["mean_kld"])) <= 1e-6 for r in rows)
l2 = all(f(r["same_top_pct"]) == 100.0 for r in rows)
l3 = all(r["ppl_control"] and r["ppl_control"] == r["ppl_lock"] for r in rows)
same = all(r["max_kld"] == r["max_kld_control"] and r["rms_dp_lock"] == r["rms_dp_control"] for r in rows)
out += ["", f"L1 mean KLD 0: {'pass' if l1 else 'FAIL'}",
        f"L2 same top 100%: {'pass' if l2 else 'FAIL'}",
        f"L3 same perplexity (lock vs control, all printed digits): {'pass' if l3 else 'FAIL'}",
        f"Lock indistinguishable from the control (max KLD and RMS dp equal): {'yes' if same else 'NO'}"]
open(sys.argv[2], "w").write("\n".join(out) + "\n")
print("\n".join(out))
PY
