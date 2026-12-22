#!/usr/bin/env bash
# sharing_test.sh - two copies of Qwen3-8B on one file in one cgroup (plan: experiments/bounded-cache/plan.md, 9.3).
#
#   ./runner/sharing_test.sh ARM     one run of KD2, KDS2, B2 or B2big; prints one line, writes
#                                    experiments/bounded-cache/data/sharing/<run_id>/
#
# Both copies start together in one systemd scope capped at CAP_MIB (default 3830 = the single cap 3355
# plus one more process's runtime and streaming room, 3355 - 2880). Same prompt and flags as record_run.sh,
# 40 tokens each, 3 cores each, cold file (page cache dropped with sudo). Recorded: each copy's speed and
# exit code, both copies' read_bytes, the scope's memory.peak and oom_kill.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
ARM="${1:?usage: $0 KD2|KDS2|B2|B2big}"
CAP="${CAP_MIB:-3830}"
M="$MODEL_qwen3"
list_o="$repo/experiments/bounded-cache/lists/pin_list_qwen3_O.csv"
list_k="$repo/controller/pin_list_qwen3_K.csv"
P="Write a detailed history of the printing press and its effects on European society."
case "$ARM" in
  KD2) extra=(--pin-list "$list_o" --pin-mib 2880 --kd --kd-depth 1 --hint-threads 8 --hint-kib 128) ;;
  KDS2) extra=(--pin-list "$list_o" --pin-mib 2880 --kd --kd-pageout --kd-depth 1 --hint-threads 8 --hint-kib 128) ;;
  B2) extra=(--bc-list "$list_k" --bc-resident-mib 1450 --bc-threads 8 --bc-chunk-kib 1024) ;;
  B2big) extra=(--bc-list "$list_k" --bc-resident-mib 2880 --bc-threads 8 --bc-chunk-kib 1024) ;;
  *) echo "unknown arm $ARM" >&2; exit 2 ;;
esac
run_id="$(date +%Y%m%d_%H%M%S)_qwen3_two_${ARM}_cap${CAP}"
out="$repo/experiments/bounded-cache/data/sharing/$run_id"
mkdir -p "$out"
sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'
cached=$(($(fincore --bytes --noheadings --output RES "$M" | tr -d ' ') / 1048576))
cmd=("$LLAMA_BIN" -m "$M" -p "$P" -n 40 --ignore-eos -no-cnv -t 3 -tb 3 -c 1024 --temp 0 --seed 1 --no-repack "${extra[@]}")
# OOMPolicy=continue: systemd's default (stop) tears the whole scope down at the first OOM kill, wrapper
# included, so exit codes, peak and oom_kill were never written (first B2big run, 2026-12-22 07:54).
systemd-run --user --scope --quiet -p "MemoryMax=${CAP}M" -p "MemorySwapMax=0" -p "OOMPolicy=continue" -- bash -c '
  o=$1; shift
  taskset -c 0,2,4 "$@" > "$o/a.txt" 2> "$o/a.err" & pa=$!
  taskset -c 6,8,10 "$@" > "$o/b.txt" 2> "$o/b.err" & pb=$!
  while kill -0 $pa 2>/dev/null || kill -0 $pb 2>/dev/null; do
    # via a temp file: a read that fails as the process exits must not empty the last good snapshot
    cat /proc/$pa/io > "$o/a.io.tmp" 2>/dev/null && mv "$o/a.io.tmp" "$o/a.io"
    cat /proc/$pb/io > "$o/b.io.tmp" 2>/dev/null && mv "$o/b.io.tmp" "$o/b.io"
    sleep 0.2
  done
  wait $pa; echo $? > "$o/a.exit"; wait $pb; echo $? > "$o/b.exit"; rm -f "$o/a.io.tmp" "$o/b.io.tmp"
  cg=$(sed -n "s/^0:://p" /proc/self/cgroup)
  cat /sys/fs/cgroup$cg/memory.peak > "$o/peak"; grep "^oom_kill " /sys/fs/cgroup$cg/memory.events > "$o/oom"' _ "$out" "${cmd[@]}" || true
tok() { grep -v 'prompt eval' "$out/$1.err" | grep -oE '[0-9.]+ tokens per second' | tail -1 | cut -d' ' -f1; }
rd() { local b; b=$(awk '/^read_bytes/{print $2}' "$out/$1.io" 2>/dev/null); [ -n "$b" ] && echo $((b / 1048576)) || echo NA; }
# equal only means something when both copies finished
if [ "$(cat "$out/a.exit" 2>/dev/null)" = 0 ] && [ "$(cat "$out/b.exit" 2>/dev/null)" = 0 ]; then
  same=$(cmp -s "$out/a.txt" "$out/b.txt" && echo yes || echo NO)
else same=NA; fi
{
  echo "run_id: $run_id"
  echo "arm: $ARM"
  echo "cap_mib: $CAP"
  echo "model: $M"
  echo "kernel: $(uname -r)"
  echo "model_file_cached_before_mib: $cached"
  echo "args: ${extra[*]}"
  echo "a_exit: $(cat "$out/a.exit" 2>/dev/null || echo NA)"
  echo "b_exit: $(cat "$out/b.exit" 2>/dev/null || echo NA)"
  echo "a_tok_per_s: $(tok a)"
  echo "b_tok_per_s: $(tok b)"
  echo "a_read_mib: $(rd a)"
  echo "b_read_mib: $(rd b)"
  echo "memory_peak_mib: $(($(cat "$out/peak" 2>/dev/null || echo 0) / 1048576))"
  echo "oom_kill: $(awk '{print $2}' "$out/oom" 2>/dev/null)"
  echo "texts_equal: $same"
} > "$out/run_card.txt"
printf '  %-6s a=%s b=%s tok/s  exits %s/%s  peak %s MiB  oom %s  cached_before %s\n' "$ARM" "$(tok a)" "$(tok b)" \
  "$(cat "$out/a.exit" 2>/dev/null)" "$(cat "$out/b.exit" 2>/dev/null)" "$(($(cat "$out/peak" 2>/dev/null || echo 0) / 1048576))" \
  "$(awk '{print $2}' "$out/oom" 2>/dev/null)" "$cached"
echo "done: $out"
