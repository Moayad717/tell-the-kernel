#!/usr/bin/env bash
#
# dropbehind_run.sh - runs record_run.sh with pinning (the kept set) and
# controller/dropbehind_watcher (the dynamic rest) together, correctly
# ordered, for . Exists because hand-launching both separately raced
# three different ways in practice (controller/dropbehind_watcher.c's
# commit message and research-log.md 2026-10-29 have the details): the
# model-pid wrapper mismatch pilot_cap_sweep.sh already solved once, the
# recorder's own attach gap before per_token.csv exists, and the watcher
# never noticing the model had already exited.
#
# usage:
#   MODEL=tinyllama EXPERIMENT=watcher-accounting CAP_MIB=450 N_TOKENS=120 PIN_MIB=381 \
#     ./runner/dropbehind_run.sh
#
# required env vars:
#   MODEL         short name from shared/model_paths.env (MODEL_<name>=...)
#   EXPERIMENT         which experiments/<EXPERIMENT>/data/ folder to write into
#   CAP_MIB       the memory cap in MiB, a real measured number
#   N_TOKENS      how many tokens to generate
#   PIN_MIB       how much of the order-of-use list to lock (the kept set)
#
# No TOKEN_TIME_S: the watcher reads the recorder's own live byte counter
# (pinned at /sys/fs/bpf/pinwheel_bytes_<pid>) directly, not a timing
# guess, since 2026-10-30 (see research-log.md).
#
# optional env vars:
#   PIN_LIST=...   defaults to controller/pin_list_<MODEL>.csv
#   AHEAD_MIB=1    how far ahead to target the next fetch. With ADAPTIVE=1
#                  this is only the starting point, not a fixed value
#                  (1 MiB is keepdrop.py's own finding for the fixed
#                  case: more costs more cache than it saves, but that
#                  finding did not test a self-adjusting window). One
#                  tensor is targeted at a time regardless of FETCH_SPLIT.
#   ADAPTIVE=1     grow ahead_mib on a real stall (this token slower than
#                  the best one seen so far), shrink it after a streak of
#                  good tokens. Off by default.
#   IO_URING=1     dispatch FETCH_SPLIT's pieces through io_uring from the
#                  coordinator thread itself instead of pthread_create/join
#                  per piece, a cheap test of whether thread/lock overhead
#                  was the reason splitting never beat the unsplit baseline
#                  (research-log.md 2026-10-31). Off by default.
#   FETCH_SPLIT=1  once the single next tensor to fetch is picked, split
#                  ITS OWN byte range across this many threads reading
#                  concurrently (falls back to one reader if the tensor
#                  is too small for that many threads to have real work).
#                  Never holds more than one tensor's worth of data at
#                  once, unlike an earlier design that spread threads
#                  across several different upcoming tensors, which
#                  needed a wide window and, honestly measured with the
#                  watcher's own memory counted against CAP_MIB (see
#                  cgroup_colocated below), came back slower than doing
#                  nothing extra in every config tried (research-log.md,
#                  2026-10-30).
#   TAG=dev        passed straight to record_run.sh (default: dev)

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/shared/model_paths.env"
WATCHER_BIN="$REPO_DIR/controller/dropbehind_watcher"

if [ -z "${MODEL:-}" ] || [ -z "${EXPERIMENT:-}" ] || [ -z "${CAP_MIB:-}" ] || \
   [ -z "${N_TOKENS:-}" ] || [ -z "${PIN_MIB:-}" ]; then
  cat >&2 << 'EOF'
Missing required setting(s). Example:

  MODEL=tinyllama EXPERIMENT=watcher-accounting CAP_MIB=450 N_TOKENS=120 PIN_MIB=381 \
    ./runner/dropbehind_run.sh

See the top of this script for every required and optional variable.
EOF
  exit 1
fi

if [ ! -x "$WATCHER_BIN" ]; then
  echo "Build it first: gcc -O2 -Wall \$(pkg-config --cflags --libs liburing) -lpthread -o $WATCHER_BIN controller/dropbehind_watcher.c" >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$ENV_FILE"
model_var="MODEL_${MODEL}"
MODEL_PATH="${!model_var:-}"
if [ -z "$MODEL_PATH" ]; then
  echo "No $model_var in $ENV_FILE" >&2
  exit 1
fi

PIN_LIST="${PIN_LIST:-$REPO_DIR/controller/pin_list_${MODEL}.csv}"
if [ ! -f "$PIN_LIST" ]; then
  echo "Pin list not found: $PIN_LIST" >&2
  echo "Build it with controller/make_pin_list.py first, or set PIN_LIST." >&2
  exit 1
fi
AHEAD_MIB="${AHEAD_MIB:-1}"
FETCH_SPLIT="${FETCH_SPLIT:-1}"
ADAPTIVE="${ADAPTIVE:-0}"
adaptive_flag=()
if [ "$ADAPTIVE" = "1" ]; then
  adaptive_flag=(--adaptive)
fi
IO_URING="${IO_URING:-0}"
io_uring_flag=()
if [ "$IO_URING" = "1" ]; then
  io_uring_flag=(--io-uring)
fi
TAG="${TAG:-dev}"

DATA_DIR="$REPO_DIR/experiments/$EXPERIMENT/data"
before_count="$(find "$DATA_DIR" -maxdepth 1 -type d 2>/dev/null | wc -l)"

echo "starting record_run.sh (pin_mib=$PIN_MIB, cap_mib=$CAP_MIB)..."
MODEL="$MODEL" EXPERIMENT="$EXPERIMENT" CAP_MIB="$CAP_MIB" N_TOKENS="$N_TOKENS" TAG="$TAG" \
  LIVE_FLUSH=1 PIN_LIST="$PIN_LIST" PIN_MIB="$PIN_MIB" \
  "$SCRIPT_DIR/record_run.sh" < /dev/null > /tmp/dropbehind_record_run.log 2>&1 &
record_run_job=$!

# Same race record_run.sh and pilot_cap_sweep.sh both already solve: the
# real model process keeps one pid through systemd-run's and taskset's own
# execve calls, but comm only becomes the real binary once that chain
# finishes, and /usr/bin/time's own child (the wrapper, not the model)
# matches a plain `pgrep -f llama-completion` too since its own cmdline
# names the binary as an argument.
model_pid=""
for _ in $(seq 1 100); do
  for p in $(pgrep -f llama-completion 2>/dev/null); do
    cmdline="$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null)"
    case "$cmdline" in
      "$LLAMA_BIN "*) model_pid="$p"; break 2 ;;
    esac
  done
  sleep 0.1
done
if [ -z "$model_pid" ]; then
  echo "never found the real model pid, check /tmp/dropbehind_record_run.log" >&2
  exit 1
fi
echo "model pid: $model_pid ($(cat "/proc/$model_pid/comm" 2>/dev/null))"

# The one new directory that was not there before this run started,
# rather than re-deriving record_run.sh's own run_id naming here too.
# Excludes DATA_DIR itself: when it did not exist yet before this run
# (a fresh EXPERIMENT), find lists it before its own just-created child, so
# without this it was the "new" entry comm picked up, not the run
# folder (confirmed: broke the very first fresh-EXPERIMENT run).
RUN_DIR="$(comm -13 \
  <(find "$DATA_DIR" -maxdepth 1 -type d 2>/dev/null | sort | head -n "$before_count") \
  <(find "$DATA_DIR" -maxdepth 1 -type d 2>/dev/null | sort) \
  | grep -vFx "$DATA_DIR" | head -1)"
if [ -z "$RUN_DIR" ]; then
  echo "could not find the new run directory under $DATA_DIR" >&2
  exit 1
fi
echo "run dir: $RUN_DIR"

echo "starting the watcher (needs sudo)..."
sudo "$WATCHER_BIN" --pid "$model_pid" --model-file "$MODEL_PATH" \
  --order-list "$PIN_LIST" --per-token-csv "$RUN_DIR/per_token.csv" \
  --keep-mib "$PIN_MIB" --ahead-mib "$AHEAD_MIB" --fetch-split "$FETCH_SPLIT" \
  "${adaptive_flag[@]}" "${io_uring_flag[@]}" \
  > "$RUN_DIR/.dropbehind_watcher_log" 2>&1 &
watcher_job=$!

# Since 2026-10-30, fetch-ahead warms the page cache with its own
# pread() calls (research-log.md), real disk reads that now happen in this
# process instead of the model's, so record_run.sh's own read_mib
# (sampled from the MODEL's /proc/<pid>/io only) undercounts total disk
# traffic for this script specifically. sudo runs the watcher as a
# child, not in place of itself, so $watcher_job is sudo's own pid, the
# same wrapper-vs-real-process gap model_pid above already has to work
# around.
watcher_real_pid=""
for _ in $(seq 1 50); do
  for p in $(pgrep -f dropbehind_watcher 2>/dev/null); do
    cmdline="$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null)"
    case "$cmdline" in
      "$WATCHER_BIN "*) watcher_real_pid="$p"; break 2 ;;
    esac
  done
  sleep 0.1
done

# cgroup v2 charges a page to whichever cgroup first faults it in. The
# watcher sits under plain sudo, not the model's own `systemd-run
# --scope -p MemoryMax=...`, so pages its own pread() brings in would be
# charged to an unlimited cgroup instead of the model's capped one, a
# free side channel around the whole point of the cap. Confirmed a real
# risk, not theoretical (research-log.md, 2026-10-30). Moving the watcher's
# real pid into the model's own cgroup makes every byte it touches from
# this point on count against the same CAP_MIB limit.
model_cgroup_path="$(awk -F: '{print $3}' "/proc/$model_pid/cgroup" 2>/dev/null)"
cgroup_colocated="no"
if [ -n "$watcher_real_pid" ] && [ -n "$model_cgroup_path" ]; then
  if echo "$watcher_real_pid" | sudo tee "/sys/fs/cgroup${model_cgroup_path}/cgroup.procs" > /dev/null 2>&1; then
    cgroup_colocated="yes"
    echo "moved watcher pid $watcher_real_pid into the model's cgroup ($model_cgroup_path)"
  else
    echo "could not move watcher into the model's cgroup, its memory will NOT count against the cap" >&2
  fi
else
  echo "no model cgroup found, watcher memory will NOT count against the cap" >&2
fi

WATCHER_IO_SNAPSHOT="$RUN_DIR/.watcher_io_snapshot"
if [ -n "$watcher_real_pid" ]; then
  # The watcher runs as root (sudo), so a plain, unprivileged -r/kill -0
  # check against it would always read as "gone", sudo is needed for
  # both the existence check and the read, same /proc-disappears-on-
  # exit race record_run.sh already documents for the model.
  (
    while sudo kill -0 "$watcher_real_pid" 2>/dev/null; do
      sudo cat "/proc/$watcher_real_pid/io" > "$WATCHER_IO_SNAPSHOT" 2>/dev/null
      sleep 0.2
    done
  ) &
  io_poller_job=$!
else
  echo "could not find the real watcher pid, read_mib will stay model-only" >&2
fi

# Ground truth for cgroup_colocated actually working: memory.peak is the
# running max of this cgroup's own charged memory since creation (both
# the model's and, once co-located, the watcher's), so this is the
# direct answer to "did the combined real footprint ever exceed CAP_MIB"
# rather than inferring it from read_mib alone.
MODEL_MEM_SNAPSHOT="$RUN_DIR/.model_mem_snapshot"
if [ -n "$model_cgroup_path" ]; then
  (
    while [ -r "/sys/fs/cgroup${model_cgroup_path}/memory.peak" ]; do
      cat "/sys/fs/cgroup${model_cgroup_path}/memory.peak" > "$MODEL_MEM_SNAPSHOT" 2>/dev/null
      sleep 0.1
    done
  ) &
  mem_poller_job=$!
fi

wait "$record_run_job"
record_run_status=$?
wait "$watcher_job" 2>/dev/null # exits on its own once it sees the model is gone
[ -n "${io_poller_job:-}" ] && wait "$io_poller_job" 2>/dev/null
[ -n "${mem_poller_job:-}" ] && wait "$mem_poller_job" 2>/dev/null

watcher_read_mib="NA"
if [ -f "$WATCHER_IO_SNAPSHOT" ]; then
  read_bytes="$(grep '^read_bytes:' "$WATCHER_IO_SNAPSHOT" | awk '{print $2}')"
  [ -n "$read_bytes" ] && watcher_read_mib=$(( read_bytes / 1024 / 1024 ))
  rm -f "$WATCHER_IO_SNAPSHOT"
fi
model_read_mib="$(grep '^read_mib:' "$RUN_DIR/run_card.txt" | awk '{print $2}')"
total_read_mib="NA"
if [ -n "$model_read_mib" ] && [ "$model_read_mib" != "NA" ] && [ "$watcher_read_mib" != "NA" ]; then
  total_read_mib=$(( model_read_mib + watcher_read_mib ))
fi
cgroup_peak_mib="NA"
if [ -f "$MODEL_MEM_SNAPSHOT" ]; then
  peak_bytes="$(cat "$MODEL_MEM_SNAPSHOT" 2>/dev/null)"
  [ -n "$peak_bytes" ] && cgroup_peak_mib=$(( peak_bytes / 1024 / 1024 ))
  rm -f "$MODEL_MEM_SNAPSHOT"
fi
{
  echo "watcher_read_mib: $watcher_read_mib"
  echo "total_read_mib: $total_read_mib"
  echo "watcher_cgroup_colocated: $cgroup_colocated"
  echo "cgroup_peak_mib: $cgroup_peak_mib"
} >> "$RUN_DIR/run_card.txt"

echo "record_run.sh exit: $record_run_status"
echo "--- run_card.txt ---"
cat "$RUN_DIR/run_card.txt"
echo "--- watcher log tail ---"
tail -5 "$RUN_DIR/.dropbehind_watcher_log"
echo "ok: $(grep -c ' ok$' "$RUN_DIR/.dropbehind_watcher_log")  errors: $(grep -vc ' ok$' "$RUN_DIR/.dropbehind_watcher_log")"
