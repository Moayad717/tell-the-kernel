#!/usr/bin/env bash
#
# pilot_cap_sweep.sh - memory cap sweep, works for any model
#
# runs llama-completion under different memory caps and logs tok/s
#
# usage: MODEL=... EXPERIMENT=... N_TOKENS=... ./pilot_cap_sweep.sh <mode> <reps> <cap> [<cap> ...]
#   mode = file     -> --no-repack, swap off
#   mode = default  -> repack on, swap on
#   reps = how many times per cap
#   cap  = none, or a percent of the model size (+68 MiB margin)
#
# example:
#   MODEL=tinyllama EXPERIMENT=pilot-cap-sweep N_TOKENS=200 ./pilot_cap_sweep.sh file 3 none 100 80 60 40
#
# required env vars (the script stops and prints this same message if any is missing):
#   MODEL     any short name, e.g. tinyllama or qwen3 - the script looks for
#             a line MODEL_<name>=/path/to/model.gguf in shared/model_paths.env.
#             new model = one new line there, never a script edit.
#   EXPERIMENT     which experiments/<EXPERIMENT>/ folder to read and write, e.g. pilot-cap-sweep or cliff-and-amplification
#   N_TOKENS  how many words to generate, used for -n, e.g. 200 or 16
#
# also required: pick exactly one way to set the cap base, file size alone
# isn't reliable across models so this has to be explicit:
#   AUTO_PEAK=1    the script measures the real peak memory itself, the first
#                  time you use a given MODEL+mode (one short uncapped probe,
#                  /usr/bin/time -v), and saves it to
#                  experiments/<EXPERIMENT>/results/peak_mib_<MODEL>_<mode>.txt. Every
#                  run after that just reads the saved number.
#   PEAK_MIB=5004  or set this instead: use exactly this many MiB, no
#                  measuring. Wins over AUTO_PEAK if both are set.
#
# optional env vars:
#   DRY_RUN=1      just print the commands, run nothing (default 0)
#   DROP_CACHES=1  clear page cache before each run, needs sudo (default 1)
#   TAG=official   mark this batch as real results (default: dev)
#   STRESS=1       run stress-ng (16 CPU workers, not pinned away from the
#                  model's cores) for the duration of each run, killed right
#                  after even if the run fails (default: 0, off)
#   NICE=-20       run the model through `nice -n <value>`. A negative value
#                  needs the user's nice limit raised first (one time, needs
#                  sudo, see docs). (default: unset, normal priority)
#   PIN_LIST=...   path to an ordered pin list from controller/make_pin_list.py
#. Needs PIN_MIB too, otherwise ignored. The binary
#                  needs cap_ipc_lock to mlock without running as root:
#                  sudo setcap cap_ipc_lock=+ep "$LLAMA_BIN" (default: unset)
#   PIN_MIB=200    how far down PIN_LIST to lock, in MiB. Needs PIN_LIST too.
#                  (default: unset, pinning off)
#
# output:
#   experiments/<EXPERIMENT>/data/<run_id>/  run_card.txt, output.txt, time.txt
#   experiments/<EXPERIMENT>/results/runs.csv (read_mib = disk reads, via /proc/pid/io -
#   tried systemd IOAccounting first but this machine doesn't have the io
#   cgroup controller delegated to user scopes)

set -uo pipefail
# no -e: if one run dies (OOM etc) keep going, don't kill the whole sweep

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/shared/model_paths.env"

print_required_help() {
  cat >&2 << 'EOF'
Missing required setting(s). Set these before the command, for example:

  MODEL=tinyllama EXPERIMENT=pilot-cap-sweep N_TOKENS=200 AUTO_PEAK=1 ./runner/pilot_cap_sweep.sh file 3 none 100 80 60 40

  MODEL     any short name set up in shared/model_paths.env, e.g. tinyllama or qwen3
  EXPERIMENT     which experiments/<EXPERIMENT>/ folder to use, e.g. pilot-cap-sweep or cliff-and-amplification
  N_TOKENS  how many words to generate, e.g. 200 or 16

  and exactly one of:
  AUTO_PEAK=1      let the script measure the real memory cap base itself
  PEAK_MIB=<MiB>   or give it the exact number yourself
EOF
}

# load my machine-specific paths (not committed)
if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE" >&2
  echo "Copy shared/model_paths.example.env to shared/model_paths.env and fill it in." >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$ENV_FILE"

: "${LLAMA_BIN:?LLAMA_BIN is not set in $ENV_FILE}"
: "${LLAMA_CPP_DIR:?LLAMA_CPP_DIR is not set in $ENV_FILE}"

DRY_RUN="${DRY_RUN:-0}"
DROP_CACHES="${DROP_CACHES:-1}"
TAG="${TAG:-dev}"
AUTO_PEAK="${AUTO_PEAK:-0}"
STRESS="${STRESS:-0}"
NICE="${NICE:-}"

if [ -n "$NICE" ] && ! [[ "$NICE" =~ ^-?[0-9]+$ ]]; then
  echo "NICE must be a whole number from -20 to 19, got: $NICE" >&2
  exit 1
fi

if [ -z "${MODEL:-}" ] || [ -z "${EXPERIMENT:-}" ] || [ -z "${N_TOKENS:-}" ]; then
  print_required_help
  exit 1
fi

# need one or the other, not falling back to anything on its own
if [ -z "${PEAK_MIB:-}" ] && [ "$AUTO_PEAK" != "1" ]; then
  print_required_help
  exit 1
fi

if ! [[ "$N_TOKENS" =~ ^[0-9]+$ ]] || [ "$N_TOKENS" -lt 1 ]; then
  echo "N_TOKENS must be a whole number of 1 or more, got: $N_TOKENS" >&2
  exit 1
fi

# MODEL=foo looks for a variable called MODEL_foo in shared/model_paths.env.
# adding a new model is just one new line in that file - never a script edit.
model_var="MODEL_${MODEL}"
MODEL_PATH="${!model_var:-}"
if [ -z "$MODEL_PATH" ]; then
  echo "No path set for MODEL=$MODEL." >&2
  echo "Add this line to $ENV_FILE :" >&2
  echo "  ${model_var}=/full/path/to/the/model.gguf" >&2
  exit 1
fi

# parse + validate args
if [ "$#" -lt 3 ]; then
  echo "Usage: $0 <mode: file|default> <reps> <cap> [<cap> ...]" >&2
  echo "Example: $0 file 3 none 100 80 60 40" >&2
  exit 1
fi

MODE="$1"; shift
REPS="$1"; shift
CAPS=("$@")

if [ "$MODE" != "file" ] && [ "$MODE" != "default" ]; then
  echo "mode must be 'file' or 'default', got: $MODE" >&2
  exit 1
fi

if ! [[ "$REPS" =~ ^[0-9]+$ ]] || [ "$REPS" -lt 1 ]; then
  echo "reps must be a whole number of 1 or more, got: $REPS" >&2
  exit 1
fi

if [ ! -f "$MODEL_PATH" ]; then
  echo "Model file not found: $MODEL_PATH" >&2
  exit 1
fi

if [ ! -x "$LLAMA_BIN" ]; then
  echo "llama-completion binary not found or not executable: $LLAMA_BIN" >&2
  exit 1
fi

# fixed stuff about every run in this sweep
PROMPT="Write a detailed history of the printing press and its effects on European society."
MODEL_NAME="$(basename "$MODEL_PATH")"

DATA_DIR="$REPO_DIR/experiments/$EXPERIMENT/data"
RESULTS_DIR="$REPO_DIR/experiments/$EXPERIMENT/results"
RUNS_CSV="$RESULTS_DIR/runs.csv"
LOCK_FILE="$RESULTS_DIR/.runs.lock"

# skip touching disk on a dry run - no folders, no csv, nothing
if [ "$DRY_RUN" != "1" ]; then
  mkdir -p "$DATA_DIR" "$RESULTS_DIR"
  if [ ! -f "$RUNS_CSV" ]; then
    echo "run_id,tag,mode,cap,cap_mib,tok_per_s,major_faults,exit_code,read_mib,n_tokens,nice,stress" > "$RUNS_CSV"
  fi
fi

if [ -n "${PEAK_MIB:-}" ] && ! [[ "$PEAK_MIB" =~ ^[0-9]+$ ]]; then
  echo "PEAK_MIB must be a whole number of MiB, got: $PEAK_MIB" >&2
  exit 1
fi

# runs one short uncapped probe to measure real peak memory and saves it -
# only called when there's genuinely no saved number yet (see below)
measure_peak_mib() {
  local cache_file="$1"

  echo "      no saved peak for $MODEL/$MODE yet, measuring it now (one short uncapped run)..." >&2

  local probe_cmd=(taskset -c 0,2,4,6,8,10 "$LLAMA_BIN"
    -m "$MODEL_PATH" -p "$PROMPT" -n 20 --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1)
  if [ "$MODE" = "file" ]; then
    probe_cmd+=("--no-repack")
  fi

  local probe_time_file
  probe_time_file="$(mktemp)"
  /usr/bin/time -v -o "$probe_time_file" "${probe_cmd[@]}" > /dev/null 2>&1

  local peak_kb
  peak_kb="$(grep 'Maximum resident set size' "$probe_time_file" | awk -F: '{print $2}' | tr -d ' ')"
  rm -f "$probe_time_file"

  if [ -z "$peak_kb" ]; then
    echo "!! could not measure peak memory (the probe run didn't report a size)" >&2
    echo "Nothing was cached. Check the model/binary work at all, then try again." >&2
    exit 1
  fi

  local peak_mib=$(( peak_kb / 1024 ))
  echo "$peak_mib" > "$cache_file"
  echo "      measured peak: ${peak_mib} MiB (saved to $cache_file, won't re-measure next time)" >&2
  echo "$peak_mib"
}

# either an exact number (PEAK_MIB), or the saved measurement for this
# MODEL+mode, measuring it right now if there's nothing saved yet
if [ -n "${PEAK_MIB:-}" ]; then
  CAP_BASE_MIB="$PEAK_MIB"
else
  peak_cache_file="$RESULTS_DIR/peak_mib_${MODEL}_${MODE}.txt"
  if [ -f "$peak_cache_file" ]; then
    CAP_BASE_MIB="$(cat "$peak_cache_file")"
  elif [ "$DRY_RUN" = "1" ]; then
    echo "No saved peak for $MODEL/$MODE yet, and DRY_RUN can't measure it." >&2
    echo "Run once without DRY_RUN first (AUTO_PEAK=1 still set) to establish it." >&2
    exit 1
  else
    CAP_BASE_MIB="$(measure_peak_mib "$peak_cache_file")"
  fi
fi

# cap % -> MiB: percent * base / 100 + 68
cap_to_mib() {
  local cap="$1"
  if [ "$cap" = "none" ]; then
    echo ""
    return
  fi
  echo $(( cap * CAP_BASE_MIB / 100 + 68 ))
}

STRESS_CMD="stress-ng --cpu 16 --cpu-method all --quiet"
stress_pid=""

# starts stress-ng in the background, not pinned anywhere, so it competes
# for every core including the model's own 0,2,4,6,8,10
start_stress() {
  [ "$STRESS" != "1" ] && return
  $STRESS_CMD &
  stress_pid=$!
}

# kills stress-ng by name (not by process group - this shell has no job
# control, so a "-$pid" group kill silently does nothing and can hang a
# later "wait" forever), then a forced follow-up, then prints what pgrep
# still sees so a stray process can't go unnoticed
stop_stress() {
  [ "$STRESS" != "1" ] && return
  [ -n "$stress_pid" ] && kill "$stress_pid" 2>/dev/null
  pkill -u "$(whoami)" -x stress-ng 2>/dev/null
  sleep 0.5
  pkill -9 -u "$(whoami)" -x stress-ng 2>/dev/null
  sleep 0.2
  stress_pid=""
  local leftover
  leftover="$(pgrep -u "$(whoami)" -x stress-ng)"
  if [ -n "$leftover" ]; then
    echo "      !! stress-ng still running after cleanup, pid(s): $leftover" >&2
  else
    echo "      stress-ng stopped, nothing left running"
  fi
}

# one model run, one cap, one rep
run_one() {
  local cap="$1" rep="$2"
  local cap_mib swap_prop repack_flag
  cap_mib="$(cap_to_mib "$cap")"

  if [ "$MODE" = "file" ]; then
    repack_flag="--no-repack"
    swap_prop="0"
  else
    repack_flag=""
    swap_prop="infinity"
  fi

  local pin_suffix=""
  if [ -n "${PIN_LIST:-}" ] && [ -n "${PIN_MIB:-}" ]; then
    pin_suffix="_pin${PIN_MIB}mib"
  fi

  local date_str run_id run_dir
  date_str="$(date +%Y%m%d_%H%M%S)"
  run_id="${date_str}_${MODEL_NAME}_cap${cap}_${MODE}${pin_suffix}_r${rep}"
  run_dir="$DATA_DIR/$run_id"

  # array, not one long string - the prompt has spaces in it
  local model_cmd=(taskset -c 0,2,4,6,8,10 "$LLAMA_BIN"
    -m "$MODEL_PATH" -p "$PROMPT"
    -n "$N_TOKENS" --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1)
  if [ -n "$repack_flag" ]; then
    model_cmd+=("$repack_flag")
  fi
  if [ -n "$pin_suffix" ]; then
    model_cmd+=(--pin-list "$PIN_LIST" --pin-mib "$PIN_MIB")
  fi

  # wrap with systemd-run only if there's a cap
  # --user = no sudo needed, --scope = run it now and give me the real exit code
  local full_cmd=()
  if [ -n "$cap_mib" ]; then
    full_cmd=(systemd-run --user --scope --quiet
      -p "MemoryMax=${cap_mib}M" -p "MemorySwapMax=${swap_prop}"
      --)
  fi
  full_cmd+=("${model_cmd[@]}")

  RUN_NUM=$((RUN_NUM + 1))
  echo ""
  echo "[$RUN_NUM/$TOTAL_RUNS] $MODE  cap=$cap (${cap_mib:-uncapped} MiB)  nice=${NICE:-0}  stress=$([ "$STRESS" = "1" ] && echo on || echo off)  rep=$rep"
  echo "      $run_id"
  printf '      cmd: '
  printf '%q ' "${full_cmd[@]}"
  echo

  if [ "$DRY_RUN" = "1" ]; then
    echo "      (DRY_RUN - nothing started)"
    return
  fi

  mkdir -p "$run_dir"

  if [ "$DROP_CACHES" = "1" ]; then
    echo "      clearing page cache (sudo password)..."
    sudo sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'
  fi

  # stop_stress runs on RETURN too, so it fires even if something below
  # this point fails partway through
  trap stop_stress RETURN
  start_stress

  local time_file="$run_dir/time.txt"
  local out_file="$run_dir/output.txt"
  local io_snapshot="$run_dir/.io_snapshot"

  # time -v gives major page faults: how many times it had to hit disk.
  # Runs in the background so /proc/<pid>/io can also be read while the
  # process is alive. That file disappears the moment the process exits,
  # so it is polled rather than read once at the end.
  /usr/bin/time -v -o "$time_file" "${full_cmd[@]}" > "$out_file" 2>&1 &
  local time_pid=$!

  # time's only child is the real model process (systemd-run/taskset just
  # exec into it, no extra fork). Allow a short wait for it to appear.
  # The PID itself carries through systemd-run's and taskset's own execve
  # calls (same PID the whole way, per the comment above), but that execve
  # chain is not instant: systemd-run first has to register the scope with
  # the user's systemd instance over D-Bus before it execs into taskset.
  # Measured taking longer than the previous 2s budget at least once, still
  # showing comm=systemd-run. So this also waits for comm to actually
  # move past the wrapper names, on the same pid, not just for a pid to
  # exist. Checked against the wrapper names, not the target's own name:
  # /proc/<pid>/comm truncates at 15 characters and "llama-completion" is
  # 16, so it would never match an exact check.
  local model_pid="" comm=""
  for _ in $(seq 1 50); do
    model_pid="$(awk '{print $1}' "/proc/$time_pid/task/$time_pid/children" 2>/dev/null)"
    if [ -n "$model_pid" ]; then
      comm="$(cat "/proc/$model_pid/comm" 2>/dev/null)"
      case "$comm" in
        systemd-run|taskset|"") ;;
        *) break ;;
      esac
    fi
    sleep 0.1
  done
  case "$comm" in
    systemd-run|taskset|"")
      echo "      !! model process never execed in (last seen: pid=$model_pid comm=$comm), read_mib and nice will be wrong" >&2
      ;;
  esac

  # setting a negative nice yourself needs a kernel permission this
  # machine doesn't grant (/proc/self/limits still shows 0 even after a
  # normal logout and login), so root renices the process from outside
  # instead, which bypasses the permission check entirely.
  #
  # llama-completion is multi-threaded (-t/-tb). renice -p <pid> only
  # touches the exact thread ID given to it, not the whole process:
  # reniceing the main thread alone leaves the worker threads at the
  # old value. So every thread under /proc/<pid>/task/ is reniced
  # individually, and the achieved value is read back for every one of
  # them, not assumed from the request.
  local actual_nice="0"
  if [ -n "$NICE" ] && [ -n "$model_pid" ]; then
    # The thread pool is created once, early, typically within 1 to 2
    # seconds. Wait for the thread count to stop growing before
    # reniceing, so no worker is missed.
    local task_dir="/proc/$model_pid/task"
    local prev_count=-1 this_count=0
    for _ in $(seq 1 20); do
      this_count="$(ls "$task_dir" 2>/dev/null | wc -l)"
      [ "$this_count" = "$prev_count" ] && [ "$this_count" -gt 0 ] && break
      prev_count="$this_count"
      sleep 0.2
    done

    local tids
    tids="$(ls "$task_dir" 2>/dev/null)"
    for tid in $tids; do
      sudo renice -n "$NICE" -p "$tid" > /dev/null 2>&1
    done

    local nice_values
    nice_values="$(for tid in $tids; do ps -o ni= -p "$tid" 2>/dev/null | tr -d ' '; done | sort -u)"
    local nice_count
    nice_count="$(echo "$nice_values" | grep -c .)"
    if [ "$nice_count" -eq 1 ] && [ "$nice_values" = "$NICE" ]; then
      actual_nice="$NICE"
    else
      actual_nice="NA"
      echo "      !! not every thread reached nice $NICE, saw: $(echo "$nice_values" | tr '\n' ' ')" >&2
    fi
  fi

  local watcher_pid=""
  if [ -n "$model_pid" ]; then
    (
      while [ -r "/proc/$model_pid/io" ]; do
        cat "/proc/$model_pid/io" > "$io_snapshot" 2>/dev/null
        sleep 0.2
      done
    ) &
    watcher_pid=$!
  fi

  wait "$time_pid"
  local exit_code=$?
  [ -n "$watcher_pid" ] && wait "$watcher_pid" 2>/dev/null

  local read_mib="NA"
  if [ -f "$io_snapshot" ]; then
    local read_bytes
    read_bytes="$(grep '^read_bytes:' "$io_snapshot" | awk '{print $2}')"
    [ -n "$read_bytes" ] && read_mib=$(( read_bytes / 1024 / 1024 ))
    rm -f "$io_snapshot"
  fi

  # grab tok/s from the "eval time" line, not "prompt eval time"
  local tok_per_s
  tok_per_s="$(grep 'tokens per second' "$out_file" \
    | grep -v 'prompt eval time' \
    | tail -1 \
    | grep -oE '[0-9]+\.[0-9]+ tokens per second' \
    | awk '{print $1}')"
  [ -z "$tok_per_s" ] && tok_per_s="NA"

  local major_faults
  major_faults="$(grep 'Major (requiring I/O) page faults' "$time_file" \
    | awk -F: '{print $2}' | tr -d ' ')"
  [ -z "$major_faults" ] && major_faults="NA"

  {
    echo "machine: $(hostname)"
    echo "kernel: $(uname -r)"
    echo "llama.cpp version: $("$LLAMA_BIN" --version 2>&1 | head -1)"
    echo "model: $MODEL_PATH"
    echo "mode: $MODE"
    echo "cap: $cap"
    echo "cap_mib: ${cap_mib:-none}"
    echo "pin_mib: ${PIN_MIB:-none}"
    echo "flags: ${model_cmd[*]}"
    echo "exit_code: $exit_code"
    echo "read_mib: $read_mib"
    echo "n_tokens: $N_TOKENS"
    echo "tok_per_s: $tok_per_s"
    echo "major_faults: $major_faults"
    echo "mglru_enabled: $(cat /sys/kernel/mm/lru_gen/enabled 2>/dev/null || echo unavailable)"
    echo "nice_requested: ${NICE:-0}"
    echo "nice: $actual_nice"
    echo "stress: $STRESS"
    echo "stress_cmd: $([ "$STRESS" = "1" ] && echo "$STRESS_CMD" || echo none)"
  } > "$run_dir/run_card.txt"

  echo "$run_id,$TAG,$MODE,$cap,${cap_mib:-none},$tok_per_s,$major_faults,$exit_code,$read_mib,$N_TOKENS,$actual_nice,$STRESS" >> "$RUNS_CSV"
  printf "      done: tok/s=%-8s faults=%-10s read_mib=%-8s nice=%-5s exit=%s\n" \
    "$tok_per_s" "$major_faults" "$read_mib" "$actual_nice" "$exit_code"
}

# run everything, one at a time - flock stops two sweeps overlapping
RUN_NUM=0
TOTAL_RUNS=$(( ${#CAPS[@]} * REPS ))
echo "=== $MODEL $MODE: $TOTAL_RUNS runs (${#CAPS[@]} caps x $REPS reps) ==="

if [ "$DRY_RUN" = "1" ]; then
  # nothing real happens on a dry run, so no lock needed
  for cap in "${CAPS[@]}"; do
    for ((r = 1; r <= REPS; r++)); do
      run_one "$cap" "$r"
    done
  done
else
  (
    flock 9
    for cap in "${CAPS[@]}"; do
      for ((r = 1; r <= REPS; r++)); do
        run_one "$cap" "$r"
      done
    done
  ) 9>"$LOCK_FILE"
fi
