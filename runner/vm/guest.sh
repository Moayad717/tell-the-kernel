#!/bin/busybox sh
# guest.sh - runs inside the rehearsal VM (see runner/vm/rehearse.sh), as init.
# Settings come from /vm.conf, written by rehearse.sh.
B=/bin/busybox
$B mount -t proc none /proc
$B mount -t sysfs none /sys
$B mount -t devtmpfs none /dev
$B mkdir -p /sys/fs/cgroup /tmp /disk /dev/shm
$B mount -t tmpfs none /tmp
$B mount -t cgroup2 none /sys/fs/cgroup
$B echo +memory > /sys/fs/cgroup/cgroup.subtree_control
. /vm.conf # ARMS, REPS, CAP_MIB, N_TOKENS, PROMPT
$B mount -t ext4 -o ro /dev/vda /disk || { $B echo "VM-ERROR mount"; $B poweroff -f; }
# match the real drive: 128 KiB read-ahead, no scheduler, not rotational
$B echo 128 > /sys/block/vda/queue/read_ahead_kb
$B echo none > /sys/block/vda/queue/scheduler
$B echo 0 > /sys/block/vda/queue/rotational
$B insmod /rust_pinwheel_pin.ko
export LD_LIBRARY_PATH=/disk/llama
$B echo "VM kernel=$($B uname -r) lru_gen=$($B cat /sys/kernel/mm/lru_gen/enabled) cap_mib=$CAP_MIB n_tokens=$N_TOKENS cpus=$($B nproc)"

field() { $B sed -n "s/^$2: *//p" "$1" 2>/dev/null; }

one_run() { # rep arm
  rep=$1; spec=$2
  arm=$($B echo "$spec" | $B tr -d '0-9')
  budget=$($B echo "$spec" | $B tr -d 'A-Z')
  d=/tmp/r$rep$spec; $B mkdir -p $d
  $B sync; $B echo 3 > /proc/sys/vm/drop_caches
  cg=/sys/fs/cgroup/r$rep$spec; $B mkdir $cg
  $B echo ${CAP_MIB}M > $cg/memory.max
  $B echo 0 > $cg/memory.swap.max 2>/dev/null

  pin=""
  [ "$arm" = P ] && pin="--pin-list /heldout$budget.csv --pin-mib $budget"
  # H: the dense weights locked by llama.cpp (as P) plus plain dynamic pins for experts
  [ "$arm" = H ] && pin="--pin-list /heldout242.csv --pin-mib 242"
  mode=""
  case $arm in
    H) mode="--mode plain" ;;
    D) mode="--mode plain" ;;
    G) mode="--mode group" ;;
    A) mode="--mode group --backoff" ;;
    V) mode="--mode group --backoff --valve-unit pages" ;;
  esac

  # same order as record_run.sh: join the cgroup, start the controller, become the model
  $B sh -c "
    echo \$\$ > $cg/cgroup.procs
    if [ -n \"$mode\" ]; then
      /bin/busybox taskset 40 /pinwheel_ctl --model /disk/model.gguf --map /expert_map.csv \
        --routing $d/experts.csv $mode --budget-mib ${budget:-0} --idle-exit-s 60 \
        --stats $d/ctl_stats.csv --summary $d/ctl_summary.txt > $d/ctl.log 2>&1 &
      echo \$! > $d/ctl.pid
    fi
    exec /bin/busybox taskset 3f /disk/llama/llama-completion -m /disk/model.gguf -p \"$PROMPT\" \
      -n $N_TOKENS --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1 --no-repack \
      $pin --log-experts $d/experts.csv
  " > $d/out.txt 2>&1 &
  pid=$!

  # sample: decode token reached, the model's major faults and bytes read, the controller's bytes read
  : > $d/samples
  while [ -d /proc/$pid ] && [ "$($B awk '{print $3}' /proc/$pid/stat 2>/dev/null)" != Z ]; do
    tok=$($B tail -n 1 $d/experts.csv 2>/dev/null | $B awk -F, '$6=="decode"{print $3}')
    if [ -n "$tok" ]; then
      now=$($B awk '{print $1}' /proc/uptime)
      flt=$($B awk '{print $12}' /proc/$pid/stat 2>/dev/null)
      rd=$($B awk '/^read_bytes/{print $2}' /proc/$pid/io 2>/dev/null)
      crd=0
      [ -f $d/ctl.pid ] && crd=$($B awk '/^read_bytes/{print $2}' /proc/$($B cat $d/ctl.pid)/io 2>/dev/null)
      [ -n "$flt" ] && [ -n "$rd" ] && $B echo "$tok $now $flt $rd ${crd:-0}" >> $d/samples
    fi
    $B usleep 100000
  done
  wait $pid; rc=$?

  if [ -f $d/ctl.pid ]; then
    c=$($B cat $d/ctl.pid); $B kill -TERM $c 2>/dev/null
    i=0; while $B kill -0 $c 2>/dev/null && [ $i -lt 300 ]; do $B usleep 100000; i=$((i+1)); done
  fi

  # steady state: from the 10th decode token to the last sample
  steady=$($B awk 'NR==1{first=$1} !s && $1>=first+10{s=1;t0=$1;u0=$2;f0=$3;r0=$4;c0=$5}
      s{t1=$1;u1=$2;f1=$3;r1=$4;c1=$5}
      END{n=t1-t0; if(n>0) printf "steady_tokens=%d steady_tok_s=%.3f faults_tok=%.0f model_mib_tok=%.1f ctl_mib_tok=%.1f", n, n/(u1-u0), (f1-f0)/n, (r1-r0)/1048576/n, (c1-c0)/1048576/n}' $d/samples)
  tps=$($B grep "tokens per second" $d/out.txt | $B grep -v "prompt eval" | $B grep " eval time" | $B sed 's/.*, *\([0-9.]*\) tokens per second.*/\1/' | $B tail -n 1)
  oom=$($B awk '/^oom_kill /{print $2}' $cg/memory.events)
  extra=""
  [ -f $d/ctl_summary.txt ] && extra="pins=$(field $d/ctl_summary.txt pins) released=$(field $d/ctl_summary.txt released_by_kernel) pin_failures=$(field $d/ctl_summary.txt pin_failures) ctl_tokens=$(field $d/ctl_summary.txt tokens) max_pinned_mib=$(field $d/ctl_summary.txt max_pinned_mib) mean_pinned_mib=$($B awk -F, 'NR>1{s+=$3;n++} END{if(n) printf "%.0f", s/n}' $d/ctl_stats.csv)"
  [ "$arm" = H ] && extra="$extra locked_mib=$($B sed -n 's/.*pin: locked [0-9]* ranges, \([0-9.]*\) MiB.*/\1/p' $d/out.txt)"
  [ "$arm" = P ] && extra="$($B grep -o 'pin: locked.*MiB (' $d/out.txt | $B sed 's/pin: locked \([0-9]*\) ranges, \([0-9.]*\) MiB.*/locked_ranges=\1 locked_mib=\2/')"
  $B echo "RUN rep=$rep arm=$spec rc=$rc tok_s=${tps:-NA} $steady oom_kill=$oom $extra"
  if [ "$rc" != 0 ] || [ -z "$tps" ]; then $B tail -n 5 $d/out.txt; $B cat $d/ctl.log 2>/dev/null | $B tail -n 5; fi
  $B rm -rf $d
  $B rmdir $cg 2>/dev/null
}

rep=1
while [ $rep -le $REPS ]; do
  for spec in $ARMS; do one_run $rep $spec; done
  rep=$((rep+1))
done
$B echo "=== DEBUG REPORTS ==="
$B dmesg | $B grep -i "BUG:\|WARNING:\|Oops\|use-after-free\|blocked for more"
$B echo "=== VM-END ==="
$B rmmod rust_pinwheel_pin && $B echo rmmod-ok
$B poweroff -f
