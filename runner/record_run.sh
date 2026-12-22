#!/usr/bin/env bash
#
# record_run.sh - runs one model under a memory cap with the eBPF recorder
# attached, and saves per_token.csv (and page_reads.csv.gz with
# TRACE_PAGES=1) under experiments/<EXPERIMENT>/data/<run_id>/, alongside a run
# card and runs.csv row in the same format pilot_cap_sweep.sh uses.
#
# A separate script from pilot_cap_sweep.sh, not an addition to it, so it
# carries no risk to that already-depended-on script. Reuses its exact
# model-pid detection, read_mib watcher and run card and runs.csv shape,
# so a run from either script is directly comparable to the other.
#
# usage: MODEL=... EXPERIMENT=... CAP_MIB=... N_TOKENS=... ./runner/record_run.sh
#
# required env vars:
#   MODEL     short name from shared/model_paths.env (MODEL_<name>=...)
#   EXPERIMENT     which experiments/<EXPERIMENT>/data/ folder to write into
#   CAP_MIB   the memory cap in MiB (systemd MemoryMax), a real measured
#             number for this model, not a guess from file size
#   N_TOKENS  how many tokens to generate
#
# optional env vars:
#   TRACE_PAGES=1  also write the full page_reads.csv.gz trace. Off by
#                  default: see research-log.md 2026-10-23, about 2.25x
#                  slower decoding measured with it on.
#   LIVE_FLUSH=1   flush per_token.csv after every row, for a watcher
#                  tailing it live. Off by default.
#   PIN_LIST=...   path to an ordered pin list from controller/make_pin_list.py
#. Needs PIN_MIB too, otherwise ignored.
#   PIN_MIB=200    how far down PIN_LIST to lock, in MiB. Needs PIN_LIST too.
#   PIN_AHEAD_MIB=16  beyond PIN_MIB, keep this many more MiB really mlock()ed,
#                  sliding with real compute progress inside the model itself
#                  (controller/pin-mlock.patch). Needs PIN_MIB too.
#                  Replaces the external drop-behind watcher: mlock is
#                  a real guarantee against eviction, an external process can
#                  only ever hint (research-log.md, 2026-10-30).
#   GUP_DEVICE=1   use /dev/pinwheel-pin (pin_user_pages_fast, no FOLL_WRITE)
#                  instead of mlock()/munlock() for the PIN_AHEAD_MIB window:
#                  pins the real page without taking mm->mmap_lock (research-log.md,
#                  2026-11-01). Needs PIN_AHEAD_MIB too and the pinwheel-pin
#                  kernel module loaded, falls back to mlock() with a logged
#                  warning otherwise. Off by default.
#   EXPERT_LOG=1  also write experts.csv in the run folder: which experts the router
#                  picked for every token and layer (--log-experts, needs
#                  controller/expert-log.patch applied). MoE models only, read-only,
#                  never changes the output. Off by default.
#   PIN_TAG=K      a label added to the run id after the pin size, so two lists of the
#                  same size (the old order-of-use list and the one without the sparsely
#                  read tables) do not look alike. Default: none.
#   EXTRA_ARGS="..."  more llama.cpp flags, split on spaces (experiments/moe-streaming).
#   TAG=official   mark this run as a real result in runs.csv (default: dev)
#   ARM=S|P|D|G|A|V|H  one arm of the comparison (experiments/hardware-evaluation/plans/olmoe-arms.md).
#                  S stock. P static pin of BUDGET_MIB from other prompts' routing.
#                  D controller with plain pins. G controller with group-bound
#                  pins (the kernel valve). A is G plus --backoff. V is A with the
#                  valve counting pages (--valve-unit pages). H is the dense
#                  weights locked as in P (242 MiB) plus plain pins of BUDGET_MIB
#                  of experts chosen as in D. Turns on the expert
#                  log for EVERY arm, so all pay the same logging cost. D, G, A, V
#                  and H need the pinwheel-pin module loaded and /dev/pinwheel-pin
#                  readable and writable. Do not combine with PIN_LIST, PIN_MIB or
#                  PIN_AHEAD_MIB.
#   BUDGET_MIB=300 the pin budget of every arm but S.
#   PROBE=1        also run the unprivileged expert timing probe (controller/expert_timing_probe.c)
#                  next to the model, outside its cgroup, on core 15, and keep its timings in
#                  timing.csv. The security redo of scored against experts.csv by
#                  analysis/analyze_security.py. OLMoE only. Turns on the expert log.
#   NEIGHBOUR=1    also run an unrelated workload (runner/neighbour_reader.py reading
#                  NEIGHBOUR_FILE in a loop, default the Qwen3-4B model) in its own 1 GiB cgroup
#                  on core 13, and record the MiB/s it got. The neighbour test.
#
# file mode only (--no-repack, swap off). Needs sudo, for the same
# drop_caches call pilot_cap_sweep.sh uses and for the recorder itself.
# Expect one password prompt.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/shared/model_paths.env"
RECORDER_BIN="$REPO_DIR/recorder/target/debug/recorder"

print_required_help() {
  cat >&2 << 'EOF'
Missing required setting(s). Set these before the command, for example:

  MODEL=tinyllama EXPERIMENT=page-traces CAP_MIB=450 N_TOKENS=200 ./runner/record_run.sh

  MODEL     short name from shared/model_paths.env, e.g. tinyllama, qwen3, olmoe
  EXPERIMENT     which experiments/<EXPERIMENT>/data/ folder to write into, e.g. page-traces
  CAP_MIB   memory cap in MiB, a real measured number for this model
  N_TOKENS  how many tokens to generate

optional:
  TRACE_PAGES=1  also write page_reads.csv.gz (slower, see research-log.md)
  LIVE_FLUSH=1   flush per_token.csv per row, for a live watcher
  PIN_LIST=...   ordered pin list (needs PIN_MIB too)
  PIN_MIB=200    how far down PIN_LIST to lock, in MiB
  TAG=official   mark this run as a real result in runs.csv (default: dev)
EOF
}

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE" >&2
  echo "Copy shared/model_paths.example.env to shared/model_paths.env and fill it in." >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$ENV_FILE"
: "${LLAMA_BIN:?LLAMA_BIN is not set in $ENV_FILE}"

TRACE_PAGES="${TRACE_PAGES:-0}"
TAG="${TAG:-dev}"
ARM="${ARM:-}"
BUDGET_MIB="${BUDGET_MIB:-}"
PIN_DEV="${PIN_DEV:-/dev/pinwheel-pin}" # overridden only to dry-run this script
CTL_BIN="${CTL_BIN:-$REPO_DIR/controller/pinwheel_ctl}"
EXPERT_MAP="$REPO_DIR/experiments/page-traces/results/maps/expert_map_olmoe.csv"

if [ -z "${MODEL:-}" ] || [ -z "${EXPERIMENT:-}" ] || [ -z "${CAP_MIB:-}" ] || [ -z "${N_TOKENS:-}" ]; then
  print_required_help
  exit 1
fi
if ! [[ "$CAP_MIB" =~ ^[0-9]+$ ]] || [ "$CAP_MIB" -lt 1 ]; then
  echo "CAP_MIB must be a whole number of 1 or more, got: $CAP_MIB" >&2
  exit 1
fi
if ! [[ "$N_TOKENS" =~ ^[0-9]+$ ]] || [ "$N_TOKENS" -lt 1 ]; then
  echo "N_TOKENS must be a whole number of 1 or more, got: $N_TOKENS" >&2
  exit 1
fi

model_var="MODEL_${MODEL}"
MODEL_PATH="${!model_var:-}"
if [ -z "$MODEL_PATH" ]; then
  echo "No $model_var in $ENV_FILE" >&2
  echo "Add this line to $ENV_FILE :" >&2
  echo "  $model_var=/path/to/model.gguf" >&2
  exit 1
fi
if [ ! -f "$MODEL_PATH" ]; then
  echo "Model file not found: $MODEL_PATH" >&2
  exit 1
fi
if [ ! -x "$RECORDER_BIN" ]; then
  echo "Recorder binary not found: $RECORDER_BIN" >&2
  echo "Build it first: cd recorder && cargo build" >&2
  exit 1
fi

# ---- the arms: check everything BEFORE dropping caches or starting ----
if [ "${PROBE:-0}" = 1 ]; then
  [ "$MODEL" = olmoe ] || { echo "PROBE=1 only knows OLMoE's expert map, got MODEL=$MODEL" >&2; exit 1; }
  EXPERT_LOG=1
  PROBE_BIN="$REPO_DIR/controller/expert_timing_probe"
  if [ ! -x "$PROBE_BIN" ] || [ "$PROBE_BIN.c" -nt "$PROBE_BIN" ]; then
    gcc -O2 -Wall -o "$PROBE_BIN" "$PROBE_BIN.c" || exit 1
  fi
fi
NEIGHBOUR_FILE="${NEIGHBOUR_FILE:-$(dirname "$MODEL_PATH")/Qwen3-4B-Q4_K_M.gguf}"
if [ "${NEIGHBOUR:-0}" = 1 ] && [ ! -f "$NEIGHBOUR_FILE" ]; then
  echo "NEIGHBOUR=1 needs a file to read: $NEIGHBOUR_FILE not found" >&2; exit 1
fi
if [ -n "$ARM" ]; then
  case "$ARM" in S|P|D|G|A|V|H) ;; *) echo "ARM must be one of S P D G A V H, got: $ARM" >&2; exit 1 ;; esac
  if [ -n "${PIN_LIST:-}${PIN_MIB:-}${PIN_AHEAD_MIB:-}" ]; then
    echo "ARM= sets the pinning itself, do not also set PIN_LIST, PIN_MIB or PIN_AHEAD_MIB" >&2; exit 1
  fi
  if [ "$MODEL" != "olmoe" ]; then echo "ARM= only knows OLMoE's expert map, got MODEL=$MODEL" >&2; exit 1; fi
  EXPERT_LOG=1
  if [ "$ARM" != "S" ] && ! [[ "$BUDGET_MIB" =~ ^[0-9]+$ ]]; then echo "arm $ARM needs BUDGET_MIB" >&2; exit 1; fi
  [ "$ARM" = "S" ] && BUDGET_MIB=0
  if [ "$ARM" = "P" ] || [ "$ARM" = "H" ]; then
    # H locks the dense weights alone (241 MiB), BUDGET_MIB is then the experts' share
    PIN_MIB="$BUDGET_MIB"
    [ "$ARM" = "H" ] && PIN_MIB=242
    PIN_LIST="$REPO_DIR/controller/pin_list_olmoe_heldout${PIN_MIB}.csv"
    if [ ! -f "$PIN_LIST" ]; then
      python3 "$REPO_DIR/controller/make_heldout_pin_list.py" --budget-mib "$PIN_MIB" --out "$PIN_LIST" || exit 1
    fi
  fi
  case "$ARM" in
    D|G|A|V|H)
      if [ ! -r "$PIN_DEV" ] || [ ! -w "$PIN_DEV" ]; then
        echo "$PIN_DEV is missing or not accessible: load the module and chmod it first" >&2; exit 1
      fi
      if [ -f "$CTL_BIN.c" ] && { [ ! -x "$CTL_BIN" ] || [ "$CTL_BIN.c" -nt "$CTL_BIN" ]; }; then
        gcc -O2 -Wall -o "$CTL_BIN" "$CTL_BIN.c" || exit 1
      fi
      ;;
  esac
fi

# Same prompt as pilot_cap_sweep.sh (shared/prompts.csv p00). A different
# prompt means a different OLMoE expert routing, so results from this
# script would not be comparable to the rest of the project's runs.
# PROMPT_TEXT and PROMPT_ID (default p00, below) only for the prompt robustness test (runner/sweep_lock_fraction.sh)
PROMPT="${PROMPT_TEXT:-Write a detailed history of the printing press and its effects on European society.}"

MODEL_NAME="$(basename "$MODEL_PATH")"
DATA_DIR="$REPO_DIR/experiments/$EXPERIMENT/data"
RESULTS_DIR="$REPO_DIR/experiments/$EXPERIMENT/results"
RUNS_CSV="$RESULTS_DIR/runs.csv"
mkdir -p "$DATA_DIR" "$RESULTS_DIR"
if [ ! -f "$RUNS_CSV" ]; then
  echo "run_id,tag,mode,cap,cap_mib,tok_per_s,major_faults,exit_code,read_mib,n_tokens,nice,stress,pin_mib" > "$RUNS_CSV"
fi

# Same pin_suffix convention as pilot_cap_sweep.sh, so a run from either
# script sorts and compares the same way.
pin_suffix=""
if [ -n "${PIN_LIST:-}" ] && [ -n "${PIN_MIB:-}" ]; then
  pin_suffix="_pin${PIN_MIB}mib${PIN_TAG:+_$PIN_TAG}"
fi

# rep auto-increments so re-running the same model+cap+pin never overwrites
# or silently mislabels an existing run, unlike the old hardcoded _r1.
# find, not a bare glob test, so zero or more than one existing match
# are both handled the same way (count, don't rely on glob semantics).
[ -n "$ARM" ] && pin_suffix="_arm${ARM}${BUDGET_MIB}"
# RUN_SUFFIX: a label for arms that are not a pin list (experiments/bounded-cache: bc320)
pin_suffix="${pin_suffix}${RUN_SUFFIX:+_$RUN_SUFFIX}"
rep=1
while [ -n "$(find "$DATA_DIR" -maxdepth 1 -type d \
    -name "*_${MODEL_NAME}_cap${CAP_MIB}mib_file${pin_suffix}_r${rep}" 2>/dev/null)" ]; do
  rep=$((rep + 1))
done

DATE_STR="$(date +%Y%m%d_%H%M%S)"
RUN_ID="${DATE_STR}_${MODEL_NAME}_cap${CAP_MIB}mib_file${pin_suffix}_r${rep}"
OUT_DIR="$DATA_DIR/$RUN_ID"
mkdir -p "$OUT_DIR"

echo "run_id: $RUN_ID"
echo "writing to: $OUT_DIR"

echo "dropping page cache (needs sudo)..."
sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'

# A model file that is still partly cached makes a run look faster than it is
# (the probe runs started with 2.2 to 3.3 GB cached). Measured, recorded,
# and for the arms refused.
cached_before_mib="NA"
if command -v fincore > /dev/null; then
  cached_bytes="$(fincore --bytes --noheadings --output RES "$MODEL_PATH" | tr -d ' ')"
  cached_before_mib=$(( ${cached_bytes:-0} / 1048576 ))
fi
if [ -n "$ARM" ] && { [ "$cached_before_mib" = "NA" ] || [ "$cached_before_mib" -gt 64 ]; }; then
  echo "model file not cold (${cached_before_mib} MiB cached): close whatever uses it and rerun" >&2
  rmdir "$OUT_DIR"
  exit 1
fi

trace_flag=()
if [ "$TRACE_PAGES" = "1" ]; then
  trace_flag=(--trace-pages)
fi

# LIVE_FLUSH=1 flushes per_token.csv after every row instead of leaving it
# to BufWriter's own buffering (every ~160 rows in practice). Off by
# default: an extra flush() per token is cheap but no official run's speed
# number should depend on it. Needed by anything tailing per_token.csv
# live, such as controller/dropbehind_watcher.c (see research-log.md, ).
LIVE_FLUSH="${LIVE_FLUSH:-0}"
live_flush_flag=()
if [ "$LIVE_FLUSH" = "1" ]; then
  live_flush_flag=(--live-flush)
fi

TIME_FILE="$OUT_DIR/time.txt"
MODEL_OUT_FILE="$OUT_DIR/output.txt"
IO_SNAPSHOT="$OUT_DIR/.io_snapshot"
RECORDER_LOG="$OUT_DIR/.recorder_log"

echo "starting model under a ${CAP_MIB} MiB cap..."
# /usr/bin/time -v gives major_faults for runs.csv, matching
# pilot_cap_sweep.sh. Its only child is the real model process
# (systemd-run/taskset exec into it directly, no extra fork), which is
# how pilot_cap_sweep.sh finds the real pid too, more precise than
# matching by process name.
model_cmd=("$LLAMA_BIN" -m "$MODEL_PATH" -p "$PROMPT" \
  -n "$N_TOKENS" --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1 --no-repack)
if [ -n "${PIN_LIST:-}" ] && [ -n "${PIN_MIB:-}" ]; then
  model_cmd+=(--pin-list "$PIN_LIST" --pin-mib "$PIN_MIB")
  if [ -n "${PIN_AHEAD_MIB:-}" ]; then
    # A sliding window past pin_mib, really mlock()ed inside the model
    # itself as it runs, not an external watcher's advisory hint.
    model_cmd+=(--pin-ahead-mib "$PIN_AHEAD_MIB")
    if [ "${GUP_DEVICE:-0}" = "1" ]; then
      # The watcher study extension: /dev/pinwheel-pin (pin_user_pages_fast, no
      # FOLL_WRITE) instead of mlock()/munlock() for this window, avoiding
      # mm->mmap_lock. Needs the pinwheel-pin kernel module loaded.
      model_cmd+=(--pin-gup-device)
    fi
  fi
fi

if [ "${EXPERT_LOG:-0}" = "1" ]; then
  model_cmd+=(--log-experts "$OUT_DIR/experts.csv")
fi

# EXTRA_ARGS: more llama.cpp flags, split on spaces (the MoE study's --moe-map/--moe-hint/--moe-bias)
if [ -n "${EXTRA_ARGS:-}" ]; then
  read -r -a extra_args <<< "$EXTRA_ARGS"
  model_cmd+=("${extra_args[@]}")
fi

scoped_cmd=(taskset -c 0,2,4,6,8,10 "${model_cmd[@]}")
CTL_PIDFILE="$OUT_DIR/.ctl_pid"
case "$ARM" in
  D|G|A|V|H)
    mode=group
    case "$ARM" in D|H) mode=plain ;; esac
    ctl_cmd=("$CTL_BIN" --model "$MODEL_PATH" --map "$EXPERT_MAP" --routing "$OUT_DIR/experts.csv"
      --mode "$mode" --budget-mib "$BUDGET_MIB" --dev "$PIN_DEV" --idle-exit-s 30
      --stats "$OUT_DIR/ctl_stats.csv" --events "$OUT_DIR/ctl_events.csv" --summary "$OUT_DIR/ctl_summary.txt")
    [ "$ARM" = "A" ] && ctl_cmd+=(--backoff)
    [ "$ARM" = "V" ] && ctl_cmd+=(--backoff --valve-unit pages)
    scoped_cmd=("$SCRIPT_DIR/with_controller.sh" "$CTL_PIDFILE" "$OUT_DIR/ctl.log" "${ctl_cmd[@]}" -- "${scoped_cmd[@]}")
    ;;
esac
[ -n "$ARM" ] && echo "pinwheel-run $RUN_ID" | sudo tee /dev/kmsg > /dev/null

/usr/bin/time -v -o "$TIME_FILE" \
  systemd-run --user --scope --quiet -p "MemoryMax=${CAP_MIB}M" -p "MemorySwapMax=0" -- \
  "${scoped_cmd[@]}" \
  > "$MODEL_OUT_FILE" 2>&1 &
TIME_PID=$!

MODEL_PID=""
for _ in $(seq 1 100); do
  MODEL_PID="$(awk '{print $1}' "/proc/$TIME_PID/task/$TIME_PID/children" 2>/dev/null)"
  [ -n "$MODEL_PID" ] && break
  if ! kill -0 "$TIME_PID" 2>/dev/null; then
    echo "model exited before starting properly, check $MODEL_OUT_FILE" >&2
    exit 1
  fi
  sleep 0.1
done
if [ -z "$MODEL_PID" ]; then
  echo "could not find the model process after 10s" >&2
  exit 1
fi
echo "model pid: $MODEL_PID"

# Wait until the model file is actually mapped: the recorder resolves
# --pid and --model-file from /proc/<pid>/maps, which only has the entry
# once mmap has happened. mmap itself happens almost immediately (file
# mode is lazy, mmap does not read the file), so this is not expected to
# be the main source of any gap between process start and the recorder
# being attached. mapped_at_ns/attached_at_ns below measure the rest of
# that gap directly instead of assuming it away.
echo "waiting for the model file to be mapped..."
mapped=0
for _ in $(seq 1 200); do
  if ! kill -0 "$MODEL_PID" 2>/dev/null; then
    echo "model process exited before mapping the file, check $MODEL_OUT_FILE" >&2
    exit 1
  fi
  if grep -q "$MODEL_NAME\$" "/proc/$MODEL_PID/maps" 2>/dev/null; then
    mapped=1
    break
  fi
  sleep 0.1
done
if [ "$mapped" != "1" ]; then
  echo "model file never appeared in /proc/$MODEL_PID/maps after 20s" >&2
  exit 1
fi
mapped_at_ns="$(date +%s%N)"

# Is the controller really in the model's cgroup? Read, not assumed.
ctl_colocated="NA"
CTL_PID=""
case "$ARM" in
  D|G|A|V|H)
    CTL_PID="$(cat "$CTL_PIDFILE" 2>/dev/null)"
    if [ -n "$CTL_PID" ] && [ "$(cat "/proc/$CTL_PID/cgroup" 2>/dev/null)" = "$(cat "/proc/$MODEL_PID/cgroup")" ]; then
      ctl_colocated="yes"
    else
      ctl_colocated="no"
      echo "WARNING: the controller is not running in the model's cgroup, this run does not count" >&2
    fi
    ;;
esac

PROBE_PID=""
if [ "${PROBE:-0}" = 1 ]; then
  # an ordinary process of the same user, outside the model's cgroup, on a core of its own
  taskset -c 15 "$PROBE_BIN" --map "$EXPERT_MAP" --file "$MODEL_PATH" --model-pid "$MODEL_PID" \
    --round-pause-us 200000 --out "$OUT_DIR/timing.csv" > "$OUT_DIR/probe.log" 2>&1 &
  PROBE_PID=$!
fi
NB_PID=""
if [ "${NEIGHBOUR:-0}" = 1 ]; then
  systemd-run --user --scope --quiet -p "MemoryMax=1024M" -p "MemorySwapMax=0" -- \
    taskset -c 13 python3 "$SCRIPT_DIR/neighbour_reader.py" "$NEIGHBOUR_FILE" > "$OUT_DIR/neighbour.txt" 2>&1 &
  NB_PID=$!
fi

# Pinned to core 12, on a physical core (6, cores 12-13) the model never
# touches: the model's own taskset above uses logical cores 0,2,4,6,8,10,
# one from each of physical cores 0-5 (lscpu -e confirms the pairing:
# 0/1, 2/3, 4/5, 6/7, 8/9, 10/11, 12/13, 14/15), leaving physical cores
# 6 and 7 free. Without this, the recorder's userspace process could
# land on the same physical core as the model via the scheduler, which
# would make the tool compete for the resource it is trying to measure.
echo "starting the recorder (needs sudo)..."
sudo taskset -c 12 "$RECORDER_BIN" --pid "$MODEL_PID" --model-file "$MODEL_PATH" \
  --out-dir "$OUT_DIR" --run-id "$RUN_ID" "${trace_flag[@]}" "${live_flush_flag[@]}" \
  > "$RECORDER_LOG" 2>&1 &
RECORDER_PID=$!

# How long from "file is mapped" to "every probe is actually attached
# and live" (the recorder's own first print after that work is done).
# Real page reads in this window happen before the recorder can see
# them. Printed for the record, not treated as negligible.
attached_at_ns=""
for _ in $(seq 1 100); do
  if grep -q "Recording tgid" "$RECORDER_LOG" 2>/dev/null; then
    attached_at_ns="$(date +%s%N)"
    break
  fi
  if ! kill -0 "$RECORDER_PID" 2>/dev/null; then
    echo "recorder exited before attaching, check $RECORDER_LOG" >&2
    exit 1
  fi
  sleep 0.02
done
if [ -n "$attached_at_ns" ]; then
  echo "attach gap: $(( (attached_at_ns - mapped_at_ns) / 1000000 )) ms (file mapped to all probes attached)"
else
  echo "could not confirm the recorder attached within 2s, continuing anyway" >&2
fi

# read_mib: /proc/<pid>/io disappears the instant the process exits, so
# it is polled and snapshotted rather than read once at the end. Same
# approach as pilot_cap_sweep.sh.
# The scope's memory.peak and oom_kill vanish with it too, so they are snapshotted the same way.
MODEL_CG="/sys/fs/cgroup$(sed -n 's/^0:://p' "/proc/$MODEL_PID/cgroup" 2>/dev/null)"
(
  while [ -r "/proc/$MODEL_PID/io" ]; do
    cat "/proc/$MODEL_PID/io" > "$IO_SNAPSHOT" 2>/dev/null
    cat "$MODEL_CG/memory.peak" > "$OUT_DIR/.peak_snapshot" 2>/dev/null
    grep '^oom_kill ' "$MODEL_CG/memory.events" > "$OUT_DIR/.oom_snapshot" 2>/dev/null
    sleep 0.2
  done
) &
WATCHER_PID=$!

wait "$TIME_PID"
exit_code=$?
wait "$WATCHER_PID" 2>/dev/null
echo "model finished"
if [ -n "$PROBE_PID" ]; then wait "$PROBE_PID" 2>/dev/null; fi
if [ -n "$NB_PID" ]; then
  # the scope's only process is the reader, SIGTERM makes it print its totals
  pkill -TERM -f "neighbour_reader.py $NEIGHBOUR_FILE" 2>/dev/null
  wait "$NB_PID" 2>/dev/null
fi

# The controller is not our child: ask it to stop and wait until it is gone, so
# its summary is written and its pins are released before the next run.
if [ -n "$CTL_PID" ]; then
  kill -TERM "$CTL_PID" 2>/dev/null
  for _ in $(seq 1 300); do
    kill -0 "$CTL_PID" 2>/dev/null || break
    sleep 0.1
  done
  rm -f "$CTL_PIDFILE"
  [ -f "$OUT_DIR/ctl_summary.txt" ] || echo "WARNING: no controller summary, check $OUT_DIR/ctl.log" >&2
fi
# The kernel's own ring buffer is small and a group-bound arm writes thousands of
# "released group" lines (5,346 in the first hardware run), which pushed the run's
# marker out of it. The system journal keeps them all, so read that, and fall back
# to dmesg. The release lines are counted, not kept: the controller's own events file
# has every release, and this file is for anything unexpected (OOM kills, warnings).
kernel_log_marker="lost"
kernel_log_releases="NA"
if [ -n "$ARM" ]; then
  klog="$(journalctl -k -b --no-pager 2> /dev/null || sudo dmesg)"
  after_marker="$(printf '%s\n' "$klog" | sed -n "/pinwheel-run $RUN_ID/,\$p")"
  if [ -n "$after_marker" ]; then
    kernel_log_marker="found"
    kernel_log_releases="$(printf '%s\n' "$after_marker" | grep -c "released group" || true)"
  fi
  printf '%s\n' "$after_marker" | grep -i "pinwheel\|out of memory\|oom\|BUG:\|WARNING:" | grep -v "released group" > "$OUT_DIR/kernel_log.txt" || true
fi

# No signal needs to be sent to stop the recorder: it notices on its own
# once tgid $MODEL_PID is gone and exits cleanly after a final drain.
wait "$RECORDER_PID"
echo "recorder finished"

# The recorder runs under sudo, so it creates run_card.txt owned by
# root. Reclaim it before appending as the normal user, or the next
# step fails with Permission denied (confirmed: it did, on the first
# run after this script started writing a combined run card).
sudo chown "$(id -un):$(id -gn)" "$OUT_DIR/run_card.txt"

read_mib="NA"
if [ -f "$IO_SNAPSHOT" ]; then
  read_bytes="$(grep '^read_bytes:' "$IO_SNAPSHOT" | awk '{print $2}')"
  [ -n "$read_bytes" ] && read_mib=$(( read_bytes / 1024 / 1024 ))
  rm -f "$IO_SNAPSHOT"
fi

tok_per_s="$(grep 'tokens per second' "$MODEL_OUT_FILE" \
  | grep -v 'prompt eval time' \
  | tail -1 \
  | grep -oE '[0-9]+\.[0-9]+ tokens per second' \
  | awk '{print $1}')"
[ -z "$tok_per_s" ] && tok_per_s="NA"

major_faults="$(grep 'Major (requiring I/O) page faults' "$TIME_FILE" \
  | awk -F: '{print $2}' | tr -d ' ')"
[ -z "$major_faults" ] && major_faults="NA"

# Appended, not overwritten: the recorder already wrote its own fields
# (format_version, recorder commit, t0_ns, etc., docs/data-format.md
# section 5) into run_card.txt while it was running, so this adds the
# sweep-style fields alongside them rather than replacing the file.
{
  echo "machine: $(hostname)"
  echo "kernel: $(uname -r)"
  echo "llama.cpp version: $("$LLAMA_BIN" --version 2>&1 | head -1)"
  echo "model: $MODEL_PATH"
  echo "mode: file"
  echo "cap_mib: $CAP_MIB"
  echo "prompt: $PROMPT"
  echo "prompt_id: ${PROMPT_ID:-p00}"
  echo "exit_code: $exit_code"
  echo "read_mib: $read_mib"
  echo "n_tokens: $N_TOKENS"
  echo "tok_per_s: $tok_per_s"
  echo "major_faults: $major_faults"
  if [ -s "$OUT_DIR/.peak_snapshot" ]; then echo "memory_peak_mib: $(( $(cat "$OUT_DIR/.peak_snapshot") / 1048576 ))"; fi
  if [ -s "$OUT_DIR/.oom_snapshot" ]; then echo "oom_kill: $(awk '{print $2}' "$OUT_DIR/.oom_snapshot")"; fi
  echo "run_suffix: ${RUN_SUFFIX:-none}"
  echo "extra_args: ${EXTRA_ARGS:-none}"
  echo "mglru_enabled: $(cat /sys/kernel/mm/lru_gen/enabled 2>/dev/null || echo unavailable)"
  echo "pin_mib: ${PIN_MIB:-none}"
  echo "pin_list: ${PIN_LIST:-none}"
  echo "pin_ahead_mib: ${PIN_AHEAD_MIB:-none}"
  echo "gup_device: ${GUP_DEVICE:-0}"
  echo "expert_log: ${EXPERT_LOG:-0}"
  echo "arm: ${ARM:-none}"
  echo "budget_mib: ${BUDGET_MIB:-none}"
  echo "model_file_cached_before_mib: $cached_before_mib"
  echo "controller_cgroup_colocated: $ctl_colocated"
  echo "probe: ${PROBE:-0}"
  if [ -f "$OUT_DIR/timing.csv" ]; then echo "probe_timed_reads: $(($(wc -l < "$OUT_DIR/timing.csv") - 1))"; fi
  echo "neighbour: ${NEIGHBOUR:-0}"
  if [ -f "$OUT_DIR/neighbour.txt" ]; then sed 's/ /\n/; s/=/: /g' "$OUT_DIR/neighbour.txt"; fi
  echo "kernel_log_marker: $kernel_log_marker"
  echo "kernel_log_release_lines: $kernel_log_releases"
  if [ -f "$OUT_DIR/ctl_summary.txt" ]; then sed 's/^/controller_/' "$OUT_DIR/ctl_summary.txt"; fi
} >> "$OUT_DIR/run_card.txt"

echo "$RUN_ID,$TAG,file,${CAP_MIB}mib,$CAP_MIB,$tok_per_s,$major_faults,$exit_code,$read_mib,$N_TOKENS,0,0,${PIN_MIB:-${BUDGET_MIB:-0}}" >> "$RUNS_CSV"

echo ""
echo "done: $OUT_DIR"
cat "$OUT_DIR/run_card.txt"
