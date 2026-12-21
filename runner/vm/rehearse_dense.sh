#!/usr/bin/env bash
# rehearse_dense.sh - the "lock what every token uses" study on any non-MoE model, in a KVM
# virtual machine on the real custom kernel. No sudo. A rehearsal, not a result (same caveats
# as rehearse.sh: relative comparisons inside one session are what carry over to hardware).
#
# Arms: S0 stock. L<MiB> lock the order-of-use list up to MiB (the list of the simple-fixes study, which puts
# token_embd first). K<MiB> the same list with the sparsely read tables left out
# (make_pin_list.py --skip-sparse). For models whose token_embd is tied to the output layer, L
# and K are the same list.
#
# usage: runner/vm/rehearse_dense.sh -f MODEL.gguf [-k NAME] [-c CAP_MIB] [-b LOCK_MIB]
#                                    [-a "S0 L K"] [-r REPS] [-n TOKENS] [-o OUT]
#   an arm without a number gets LOCK_MIB (default 75% of the cap, as in the simple-fixes study).
#   CAP_MIB defaults to 70% of the model file.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
clones="${CLONES:-$HOME/Documents/VSCode-Projects/Clones}"
tree="$clones/linux-7.0.0-38-src"
work="$clones/pinwheel-vm"
# shellcheck disable=SC1091
source "$repo/shared/model_paths.env"
llama_dir="$(dirname "$LLAMA_BIN")"

file=""; name=""; cap=""; lock=""; arms="S0 L K"; reps=3; tokens=60; out=""
while getopts "f:k:c:b:a:r:n:o:" opt; do
  case $opt in
    f) file="$OPTARG" ;; k) name="$OPTARG" ;; c) cap="$OPTARG" ;; b) lock="$OPTARG" ;;
    a) arms="$OPTARG" ;; r) reps="$OPTARG" ;; n) tokens="$OPTARG" ;; o) out="$OPTARG" ;;
    *) exit 2 ;;
  esac
done
[ -f "$file" ] || { echo "need -f MODEL.gguf" >&2; exit 2; }
name="${name:-$(basename "$file" .gguf)}"
size_mib=$(( $(stat -c %s "$file") / 1048576 ))
cap="${cap:-$(( size_mib * 70 / 100 ))}"
lock="${lock:-$(( cap * 75 / 100 ))}"
mkdir -p "$work"
out="${out:-$work/dense_${name}_$(date +%Y%m%d_%H%M%S).log}"
[ -r /dev/kvm ] || { echo "/dev/kvm not accessible" >&2; exit 1; }

tmp="$(mktemp -d "$work/tmp.XXXXXX")"; trap 'rm -rf "$tmp"' EXIT
python3 "$repo/analysis/gguf_map.py" --name m --file "$file" --out "$tmp" > /dev/null
python3 "$repo/controller/make_pin_list.py" --tensor-map "$tmp/tensor_map_m.csv" --out "$tmp/list_L.csv" > /dev/null
python3 "$repo/controller/make_pin_list.py" --tensor-map "$tmp/tensor_map_m.csv" --out "$tmp/list_K.csv" --skip-sparse > /dev/null
same=no; cmp -s "$tmp/list_L.csv" "$tmp/list_K.csv" && same=yes
if [ "$same" = yes ]; then arms="${arms// L / }"; arms="${arms/#L /}"; arms="${arms/% L/}"; fi

disk="$work/dense-disk.img"; stage="$tmp/stage"
mkdir -p "$stage/llama"
cp -aL "$llama_dir"/llama-completion "$llama_dir"/*.so* "$stage/llama/"
cp "$file" "$stage/model.gguf"
rm -f "$disk"; truncate -s "$(( size_mib + 700 ))M" "$disk"
mke2fs -q -t ext4 -d "$stage" "$disk"
rm -rf "$stage"

root="$tmp/root"; mkdir -p "$root"/{bin,dev,proc,sys,lib64,lib/x86_64-linux-gnu}
cp "$HOME/initramfs/bin/busybox" "$root/bin/"
cp -L /lib64/ld-linux-x86-64.so.2 "$root/lib64/"
LD_LIBRARY_PATH="$llama_dir" ldd "$LLAMA_BIN" "$llama_dir"/*.so | awk '$2=="=>" && $3 ~ /^\/(usr\/)?lib/ {print $3}' | sort -u |
  while read -r lib; do cp -L "$lib" "$root/lib/x86_64-linux-gnu/"; done
cp "$tmp/list_L.csv" "$tmp/list_K.csv" "$root/"
cp "$here/guest_dense.sh" "$root/init"; chmod +x "$root/init"
# bare arm letters get the default lock
spec=""; for a in $arms; do case $a in S0) spec="$spec S0" ;; [A-Z]) spec="$spec $a$lock" ;; *) spec="$spec $a" ;; esac; done
prompt="Write a detailed history of the printing press and its effects on European society."
printf 'ARMS="%s"\nREPS=%s\nCAP_MIB=%s\nN_TOKENS=%s\nPROMPT="%s"\nMODEL_NAME="%s"\n' "${spec# }" "$reps" "$cap" "$tokens" "$prompt" "$name" > "$root/vm.conf"
(cd "$root" && find . | cpio -o -H newc 2>/dev/null | gzip -1 > "$tmp/initramfs.cpio.gz")

{
  echo "# dense rehearsal $(date -Is) commit $(git -C "$repo" rev-parse --short HEAD)$(git -C "$repo" diff --quiet || echo +uncommitted)"
  echo "# model $name file_mib $size_mib cap_mib $cap lock_mib $lock lists_identical $same arms ${spec# }"
} > "$out"
echo "log: $out"
taskset -c 0,2,4,6,8,10,12,14 qemu-system-x86_64 -enable-kvm -cpu host -smp 8 -m 3G \
  -kernel "$tree/arch/x86/boot/bzImage" -initrd "$tmp/initramfs.cpio.gz" \
  -drive file="$disk",if=virtio,format=raw,readonly=on,cache=none,aio=native \
  -nographic -no-reboot -append "console=ttyS0 panic=1 quiet" 2>&1 |
  grep -a --line-buffered -v "^\[ *[0-9]*\.[0-9]*\] " | tee -a "$out" | grep -a --line-buffered "^VM\|^RUN\|===\|rror"
rm -f "$disk"
