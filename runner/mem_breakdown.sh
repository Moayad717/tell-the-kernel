#!/usr/bin/env bash
#
# mem_breakdown.sh - split memory into anonymous vs file-backed
#
# starts llama-completion (no cap) in each mode, lets it run 10s,
# reads /proc/<pid>/smaps_rollup, then stops it
#
# Rss = total memory the process is using right now
# Anonymous = the part that MUST stay in RAM (not backed by any file)
# file-backed = Rss - Anonymous = the part Linux can drop and re-read later
#
# usage: MODEL=tinyllama EXPERIMENT=pilot-cap-sweep ./mem_breakdown.sh
#   MODEL  any short name - looks for MODEL_<name>=/path in shared/model_paths.env
#   EXPERIMENT  which experiments/<EXPERIMENT>/ folder to write into
#
# output: experiments/<EXPERIMENT>/data/mem_breakdown_<mode>/memory.txt

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/shared/model_paths.env"

if [ ! -f "$ENV_FILE" ]; then
  echo "Missing $ENV_FILE" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$ENV_FILE"
: "${LLAMA_BIN:?LLAMA_BIN is not set in $ENV_FILE}"

if [ -z "${MODEL:-}" ] || [ -z "${EXPERIMENT:-}" ]; then
  cat >&2 << 'EOF'
Missing required setting(s). Set both before the command, for example:

  MODEL=tinyllama EXPERIMENT=pilot-cap-sweep ./runner/mem_breakdown.sh

  MODEL  any short name set up in shared/model_paths.env, e.g. tinyllama or qwen3
  EXPERIMENT  which experiments/<EXPERIMENT>/ folder to use, e.g. pilot-cap-sweep or cliff-and-amplification
EOF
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

PROMPT="Write a detailed history of the printing press and its effects on European society."
DATA_DIR="$REPO_DIR/experiments/$EXPERIMENT/data"

# one mode: start it, wait, read smaps_rollup, stop it
check_one() {
  local mode="$1" repack_flag="$2"
  local out_dir="$DATA_DIR/mem_breakdown_${mode}"
  mkdir -p "$out_dir"

  local cmd=(taskset -c 0,2,4,6,8,10 "$LLAMA_BIN"
    -m "$MODEL_PATH" -p "$PROMPT"
    -n 3000 --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1)
  if [ -n "$repack_flag" ]; then
    cmd+=("$repack_flag")
  fi

  echo "--- $mode mode ---"
  "${cmd[@]}" > /dev/null 2>&1 &
  local pid=$!

  sleep 10

  local smaps="/proc/$pid/smaps_rollup"
  if [ ! -r "$smaps" ]; then
    echo "process $pid is already gone, can't read $smaps" >&2
    kill "$pid" 2>/dev/null
    return 1
  fi

  local rss_kb anon_kb
  rss_kb="$(grep '^Rss:' "$smaps" | awk '{print $2}')"
  anon_kb="$(grep '^Anonymous:' "$smaps" | awk '{print $2}')"

  local rss_mib=$(( rss_kb / 1024 ))
  local anon_mib=$(( anon_kb / 1024 ))
  local file_mib=$(( rss_mib - anon_mib ))

  {
    echo "mode: $mode"
    echo "pid: $pid"
    echo "Rss: ${rss_mib} MiB"
    echo "Anonymous: ${anon_mib} MiB"
    echo "File-backed (Rss - Anonymous): ${file_mib} MiB"
  } > "$out_dir/memory.txt"

  echo "saved $out_dir/memory.txt"
  kill "$pid" 2>/dev/null
  wait "$pid" 2>/dev/null
}

check_one file "--no-repack"
check_one default ""

echo "done"
