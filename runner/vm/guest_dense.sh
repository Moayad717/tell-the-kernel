#!/bin/busybox sh
# guest_dense.sh - runs inside the VM of runner/vm/rehearse_dense.sh, as init.
# Dense (or any non-MoE) model, arms with and without a lock list. Settings from /vm.conf.
B=/bin/busybox
$B mount -t proc none /proc
$B mount -t sysfs none /sys
$B mount -t devtmpfs none /dev
$B mkdir -p /sys/fs/cgroup /tmp /disk
$B mount -t tmpfs none /tmp
$B mount -t cgroup2 none /sys/fs/cgroup
$B echo +memory > /sys/fs/cgroup/cgroup.subtree_control
. /vm.conf # ARMS, REPS, CAP_MIB, N_TOKENS, PROMPT, MODEL_NAME
$B mount -t ext4 -o ro /dev/vda /disk || { $B echo "VM-ERROR mount"; $B poweroff -f; }
$B echo 128 > /sys/block/vda/queue/read_ahead_kb
$B echo none > /sys/block/vda/queue/scheduler
$B echo 0 > /sys/block/vda/queue/rotational
export LD_LIBRARY_PATH=/disk/llama
$B echo "VM kernel=$($B uname -r) lru_gen=$($B cat /sys/kernel/mm/lru_gen/enabled) model=$MODEL_NAME cap_mib=$CAP_MIB n_tokens=$N_TOKENS"

one_run() { # rep arm
  rep=$1; spec=$2
  arm=$($B echo "$spec" | $B tr -d '0-9')
  mib=$($B echo "$spec" | $B tr -d 'A-Z')
  d=/tmp/r$rep$spec; $B mkdir -p $d
  $B sync; $B echo 3 > /proc/sys/vm/drop_caches
  cg=/sys/fs/cgroup/r$rep$spec; $B mkdir $cg
  $B echo ${CAP_MIB}M > $cg/memory.max
  $B echo 0 > $cg/memory.swap.max 2>/dev/null
  pin=""
  [ "$arm" = K ] && pin="--pin-list /list_K.csv --pin-mib $mib"
  [ "$arm" = L ] && pin="--pin-list /list_L.csv --pin-mib $mib"
  $B sh -c "
    echo \$\$ > $cg/cgroup.procs
    exec /bin/busybox taskset 3f /disk/llama/llama-completion -m /disk/model.gguf -p \"$PROMPT\" \
      -n $N_TOKENS --ignore-eos -no-cnv -t 6 -tb 6 -c 1024 --temp 0 --seed 1 --no-repack $pin
  " > $d/out.txt 2>&1 &
  pid=$!
  flt=0; rd=0
  while [ -d /proc/$pid ] && [ "$($B awk '{print $3}' /proc/$pid/stat 2>/dev/null)" != Z ]; do
    f=$($B awk '{print $12}' /proc/$pid/stat 2>/dev/null); r=$($B awk '/^read_bytes/{print $2}' /proc/$pid/io 2>/dev/null)
    [ -n "$f" ] && [ -n "$r" ] && { flt=$f; rd=$r; }
    $B usleep 100000
  done
  wait $pid; rc=$?
  tps=$($B grep "tokens per second" $d/out.txt | $B grep -v "prompt eval" | $B grep " eval time" | $B sed 's/.*, *\([0-9.]*\) tokens per second.*/\1/' | $B tail -n 1)
  oom=$($B awk '/^oom_kill /{print $2}' $cg/memory.events)
  locked=$($B sed -n 's/.*pin: locked [0-9]* ranges, \([0-9.]*\) MiB.*/\1/p' $d/out.txt)
  $B echo "RUN rep=$rep arm=$spec rc=$rc tok_s=${tps:-NA} faults_tok=$($B awk -v f=$flt -v n=$N_TOKENS 'BEGIN{printf "%.0f", f/n}') read_mib_tok=$($B awk -v r=$rd -v n=$N_TOKENS 'BEGIN{printf "%.1f", r/1048576/n}') oom_kill=$oom locked_mib=${locked:-0}"
  if [ "$rc" != 0 ] || [ -z "$tps" ]; then $B tail -n 5 $d/out.txt; fi
  $B rm -rf $d
  $B rmdir $cg 2>/dev/null
}

rep=1
while [ $rep -le $REPS ]; do
  for spec in $ARMS; do one_run $rep $spec; done
  rep=$((rep+1))
done
$B echo "=== VM-END ==="
$B poweroff -f
