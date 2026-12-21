#!/usr/bin/env bash
# sweep_security_neighbour.sh - the two remaining Systems experiments of the thesis, on OLMoE, on the CUSTOM kernel
# (the controller arms need the module, so load it first with ./runner/sweep_olmoe_arms.sh setup).
#
#   ./runner/sweep_security_neighbour.sh plan security|neighbour     what would run
#   ./runner/sweep_security_neighbour.sh sweep security|neighbour    the official runs. Safe to run again.
#
# security  how much of the expert routing can an unprivileged probe read from page
#           cache timing, under each policy and cap, and what does it cost in speed. Cold file,
#           5 reps. Scored by analysis/analyze_security.py.
# neighbour an unrelated workload (a file read over and over, in its own 1 GiB cgroup) runs next
#           to the model. Does it slow the model more or less under pinning, and does the pinning cost
#           the neighbour its throughput. 3 reps. Scored by analysis/analyze_neighbour.py.
# Plan: experiments/hardware-evaluation/plans/security-and-neighbour.md. Reps are the outer loop.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
data="$repo/experiments/hardware-evaluation/data"
dev=/dev/pinwheel-pin
mode="${2:-}"

# spec = arm:budget:cap_mib:flag   (flag P probe, N neighbour, - none)
case "$mode" in
  security)
    SPECS="S:0:1254:P P:242:1254:P H:58:1254:P D:465:1254:P G:465:1254:P G:930:1254:P S:0:1000:P S:0:2508:P"
    REPS="${REPS:-5}" ;;
  neighbour)
    SPECS="S:0:1254:- S:0:1254:N P:242:1254:N D:465:1254:N G:465:1254:N G:930:1254:N"
    REPS="${REPS:-3}" ;;
  *) sed -n '2,17p' "$0"; exit 2 ;;
esac
done_file="$data/sweep_${mode}_done.txt"
die() { echo "STOP: $*" >&2; exit 1; }

one() { # arm budget cap flag
  local arm=$1 budget=$2 cap=$3 flag=$4 out card
  local -a vars=(ARM="$arm" BUDGET_MIB="$budget" TAG=official MODEL=olmoe EXPERIMENT=hardware-evaluation CAP_MIB="$cap" N_TOKENS=120)
  [ "$flag" = P ] && vars+=(PROBE=1)
  [ "$flag" = N ] && vars+=(NEIGHBOUR=1)
  env "${vars[@]}" "$repo/runner/record_run.sh" > "$data/.sweep_security_neighbour_last.log" 2>&1 ||
    { tail -n 20 "$data/.sweep_security_neighbour_last.log" >&2; die "record_run.sh failed for $arm:$budget:$cap:$flag"; }
  out="$(sed -n 's/^done: //p' "$data/.sweep_security_neighbour_last.log" | tail -1)"
  card="$out/run_card.txt"
  field() { sed -n "s/^$1: //p" "$card" | tail -1; }
  [ "$(field exit_code)" = 0 ] || die "model exit code $(field exit_code), see $out/output.txt"
  [ "$(field tok_per_s)" != NA ] || die "no speed line, see $out/output.txt"
  [ "$(field controller_cgroup_colocated)" != no ] || die "controller outside the model's cgroup ($out)"
  if [ "$arm" != S ] && [ "$(field kernel_log_marker)" != found ]; then die "kernel log marker lost ($out)"; fi
  if grep -qi "out of memory\|oom-kill\|BUG:\|WARNING:" "$out/kernel_log.txt" 2> /dev/null; then die "kernel log shows trouble ($out/kernel_log.txt)"; fi
  if [ "$flag" = P ]; then
    [ "$(field probe_timed_reads)" -ge 5000 ] 2> /dev/null || die "the probe timed only '$(field probe_timed_reads)' reads ($out/probe.log)"
  fi
  if [ "$flag" = N ]; then
    [ "$(field neighbour_bytes)" -gt 0 ] 2> /dev/null || die "the neighbour read nothing ($out/neighbour.txt)"
  fi
  printf '  %-4s cap %-5s %s tok/s=%-6s major_faults=%-8s released=%s\n' "$arm$budget" "$cap" "$flag" \
    "$(field tok_per_s)" "$(field major_faults)" "$(field controller_released_by_kernel)"
  last_out=$out
}

case "${1:-}" in
  plan)
    n=0; for s in $SPECS; do echo "  $s"; n=$((n + REPS)); done; echo "$n runs ($REPS reps of $(wc -w <<< "$SPECS") settings)" ;;
  sweep)
    case "$(uname -r)" in *+pinwheel*) ;; *) die "this is $(uname -r): these runs need the +pinwheel kernel and the module (sweep_olmoe_arms.sh setup)" ;; esac
    [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "not on AC power"
    [ -r "$dev" ] && [ -w "$dev" ] || die "$dev not usable: run './runner/sweep_olmoe_arms.sh setup' first"
    exec 9> /tmp/pinwheel-sweep.lock
    flock -n 9 || die "another sweep is running (flock /tmp/pinwheel-sweep.lock)"
    sudo -v
    mkdir -p "$data"; touch "$done_file"
    total=$((REPS * $(wc -w <<< "$SPECS")))
    for rep in $(seq 1 "$REPS"); do
      for spec in $SPECS; do
        if grep -q "^$rep $spec " "$done_file"; then continue; fi
        [ "$(cat /sys/class/power_supply/A*/online 2> /dev/null | head -1)" = 1 ] || die "AC power lost"
        echo "run $(($(wc -l < "$done_file") + 1))/$total: rep $rep, $spec"
        IFS=: read -r arm budget cap flag <<< "$spec"
        one "$arm" "$budget" "$cap" "$flag"
        echo "$rep $spec $(basename "$last_out")" >> "$done_file"
      done
    done
    echo "sweep finished: $(wc -l < "$done_file") runs listed in $done_file" ;;
  *) sed -n '2,17p' "$0"; exit 2 ;;
esac
