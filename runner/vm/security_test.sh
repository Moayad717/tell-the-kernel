#!/usr/bin/env bash
# security_test.sh - the module's access checks, in a KVM virtual machine on the REAL custom
# kernel image. Nothing on the host is touched, no sudo.
#
# usage: runner/vm/security_test.sh open|hardened MODULE.ko
#   open      the module as measured in shows what a second, unprivileged user can do.
#   hardened  the module with the access checks: the same test must now be refused, and the
#             ordinary tests of the module (group registration, probability channel, pin cap)
#             must still pass.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
clones="${CLONES:-$HOME/Documents/VSCode-Projects/Clones}"
tree="$clones/linux-7.0.0-38-src"
mode="${1:?open or hardened}"
ko="${2:?path to the module .ko}"
work="$clones/pinwheel-vm"
[ -f "$ko" ] || { echo "no module at $ko" >&2; exit 1; }
[ -r /dev/kvm ] || { echo "/dev/kvm not accessible" >&2; exit 1; }

root="$work/secroot"
rm -rf "$root"
mkdir -p "$root"/{bin,dev,proc,sys}
cp "$HOME/initramfs/bin/busybox" "$root/bin/"
cp "$ko" "$root/rust_pinwheel_pin.ko"
for t in pin_security_test group_registration_test prob_channel_test pin_dos_test; do
  gcc -O2 -static -o "$root/$t" "$repo/controller/$t.c"
done
cat > "$root/init" << GUEST
#!/bin/busybox sh
B=/bin/busybox
\$B mount -t proc none /proc
\$B mount -t sysfs none /sys
\$B mount -t devtmpfs none /dev
\$B echo "VM kernel=\$(\$B uname -r)"
\$B insmod /rust_pinwheel_pin.ko || { \$B echo "VM-ERROR insmod"; \$B poweroff -f; }
/pin_security_test $mode --cap-test
echo "exit: \$?"
if [ "$mode" = hardened ]; then
  for t in group_registration_test prob_channel_test pin_dos_test; do
    echo "=== \$t"
    /\$t > /tmp_\$t.log 2>&1
    echo "exit: \$?  (\$(\$B grep -ci 'fail' /tmp_\$t.log) lines with fail)"
    \$B grep -i 'fail' /tmp_\$t.log | \$B head -5
  done
fi
\$B dmesg | \$B grep -E 'BUG:|WARNING:|Oops|use-after-free' && echo "KERNEL TROUBLE" || echo "kernel log clean"
\$B rmmod rust_pinwheel_pin && echo "rmmod ok"
\$B poweroff -f
GUEST
chmod +x "$root/init"
(cd "$root" && find . | cpio -o -H newc 2> /dev/null | gzip -1 > "$work/secroot.cpio.gz")

taskset -c 0,2,4,6 qemu-system-x86_64 -enable-kvm -cpu host -smp 4 -m 3G \
  -kernel "$tree/arch/x86/boot/bzImage" -initrd "$work/secroot.cpio.gz" \
  -nographic -no-reboot -append "console=ttyS0 panic=1 quiet" 2>&1 |
  grep -a --line-buffered -v "^\[ *[0-9]*\.[0-9]*\] "
