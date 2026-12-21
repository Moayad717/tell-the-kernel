#!/usr/bin/env bash
# run_pi.sh - the Raspberry Pi 4 runs (plan: plan.md in this folder). Run on the Pi, from the bundle folder.
#
#   ./run_pi.sh check     the memory limit works, memlock is unlimited, llama.cpp is patched, record the setup
#   ./run_pi.sh drive     drive read speed on each cold model file (1 and 4 threads)
#   ./run_pi.sh fast      uncapped speed of each model with a warm cache (the compute limit)
#   ./run_pi.sh predict   predictions from drive + fast + the laptop's reads per token. COMMIT THEM before 'run'
#   ./run_pi.sh run       S and K, 3 repetitions, cap 70% of the file, lock 75% of the cap. Resumable.
#   ./run_pi.sh summary   measured against predicted
#
# Same settings as the laptop's model study (runner/sweep_models.sh, record_run.sh): raw prompt, greedy,
# seed 1, -c 1024, --ignore-eos, --no-repack, swap off for the run. Cold start: posix_fadvise(DONTNEED)
# on the model file, checked with fincore. No eBPF recorder: reads come from /proc/diskstats.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="${WORK:-$HOME/pinwheel}"
BIN="$WORK/llama.cpp/build/bin/llama-completion"
MODELS_DIR="${MODELS_DIR:-$HOME/models}"
RES="$here/results"
DATA="$here/data"
mkdir -p "$RES" "$DATA"
THREADS="${THREADS:-4}"
PROMPT="Write a detailed history of the printing press and its effects on European society."

MODELS="${MODELS:-tinyllama qwen3_1_7b qwen3_4b}"
declare -A FILE=([tinyllama]=tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf [qwen3_1_7b]=Qwen3-1.7B-Q4_K_M.gguf [qwen3_4b]=Qwen3-4B-Q4_K_M.gguf)

die() { echo "STOP: $*" >&2; exit 1; }
path_of() { echo "$MODELS_DIR/${FILE[$1]}"; }
size_mib() { echo $(($(stat -c %s "$(path_of "$1")") / 1048576)); }
cap_of() { echo $(($(size_mib "$1") * 70 / 100)); }
lock_of() { echo $(($(cap_of "$1") * 75 / 100)); }
dev_of() { basename "$(findmnt -no SOURCE --target "$1")"; }
sectors() { awk -v d="$1" '$3==d {print $6}' /proc/diskstats; }
cold() {
  fuser "$1" > /dev/null 2>&1 && die "another process has $1 open"
  python3 -c "import os,sys; fd=os.open(sys.argv[1],os.O_RDONLY); os.posix_fadvise(fd,0,0,os.POSIX_FADV_DONTNEED)" "$1"
  echo $(($(fincore -b -n -o RES "$1" | tr -d ' ') / 1048576))
}
present() { for m in $MODELS; do [ -f "$(path_of "$m")" ] && echo "$m"; done; }

case "${1:-}" in
  check)
    out="$RES/setup.txt"
    {
      echo "date: $(date -Is)"
      echo "model: $(tr -d '\0' < /proc/device-tree/model 2> /dev/null)"
      echo "ram_mib: $(($(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024))"
      echo "os: $(. /etc/os-release && echo "$PRETTY_NAME")"
      echo "kernel: $(uname -r)"
      echo "cmdline: $(cat /proc/cmdline)"
      echo "lru_gen: $(cat /sys/kernel/mm/lru_gen/enabled 2> /dev/null || echo absent)"
      echo "swap: $(awk 'NR>1{print $1, $3" KiB"}' /proc/swaps | tr '\n' ' ')"
      echo "models_dir: $MODELS_DIR on $(findmnt -no SOURCE --target "$MODELS_DIR") ($(lsblk -no TRAN,MODEL "/dev/$(lsblk -no PKNAME "$(findmnt -no SOURCE --target "$MODELS_DIR")")" 2> /dev/null | head -1))"
      echo "read_ahead_kb: $(cat /sys/block/"$(lsblk -no PKNAME "$(findmnt -no SOURCE --target "$MODELS_DIR")")"/queue/read_ahead_kb 2> /dev/null)"
      echo "memlock: $(ulimit -l)"
      echo "llama_commit: $(git -C "$WORK/llama.cpp" rev-parse HEAD 2> /dev/null)"
    } | tee "$out"
    grep -q memory /sys/fs/cgroup/cgroup.controllers || die "no memory cgroup: is cgroup_enable=memory in cmdline.txt, and did you reboot?"
    [ "$(ulimit -l)" = unlimited ] || die "memlock is $(ulimit -l): log out and in again (limits.d), or run setup_pi.sh"
    [ -x "$BIN" ] || die "no $BIN: run setup_pi.sh"
    "$BIN" --help 2>&1 | grep -c -- --pin-list > /dev/null || die "llama.cpp is not patched"
    if systemd-run --user --scope --quiet -p MemoryMax=64M -p MemorySwapMax=0 -- python3 -c "b=bytearray(300*1024*1024); b[::4096]=b'x'*len(b[::4096])" 2> /dev/null; then
      die "a 300 MB allocation survived a 64 MiB limit: the memory limit does not work for user scopes"
    fi
    echo "memory limit: works (a 300 MB allocation was stopped at 64 MiB)"
    for m in $MODELS; do
      p="$(path_of "$m")"
      if [ -f "$p" ]; then echo "model $m: $(size_mib "$m") MiB, cap $(cap_of "$m"), lock $(lock_of "$m")"; else echo "model $m: MISSING ($p)"; fi
    done
    echo "check passed"
    ;;
  drive)
    echo "model,threads,mib_per_s" > "$RES/drive.csv"
    for m in $(present); do
      for th in 1 4; do
        cold "$(path_of "$m")" > /dev/null
        v=$("$WORK/disk_bench" --file "$(path_of "$m")" --threads "$th" 2>&1 | grep -oE '[0-9.]+ MiB/s' | tail -1 | cut -d' ' -f1)
        echo "$m,$th,$v" | tee -a "$RES/drive.csv"
      done
    done
    ;;
  fast)
    echo "model,tok_per_s" > "$RES/fast.csv"
    for m in $(present); do
      p="$(path_of "$m")"
      cat "$p" > /dev/null # warm
      "$BIN" -m "$p" -p "$PROMPT" -n 32 --ignore-eos -no-cnv -t "$THREADS" -tb "$THREADS" -c 1024 --temp 0 --seed 1 --no-repack \
        > "$DATA/fast_$m.out" 2> "$DATA/fast_$m.err"
      v=$(grep ' eval time' "$DATA/fast_$m.err" | grep -v prompt | sed -n 's/.*, *\([0-9.]*\) tokens per second.*/\1/p' | tail -1)
      echo "$m,$v" | tee -a "$RES/fast.csv"
    done
    ;;
  predict)
    python3 "$here/predict_pi.py" --results "$RES" --laptop "$here/laptop_models_summary.csv" --models "$(present | tr '\n' ' ')"
    ;;
  run)
    [ -f "$RES/predictions.csv" ] || die "no predictions: run './run_pi.sh predict' and commit them first"
    [ -f "$RES/runs.csv" ] || echo "run_id,model,arm,rep,cap_mib,lock_mib,n_tokens,exit_code,tok_per_s,major_faults,cached_before_mib,disk_read_mib,locked_mib" > "$RES/runs.csv"
    touch "$RES/done.txt"
    for rep in 1 2 3; do
      for m in $(present); do
        n=$(awk -F, -v m="$m" '$1==m {print $NF}' "$RES/predictions.csv" | tr -d '\r' )
        for arm in S K; do
          key="$rep $m $arm"
          grep -qxF "$key" "$RES/done.txt" && continue
          p="$(path_of "$m")"; cap=$(cap_of "$m"); lock=$(lock_of "$m")
          id="$(date +%Y%m%d_%H%M%S)_pi4_${m}_${arm}_r${rep}"
          out="$DATA/$id"; mkdir -p "$out"
          cmd=(/usr/bin/time -f "pw_time: majflt=%F" "$BIN" -m "$p" -p "$PROMPT" -n "${n:-64}" --ignore-eos -no-cnv
            -t "$THREADS" -tb "$THREADS" -c 1024 --temp 0 --seed 1 --no-repack)
          [ "$arm" = K ] && cmd+=(--pin-list "$here/pin_list_${m}_K.csv" --pin-mib "$lock")
          c=$(cold "$p")
          [ "$c" -le 64 ] || die "$m not cold: $c MiB cached"
          d=$(dev_of "$p"); s0=$(sectors "$d")
          echo "$(date +%H:%M:%S) rep $rep $m $arm (cap $cap, lock $lock, ${n:-64} tokens)"
          systemd-run --user --scope --quiet -p "MemoryMax=${cap}M" -p MemorySwapMax=0 -- "${cmd[@]}" > "$out/output.txt" 2> "$out/stderr.txt"
          rc=$?; s1=$(sectors "$d")
          tps=$(grep ' eval time' "$out/stderr.txt" | grep -v prompt | sed -n 's/.*, *\([0-9.]*\) tokens per second.*/\1/p' | tail -1)
          maj=$(sed -n 's/.*majflt=\([0-9]*\).*/\1/p' "$out/stderr.txt" | tail -1)
          locked=$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9.]*\) MiB.*/\1/p' "$out/stderr.txt" | tail -1)
          echo "$id,$m,$arm,$rep,$cap,$lock,${n:-64},$rc,${tps:-NA},${maj:-NA},$c,$(((s1 - s0) * 512 / 1048576)),${locked:-0}" >> "$RES/runs.csv"
          echo "   tok/s=${tps:-NA} exit=$rc read=$(((s1 - s0) * 512 / 1048576)) MiB locked=${locked:-0} MiB"
          [ "$arm" = K ] && [ -z "$locked" ] && die "K arm locked nothing, see $out/stderr.txt"
          echo "$key" >> "$RES/done.txt"
        done
      done
    done
    python3 "$here/predict_pi.py" --results "$RES" --summary
    ;;
  summary) python3 "$here/predict_pi.py" --results "$RES" --summary ;;
  *) sed -n '2,14p' "$0"; exit 2 ;;
esac
