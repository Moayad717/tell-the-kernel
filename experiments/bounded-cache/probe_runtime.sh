#!/usr/bin/env bash
# probe_runtime.sh - plan section 9.1/9.2: per model, with no cap and 20 tokens,
#   1. S (stock) for the reference text,
#   2. B at R = 0 in its own scope: its peak gives runtime = peak - resident(R=0) - 2 x slot,
#   3. KD with a quarter of the file locked, for the text check,
# then the rule: resident = cap - runtime - 2 x slot - 24, cap = 70% of the file.
# Writes experiments/bounded-cache/data/probes/<model>/ and prints one line per model. No sudo needed.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
P="Write a detailed history of the printing press and its effects on European society."
for m in ${MODELS:-tinyllama qwen3 qwen3_1_7b qwen3_4b qwen35_4b qwen35_9b}; do
  v="MODEL_$m"; M="${!v}"
  size=$(($(stat -c %s "$M") / 1048576)); cap=$((size * 70 / 100))
  out="$repo/experiments/bounded-cache/data/probes/$m"; mkdir -p "$out"
  base=("$LLAMA_BIN" -m "$M" -p "$P" -n 20 --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1 --no-repack)
  taskset -c 0,2,4,6,8,10 "${base[@]}" > "$out/s.txt" 2> "$out/s.err"
  systemd-run --user --scope --quiet -p MemorySwapMax=0 -- bash -c '
    o=$1; shift; taskset -c 0,2,4,6,8,10 "$@" > "$o/b.txt" 2> "$o/b.err"
    cg=$(sed -n "s/^0:://p" /proc/self/cgroup); cat /sys/fs/cgroup$cg/memory.peak > "$o/b.peak"' _ "$out" \
    "${base[@]}" --bc-list "$repo/controller/pin_list_${m}_K.csv" --bc-resident-mib 0
  taskset -c 0,2,4,6,8,10 "${base[@]}" --pin-list "$repo/experiments/bounded-cache/lists/pin_list_${m}_O.csv" \
    --pin-mib $((size / 4)) --kd > "$out/kd.txt" 2> "$out/kd.err"
  peak=$(($(cat "$out/b.peak") / 1048576))
  res=$(grep -oE 'bc: resident [0-9.]+' "$out/b.err" | awk '{print int($3 + 0.5)}')
  slot=$(grep -oE 'slot [0-9.]+ MiB' "$out/b.err" | awk '{print int($2 + 0.999)}')
  runtime=$((peak - res - 2 * slot))
  rule=$((cap - runtime - 2 * slot - 24))
  same_b=$(cmp -s "$out/s.txt" "$out/b.txt" && echo yes || echo NO)
  same_kd=$(cmp -s "$out/s.txt" "$out/kd.txt" && echo yes || echo NO)
  line="$m cap $cap peak_R0 $peak resident_R0 $res slot $slot runtime $runtime rule_resident $rule B_text_same $same_b KD_text_same $same_kd"
  echo "$line" | tee "$out/summary.txt"
done
