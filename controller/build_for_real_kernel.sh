#!/usr/bin/env bash
# build_for_real_kernel.sh - stage R0 of experiments/hardware-evaluation/plans/olmoe-arms.md.
#
# Builds the pin module for the custom 7.0.0 kernel as an EXTERNAL module, so
# nothing inside that kernel tree is written, then refuses unless the vermagic
# matches the installed kernel exactly. No sudo, loads nothing.
#
# usage: controller/build_for_real_kernel.sh [KERNEL_TREE] [OUT_DIR]
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tree="${1:-$HOME/Documents/VSCode-Projects/Clones/linux-7.0.0-38-src}"
out="${2:-$HOME/Documents/VSCode-Projects/Clones/pinwheel-r0-build}"
want="7.0.0-38-generic+pinwheel SMP preempt mod_unload modversions "
# the rustc the tree was configured with
toolchain="$(sed -n 's/^CONFIG_RUSTC_VERSION_TEXT="rustc \([0-9.]*\).*/\1/p' "$tree/.config")"

mkdir -p "$out"
cp "$here/rust_pinwheel_pin.rs" "$here/r0-build/Kbuild" "$out/"
marker="$out/.marker"
touch "$marker"
RUSTUP_TOOLCHAIN="$toolchain" make -C "$tree" LLVM=1 M="$out" modules

changed="$(find "$tree" -newer "$marker" -type f | head -5)"
if [ -n "$changed" ]; then
  echo "WARNING: files changed inside the kernel tree:" >&2
  echo "$changed" >&2
fi
got="$(modinfo -F vermagic "$out/rust_pinwheel_pin.ko")"
if [ "$got" != "$want" ]; then
  echo "STOP: vermagic is '$got', wanted '$want'. Do not load this module." >&2
  exit 1
fi
git -C "$here" log -1 --format='built from commit %h' || true
sha256sum "$out/rust_pinwheel_pin.rs" "$out/rust_pinwheel_pin.ko"
echo "OK: $out/rust_pinwheel_pin.ko matches the kernel"
