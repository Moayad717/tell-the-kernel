#!/usr/bin/env bash
# rehearse.sh - the arms on the REAL custom kernel and the REAL model,
# inside a KVM virtual machine. No sudo, nothing on the host is touched.
#
# A rehearsal, not a result. It runs the same kernel image, module file,
# llama.cpp binary, model file, memory cap and prompt as the planned hardware
# runs, but the disk is a virtio disk over a file and the CPUs are virtual, so
# speeds are not the machine's. Faults and MiB read per token come from the
# same kernel code and are the more trustworthy columns. It exists to find
# broken arms before spending a hardware session on them.
#
# usage: runner/vm/rehearse.sh [-a "S0 P300 ..."] [-r REPS] [-n TOKENS] [-o OUT]
#   an arm is a letter (S P D G A V, as record_run.sh) and a budget in MiB.
#   H<B> exists only here: the dense weights locked as in P, plus B MiB of
#   experts pinned dynamically as in D.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
clones="${CLONES:-$HOME/Documents/VSCode-Projects/Clones}"
tree="$clones/linux-7.0.0-38-src"
ko="${KO:-$clones/pinwheel-r0-build/rust_pinwheel_pin.ko}"
work="$clones/pinwheel-vm"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
llama_dir="$(dirname "$LLAMA_BIN")"

arms="S0 P300 P465 D300 D465 G300 G465 V465 D930 G930"
reps=3
tokens=120
out=""
while getopts "a:r:n:o:" opt; do
  case $opt in
    a) arms="$OPTARG" ;;
    r) reps="$OPTARG" ;;
    n) tokens="$OPTARG" ;;
    o) out="$OPTARG" ;;
    *) exit 2 ;;
  esac
done
mkdir -p "$work"
out="${out:-$work/rehearsal_$(date +%Y%m%d_%H%M%S).log}"
[ -f "$ko" ] || { echo "no module at $ko: run controller/build_for_real_kernel.sh first" >&2; exit 1; }
[ -r /dev/kvm ] || { echo "/dev/kvm not accessible" >&2; exit 1; }

# ---- the disk: model and llama.cpp. Built once, reused. ----
disk="$work/disk.img"
if [ ! -f "$disk" ] || [ "$LLAMA_BIN" -nt "$disk" ] || [ "$MODEL_olmoe" -nt "$disk" ]; then
  echo "building the VM disk (once)..."
  stage="$work/stage"
  rm -rf "$stage" "$disk"
  mkdir -p "$stage/llama"
  cp -aL "$llama_dir"/llama-completion "$llama_dir"/*.so* "$stage/llama/"
  ln "$MODEL_olmoe" "$stage/model.gguf" 2>/dev/null || cp "$MODEL_olmoe" "$stage/model.gguf"
  truncate -s 5G "$disk"
  mke2fs -q -t ext4 -d "$stage" "$disk"
  rm -rf "$stage"
fi

# ---- the initramfs: busybox, the libraries llama needs, module, controller ----
root="$work/root"
rm -rf "$root"
mkdir -p "$root"/{bin,dev,proc,sys,lib64,lib/x86_64-linux-gnu}
cp "$HOME/initramfs/bin/busybox" "$root/bin/"
cp -L /lib64/ld-linux-x86-64.so.2 "$root/lib64/"
LD_LIBRARY_PATH="$llama_dir" ldd "$LLAMA_BIN" "$llama_dir"/*.so | awk '$2=="=>" && $3 ~ /^\/(usr\/)?lib/ {print $3}' | sort -u |
  while read -r lib; do cp -L "$lib" "$root/lib/x86_64-linux-gnu/"; done
cp "$ko" "$root/"
gcc -O2 -static -Wall -o "$root/pinwheel_ctl" "$repo/controller/pinwheel_ctl.c"
cp "$repo/experiments/page-traces/results/maps/expert_map_olmoe.csv" "$root/expert_map.csv"
for spec in $arms; do
  case $spec in
    P*) b="${spec#P}" ;;
    H*) b=242 ;; # the dense weights alone, 241 MiB
    *) continue ;;
  esac
  python3 "$repo/controller/make_heldout_pin_list.py" --budget-mib "$b" --out "$root/heldout$b.csv"
done
cp "$here/guest.sh" "$root/init"
chmod +x "$root/init"
prompt="Write a detailed history of the printing press and its effects on European society."
printf 'ARMS="%s"\nREPS=%s\nCAP_MIB=1254\nN_TOKENS=%s\nPROMPT="%s"\n' "$arms" "$reps" "$tokens" "$prompt" > "$root/vm.conf"
(cd "$root" && find . | cpio -o -H newc 2>/dev/null | gzip -1 > "$work/initramfs.cpio.gz")

{
  echo "# rehearsal $(date -Is) commit $(git -C "$repo" rev-parse --short HEAD)$(git -C "$repo" diff --quiet || echo +uncommitted)"
  echo "# module sha256 $(sha256sum "$ko" | cut -c1-16)  AC power: $(cat /sys/class/power_supply/A*/online 2>/dev/null | head -1)"
} > "$out"
echo "log: $out"
# direct I/O (cache=none) so the host's page cache cannot serve the guest's disk reads.
# Eight host CPUs, one per physical core.
taskset -c 0,2,4,6,8,10,12,14 qemu-system-x86_64 -enable-kvm -cpu host -smp 8 -m 3G \
  -kernel "$tree/arch/x86/boot/bzImage" -initrd "$work/initramfs.cpio.gz" \
  -drive file="$disk",if=virtio,format=raw,readonly=on,cache=none,aio=native \
  -nographic -no-reboot -append "console=ttyS0 panic=1 quiet" 2>&1 |
  grep -a --line-buffered -v "^\[ *[0-9]*\.[0-9]*\] " | tee -a "$out" | grep -a --line-buffered "^VM\|^RUN\|===\|rmmod"
