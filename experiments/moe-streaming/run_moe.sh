#!/usr/bin/env bash
# run_moe.sh - Gemma-4-26B-A4B (17 GB file) under a 6 GiB and a 4 GiB memory limit.
# Plan and predictions: experiments/moe-streaming/plan.md (written before these runs).
#
# Arms (llama.cpp flags from controller/moe-streaming.patch):
#   S0    stock mmap, nothing added
#   S     stock mmap with --moe-map: the measurement callback only (every arm below has it too)
#   H     --moe-hint: after the router picks, WILLNEED the picked experts that are not cached
#   K     lock every non-expert tensor (1,802 MiB, controller/pin_list_gemma4_26b_dense.csv)
#   KH    K + H
#   KHBx  K + H + --moe-bias x: in decode, cached experts get a router bonus of x times their
#         cached share, mixing weights restored. CHANGES THE OUTPUT, measured in the quality phase.
#   HB4   H + bias 4 without the lock
#
#   ./run_moe.sh plan       print the runs, run nothing
#   ./run_moe.sh speed      speed runs (128 tokens, 3 chat prompts, caps 6144 and 4096)
#   ./run_moe.sh ref        reference answers of the unchanged model, for the quality phase
#   ./run_moe.sh quality    teacher-forced KL divergence and top-1 agreement against the reference
#   ./run_moe.sh all        speed, ref, quality
#   ./run_moe.sh summary    print the tables from results/
# Safe to stop and start again: finished runs are listed in data/done.txt and skipped.
#
# No sudo needed. Cold start: posix_fadvise(DONTNEED) on the model file drops its cached pages
# (it works because no other process maps the file, checked before every run). No eBPF recorder:
# read volume is the NVMe's sectors-read counter over the run (/proc/diskstats), so keep the machine
# idle. For the official runs with drop_caches and the recorder, OFFICIAL=1 sends the speed phase
# through runner/record_run.sh, which asks for sudo.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
BIN_DIR="$(dirname "$LLAMA_BIN")"
COMPLETION="$BIN_DIR/llama-completion"
PERPLEXITY="$BIN_DIR/llama-perplexity"
# MOE_MODEL=gemma4_26b (default, plan.md) or qwen3_30b (plan_qwen3_30b.md: speed phase only, own folders)
MOE_MODEL="${MOE_MODEL:-gemma4_26b}"
case $MOE_MODEL in
  gemma4_26b)
    MODEL="${MODEL_gemma4_26b:?add MODEL_gemma4_26b to shared/model_paths.env}"
    PIN_MIB=1802 ID_PREFIX=gemma26
    DATA="$here/data" RES="$here/results"
    KLD_DIR="${KLD_DIR:-$HOME/.cache/pinwheel-moe-kld}" ;; # base logit files, about 270 MB each, kept out of git
  qwen3_30b)
    MODEL="${MODEL_qwen3_30b:?run download_qwen3_30b.sh first}"
    PIN_MIB=856 ID_PREFIX=qwen30
    DATA="$here/data/qwen3_30b" RES="$here/results/qwen3_30b"
    KLD_DIR="${KLD_DIR:-$HOME/.cache/pinwheel-moe-kld/qwen3_30b}" ;;
  *) echo "unknown MOE_MODEL $MOE_MODEL"; exit 1 ;;
esac
MAP="$repo/experiments/page-traces/results/maps/expert_map_$MOE_MODEL.csv"
PIN="$repo/controller/pin_list_${MOE_MODEL}_dense.csv"
DONE="$DATA/done.txt"
[ "${OFFICIAL:-0}" = 1 ] && DONE="$DATA/done_official.txt" # the sudo rerun keeps its own list
N_TOKENS="${N_TOKENS:-128}"
CPUS="0,2,4,6,8,10" # one thread per physical core, as record_run.sh
DISK="${DISK:-nvme0n1}"
mkdir -p "$DATA" "$RES" "$KLD_DIR"
touch "$DONE"

declare -A PROMPTS=(
  [p00]="Write a detailed history of the printing press and its effects on European society."
  [p01]="Explain how a refrigerator works, step by step, for a curious teenager. Be thorough."
  [p02]="Write a Python function that checks whether a string is a palindrome, ignoring case and punctuation, then explain the code line by line and give five test cases."
)
chat() {
  case $MOE_MODEL in
    qwen3_30b) printf '<|im_start|>user\n%s<|im_end|>\n<|im_start|>assistant\n' "$1" ;;
    *) printf '<|turn>user\n%s<turn|>\n<|turn>model\n<|channel>thought\n<channel|>' "$1" ;;
  esac
}

flags_of() { # arm -> llama.cpp flags. --moe-map alone only measures (decode reads, cached share of picks)
  local a=$1 f=""
  [ "$a" = S0 ] && { echo ""; return; } # true stock, no measurement callback: shows its cost
  f+=" --moe-map $MAP"
  case $a in K* ) f+=" --pin-list $PIN --pin-mib $PIN_MIB" ;; esac
  case $a in *H* ) f+=" --moe-hint" ;; esac
  case $a in *B* ) f+=" --moe-bias ${a##*B}" ;; esac
  echo "$f"
}

die() { echo "STOP: $*" >&2; exit 1; }

cold() {
  if fuser "$MODEL" > /dev/null 2>&1; then die "another process has the model file open: $(fuser "$MODEL" 2>&1)"; fi
  python3 -c "import os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); os.posix_fadvise(fd,0,0,os.POSIX_FADV_DONTNEED)" "$MODEL"
  # pages still cached after the drop (fincore is in util-linux)
  local left
  left=$(fincore -b -n -o RES "$MODEL" 2> /dev/null | tr -d ' ')
  echo "$((${left:-0} / 1048576))"
}

sectors() { awk -v d="$DISK" '$3==d {print $6}' /proc/diskstats; }

checks() {
  [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "not on AC power"
  case "$(uname -r)" in *+pinwheel*) die "custom kernel: boot the normal one" ;; esac
  [ -x "$COMPLETION" ] && [ -x "$PERPLEXITY" ] || die "llama.cpp binaries missing in $BIN_DIR"
  "$COMPLETION" --help 2>&1 | grep -c -- --moe-bias > /dev/null || die "llama.cpp is built without controller/moe-streaming.patch"
  [ -f "$MAP" ] && [ -f "$PIN" ] || die "expert map or pin list missing"
}

# one speed run: phase arm cap prompt_id rep
speed_one() {
  local arm=$1 cap=$2 pid=$3 rep=$4 trace=${5:-0}
  local id out cached s0 s1 rc tps ptps
  id="$(date +%Y%m%d_%H%M%S)_${ID_PREFIX}_${arm}_cap${cap}_${pid}_r${rep}"
  [ "$trace" = 1 ] && id="${id}_trace"
  out="$DATA/$id"
  mkdir -p "$out"
  local -a cmd=(taskset -c "$CPUS" /usr/bin/time -f "pw_time: majflt=%F maxrss_kb=%M wall_s=%e"
    "$COMPLETION" -m "$MODEL" -p "$(chat "${PROMPTS[$pid]}")" -n "$N_TOKENS" --ignore-eos -no-cnv
    -t 6 -tb 6 -c 1024 --temp 0 --seed 1 --no-repack --no-warmup --log-experts "$out/experts.csv")
  read -r -a f <<< "$(flags_of "$arm")"
  cmd+=("${f[@]}")
  [ "$trace" = 1 ] && cmd+=(--log-router "$out/router.csv")
  cached=$(cold)
  s0=$(sectors)
  timeout 1800 systemd-run --user --scope --quiet -p "MemoryMax=${cap}M" -p MemorySwapMax=0 -- "${cmd[@]}" \
    > "$out/output.txt" 2> "$out/stderr.txt"
  rc=$?
  s1=$(sectors)
  tps=$(grep ' eval time' "$out/stderr.txt" | grep -v prompt | sed -n 's/.*, *\([0-9.]*\) tokens per second.*/\1/p' | tail -1)
  ptps=$(grep 'prompt eval time' "$out/stderr.txt" | sed -n 's/.*, *\([0-9.]*\) tokens per second.*/\1/p' | tail -1)
  local maj moe
  maj=$(sed -n 's/.*majflt=\([0-9]*\).*/\1/p' "$out/stderr.txt" | tail -1)
  moe=$(grep -o 'moe: decode_tokens.*' "$out/stderr.txt" | tail -1)
  {
    echo "run_id: $id"; echo "arm: $arm"; echo "flags:$(flags_of "$arm")"; echo "cap_mib: $cap"; echo "prompt_id: $pid"
    echo "rep: $rep"; echo "trace: $trace"; echo "n_tokens: $N_TOKENS"; echo "exit_code: $rc"; echo "tok_per_s: ${tps:-NA}"
    echo "prompt_tok_per_s: ${ptps:-NA}"; echo "major_faults: ${maj:-NA}"; echo "model_cached_before_mib: $cached"
    echo "disk_read_mib: $(((s1 - s0) * 512 / 1048576))"; echo "moe_line: ${moe:-none}"
    echo "kernel: $(uname -r)"; echo "llama_bin: $COMPLETION"; echo "date: $(date -Is)"
  } > "$out/run_card.txt"
  [ -f "$RES/speed_runs.csv" ] || echo "run_id,arm,cap_mib,prompt_id,rep,trace,exit_code,tok_per_s,prompt_tok_per_s,major_faults,cached_before_mib,disk_read_mib,picked,picked_cached,changed,hinted_mib,cb_ms_per_tok,decode_read_mib_per_tok" > "$RES/speed_runs.csv"
  local picked pc ch hm cb
  picked=$(sed -n 's/.* picked \([0-9]*\) .*/\1/p' <<< "$moe"); pc=$(sed -n 's/.*picked_fully_cached \([0-9]*\).*/\1/p' <<< "$moe")
  ch=$(sed -n 's/.*changed_by_bias \([0-9]*\).*/\1/p' <<< "$moe"); hm=$(sed -n 's/.*hinted_mib \([0-9.]*\).*/\1/p' <<< "$moe")
  cb=$(sed -n 's/.*callback_ms_per_token \([0-9.]*\).*/\1/p' <<< "$moe")
  local drd
  drd=$(sed -n 's/.*decode_read_mib_per_token \([0-9.-]*\).*/\1/p' <<< "$moe")
  echo "$id,$arm,$cap,$pid,$rep,$trace,$rc,${tps:-NA},${ptps:-NA},${maj:-NA},$cached,$(((s1 - s0) * 512 / 1048576)),${picked:-},${pc:-},${ch:-},${hm:-},${cb:-},${drd:-}" >> "$RES/speed_runs.csv"
  printf '  %-6s cap %-5s %s r%s  tok/s=%-6s decode MiB/token=%-7s cached_before=%s MiB exit=%s\n' "$arm" "$cap" "$pid" "$rep" "${tps:-NA}" "${drd:-NA}" "$cached" "$rc"
  [ "$rc" = 0 ] || echo "  WARNING: exit $rc, see $out/stderr.txt"
}

speed_official() { # through record_run.sh: drop_caches + eBPF recorder, needs sudo
  local arm=$1 cap=$2 pid=$3 rep=$4
  env MODEL="$MOE_MODEL" EXPERIMENT=moe-streaming CAP_MIB="$cap" N_TOKENS="$N_TOKENS" TAG=official EXPERT_LOG=1 \
    PROMPT_TEXT="$(chat "${PROMPTS[$pid]}")" PROMPT_ID="$pid" EXTRA_ARGS="$(flags_of "$arm")" \
    "$repo/runner/record_run.sh" > "$DATA/.official_last.log" 2>&1 ||
    { tail -20 "$DATA/.official_last.log"; die "record_run.sh failed ($arm $cap $pid r$rep)"; }
  grep -E '^done:|tok_per_s' "$DATA/.official_last.log" | tail -2
}

ARMS_SPEED="${ARMS_SPEED:-S0 S H K KH KHB1 KHB2 KHB4 KHB8 HB4}"
speed_list() { # rep-major, arms interleaved so slow drift spreads over every arm
  for rep in 1 2 3; do for a in $ARMS_SPEED; do echo "speed $a 6144 p00 $rep"; done; done
  for pid in p01 p02; do for a in $ARMS_SPEED; do echo "speed $a 6144 $pid 1"; done; done
  for rep in 1 2; do for a in $ARMS_SPEED; do echo "speed $a 4096 p00 $rep"; done; done
  for a in S KHB4; do echo "trace $a 6144 p00 1"; done # router log on: kept out of the speed table
}

ref_one() { # pid: the unchanged model's answer, chat-formatted, padded to >= 1,100 tokens
  [ "$MOE_MODEL" = gemma4_26b ] || die "the quality phase is Gemma only (plan_qwen3_30b.md)"
  local pid=$1 out="$KLD_DIR/ref_$1"
  mkdir -p "$out"
  cold > /dev/null
  timeout 3600 systemd-run --user --scope --quiet -p MemoryMax=8192M -p MemorySwapMax=0 -- \
    taskset -c "$CPUS" "$COMPLETION" -m "$MODEL" -p "$(chat "${PROMPTS[$pid]}")" -n 900 -no-cnv -t 6 -tb 6 -c 2048 \
    --temp 0 --seed 1 --no-repack > "$out/answer_raw.txt" 2> "$out/stderr.txt" || die "reference $pid failed"
  python3 - "$out/answer_raw.txt" "$(chat "${PROMPTS[$pid]}")" "$out/text.txt" << 'PY'
import sys
raw, prompt, dst = sys.argv[1], sys.argv[2], sys.argv[3]
ans = open(raw, encoding="utf-8", errors="replace").read().split("<channel|>", 1)[-1]
text = prompt + ans
while len(text) < 9000:  # perplexity needs 2 x n_ctx tokens in the file; only the first chunk is scored
    text += "\n" + ans
open(dst, "w", encoding="utf-8").write(text)
print(f"  reference {dst}: answer {len(ans)} chars")
PY
  cp "$out/text.txt" "$here/ref_$pid.txt"
}

# teacher-forced, one token per step (-ub 1) so routing and the cache behave as in generation.
# Only the first chunk is scored: this llama.cpp build gives nonsense from the second chunk on for
# Gemma 4 (perplexity 1.06 on chunk 1, about 800 on chunk 2, smoke test 2026-12-14).
quality_one() { # arm cap pid
  local arm=$1 cap=$2 pid=$3 text="$KLD_DIR/ref_$3/text.txt" base="$KLD_DIR/base_$3.kld"
  local id out rc
  [ -f "$text" ] || die "no reference for $pid: run '$0 ref' first"
  id="$(date +%Y%m%d_%H%M%S)_${ID_PREFIX}_q_${arm}_cap${cap}_${pid}"
  out="$DATA/$id"
  mkdir -p "$out"
  local -a cmd=(taskset -c "$CPUS" "$PERPLEXITY" -m "$MODEL" -f "$text" -c 512 --chunks 1 -b 512 -ub 1
    -t 6 -tb 6 --no-repack --no-warmup)
  if [ "$arm" = base ]; then
    cmd+=(--kl-divergence-base "$base")
  else
    [ -f "$base" ] || die "no base logits for $pid"
    cmd+=(--kl-divergence-base "$base" --kl-divergence)
    read -r -a f <<< "$(flags_of "$arm")"
    cmd+=("${f[@]}")
  fi
  cold > /dev/null
  timeout 3600 systemd-run --user --scope --quiet -E PW_PARSE_SPECIAL=1 -p "MemoryMax=${cap}M" -p MemorySwapMax=0 -- \
    env PW_PARSE_SPECIAL=1 "${cmd[@]}" > "$out/output.txt" 2> "$out/stderr.txt"
  rc=$?
  [ -f "$RES/quality_runs.csv" ] || echo "run_id,arm,cap_mib,prompt_id,exit_code,ppl,mean_kld,kld_99,same_top_pct,changed,picked" > "$RES/quality_runs.csv"
  local ppl kld k99 top moe
  ppl=$(grep -oE '^\[1\][0-9.]+' "$out/output.txt" | sed 's/\[1\]//' | tail -1)
  [ -z "$ppl" ] && ppl=$(sed -n 's/^Mean PPL(Q) *: *\([0-9.]*\).*/\1/p' "$out/output.txt")
  kld=$(sed -n 's/^Mean *KLD: *\([0-9.]*\).*/\1/p' "$out/output.txt")
  k99=$(sed -n 's/^99.0% *KLD: *\([0-9.]*\).*/\1/p' "$out/output.txt")
  top=$(sed -n 's/^Same top p: *\([0-9.]*\).*/\1/p' "$out/output.txt")
  moe=$(grep -o 'moe: decode_tokens.*' "$out/stderr.txt" | tail -1)
  echo "$id,$arm,$cap,$pid,$rc,${ppl:-},${kld:-},${k99:-},${top:-},$(sed -n 's/.*changed_by_bias \([0-9]*\).*/\1/p' <<< "$moe"),$(sed -n 's/.* picked \([0-9]*\) .*/\1/p' <<< "$moe")" >> "$RES/quality_runs.csv"
  printf '  quality %-6s cap %-5s %s  ppl=%-8s KLD=%-9s top1=%s%% exit=%s\n' "$arm" "$cap" "$pid" "${ppl:-NA}" "${kld:-NA}" "${top:-NA}" "$rc"
}

quality_list() {
  for pid in p00 p01 p02; do
    echo "quality base 6144 $pid"
    for a in KH KHB0.5 KHB1 KHB2 KHB4 KHB8; do echo "quality $a 6144 $pid"; done
    for a in KHB2 KHB4; do echo "quality $a 4096 $pid"; done
  done
}

run_list() {
  local total n=0
  total=$(wc -l <<< "$1")
  while read -r phase arm cap pid rep; do
    [ -z "$phase" ] && continue
    n=$((n + 1))
    key="$phase $arm $cap $pid ${rep:-}"
    grep -qxF "$key" "$DONE" && continue
    checks
    echo "[$n/$total] $(date +%H:%M:%S) $key"
    case $phase in
      speed) if [ "${OFFICIAL:-0}" = 1 ]; then speed_official "$arm" "$cap" "$pid" "$rep"; else speed_one "$arm" "$cap" "$pid" "$rep"; fi ;;
      trace) speed_one "$arm" "$cap" "$pid" "$rep" 1 ;;
      quality) quality_one "$arm" "$cap" "$pid" ;;
    esac
    echo "$key" >> "$DONE"
  done <<< "$1"
}

case "${1:-}" in
  plan)
    speed_list | awk '{print}' | head -200
    quality_list
    echo "$(speed_list | wc -l) speed runs, 3 reference answers, $(quality_list | wc -l) quality runs"
    ;;
  speed) checks; run_list "$(speed_list)" ;;
  ref) checks; for p in p00 p01 p02; do grep -qxF "ref $p" "$DONE" || { echo "reference $p"; ref_one "$p" && echo "ref $p" >> "$DONE"; }; done ;;
  quality) checks; run_list "$(quality_list)" ;;
  all)
    checks
    run_list "$(speed_list)"
    for p in p00 p01 p02; do grep -qxF "ref $p" "$DONE" || { echo "reference $p"; ref_one "$p" && echo "ref $p" >> "$DONE"; }; done
    run_list "$(quality_list)"
    python3 "$here/summarize.py"
    ;;
  summary) python3 "$here/summarize.py" ;;
  one) # a single run for testing, not marked done: ./run_moe.sh one speed KHB4 6144 p00 9
    checks
    case $2 in speed) speed_one "$3" "$4" "$5" "$6" ;; trace) speed_one "$3" "$4" "$5" "$6" 1 ;; quality) quality_one "$3" "$4" "$5" ;; esac ;;
  *) sed -n '2,25p' "$0"; exit 2 ;;
esac
