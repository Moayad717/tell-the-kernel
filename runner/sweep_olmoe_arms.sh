#!/usr/bin/env bash
# sweep_olmoe_arms.sh - the hardware session, stage by stage.
# Plan and reasons: experiments/hardware-evaluation/plans/olmoe-arms.md.
#
# Run these in order, on the custom +pinwheel kernel, on AC power. Each stage
# stops at the first problem. Do not go on past a stage that failed.
#
#   ./runner/sweep_olmoe_arms.sh setup      load the module, open the device (sudo)
#   ./runner/sweep_olmoe_arms.sh tests      the module tests that are safe on a desktop
#   ./runner/sweep_olmoe_arms.sh calibrate  one G930 run, to see the valve fire
#   ./runner/sweep_olmoe_arms.sh sweep      the official runs. Safe to run again: it
#                                    skips what already finished
#   ./runner/sweep_olmoe_arms.sh finish     unload the module (sudo)
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ko="${CLONES:-$HOME/Documents/VSCode-Projects/Clones}/pinwheel-r0-build/rust_pinwheel_pin.ko"
data="$repo/experiments/hardware-evaluation/data"
done_file="$data/sweep_olmoe_arms_done.txt"
dev=/dev/pinwheel-pin

# arm:budget_mib. Repetitions are the outer loop.
ARMS="${ARMS:-S:0 P:242 P:465 H:58 D:300 G:300 D:465 G:465 A:465 D:930 G:930}"
REPS="${REPS:-3}"

die() { echo "STOP: $*" >&2; exit 1; }

on_custom_kernel() {
  case "$(uname -r)" in *+pinwheel*) ;; *) die "this is $(uname -r), not the +pinwheel kernel" ;; esac
}

on_ac() {
  [ "$(cat /sys/class/power_supply/A*/online 2>/dev/null | head -1)" = 1 ] || die "not on AC power"
}

ready() {
  on_custom_kernel
  on_ac
  [ -r "$dev" ] && [ -w "$dev" ] || die "$dev not usable: run 'setup' first"
}

# one run through record_run.sh, then check that it counts
one() { # arm budget tag
  local arm=$1 budget=$2 tag=$3 out card locked
  ARM=$arm BUDGET_MIB=$budget TAG=$tag MODEL=olmoe EXPERIMENT=hardware-evaluation CAP_MIB=1254 N_TOKENS=120 \
    "$repo/runner/record_run.sh" >"$data/.sweep_last.log" 2>&1 ||
    { tail -n 20 "$data/.sweep_last.log" >&2; die "record_run.sh failed for $arm:$budget"; }
  out="$(sed -n 's/^done: //p' "$data/.sweep_last.log" | tail -1)"
  card="$out/run_card.txt"
  [ -f "$card" ] || die "no run card for $arm:$budget"
  field() { sed -n "s/^$1: //p" "$card" | tail -1; }
  [ "$(field exit_code)" = 0 ] || die "model exit code $(field exit_code), see $out/output.txt"
  [ "$(field tok_per_s)" != NA ] || die "no speed line, see $out/output.txt"
  [ "$(field controller_cgroup_colocated)" != no ] || die "controller outside the model's cgroup ($out)"
  if [ "$arm" != S ] && [ "$(field kernel_log_marker)" != found ]; then die "kernel log marker lost ($out)"; fi
  if grep -qi "out of memory\|oom-kill\|BUG:\|WARNING:" "$out/kernel_log.txt" 2>/dev/null; then die "kernel log shows trouble ($out/kernel_log.txt)"; fi
  case $arm in
    P | H)
      locked="$(sed -n 's/.*pin: locked [0-9]* ranges, \([0-9]*\)\..*/\1/p' "$out/output.txt" | tail -1)"
      local want=$budget
      [ "$arm" = H ] && want=242
      [ -n "$locked" ] && [ "$locked" -ge $((want - 8)) ] ||
        die "wanted about $want MiB locked, got '${locked:-nothing}', see $out/output.txt"
      ;;
  esac
  case $arm in
    D | G | A | V | H)
      [ "$(field controller_tokens)" -ge 100 ] 2>/dev/null ||
        die "the controller saw only '$(field controller_tokens)' tokens: is llama.cpp rebuilt with the flushing expert-log patch? ($out/ctl.log)"
      ;;
  esac
  printf '  %-6s tok/s=%-6s major_faults=%-8s read_mib=%-7s released=%s\n' "$arm$budget" \
    "$(field tok_per_s)" "$(field major_faults)" "$(field read_mib)" "$(field controller_released_by_kernel)"
  last_out=$out
}

case "${1:-}" in
  setup)
    on_custom_kernel
    on_ac
    [ -f "$ko" ] || die "no module at $ko: run controller/build_for_real_kernel.sh on the normal kernel"
    sudo -v
    [ -e "$dev" ] || sudo insmod "$ko"
    sudo chmod 666 "$dev"
    ls -l "$dev"
    echo "setup ok"
    ;;
  tests)
    ready
    tmp="$(mktemp -d)"
    for t in group_registration_test prob_channel_test pin_dos_test; do
      gcc -O2 -static -o "$tmp/$t" "$repo/controller/$t.c"
      echo "=== $t"
      "$tmp/$t" || die "$t failed"
    done
    rm -rf "$tmp"
    echo "=== kernel log, lines that would mean trouble (should be none):"
    if sudo dmesg | grep -E "BUG:|WARNING:|Oops|use-after-free|blocked for more"; then
      die "kernel reported a problem"
    fi
    echo "none. Read the test output above: no FAIL lines expected."
    ;;
  calibrate)
    ready
    sudo -v
    mkdir -p "$data"
    echo "one G930 run, tagged dev (about 2 minutes)..."
    one G 930 dev
    echo "  controller tokens: $(sed -n 's/^controller_tokens: //p' "$last_out/run_card.txt")"
    echo "  release lines in the kernel log (3 per expert): $(sed -n 's/^kernel_log_release_lines: //p' "$last_out/run_card.txt")"
    echo "  kernel log marker: $(sed -n 's/^kernel_log_marker: //p' "$last_out/run_card.txt"), lines of trouble: $(wc -l < "$last_out/kernel_log.txt")"
    echo "calibrate ok if released is above 0 and the machine stayed responsive"
    ;;
  sweep)
    ready
    exec 9>/tmp/pinwheel-sweep.lock
    flock -n 9 || die "another sweep is running (lock /tmp/pinwheel-sweep.lock)"
    sudo -v
    mkdir -p "$data"
    touch "$done_file"
    total=$((REPS * $(wc -w <<<"$ARMS")))
    for rep in $(seq 1 "$REPS"); do
      for spec in $ARMS; do
        if grep -q "^$rep $spec " "$done_file"; then continue; fi
        on_ac
        echo "run $(($(wc -l <"$done_file") + 1))/$total: rep $rep, $spec"
        one "${spec%:*}" "${spec#*:}" official
        echo "$rep $spec $(basename "$last_out")" >>"$done_file"
      done
    done
    echo "sweep finished: $(wc -l <"$done_file") runs listed in $done_file"
    ;;
  finish)
    sudo rmmod rust_pinwheel_pin
    echo "module unloaded. Now reboot normally: it returns to the default kernel."
    ;;
  *)
    sed -n '2,15p' "$0"
    exit 2
    ;;
esac
