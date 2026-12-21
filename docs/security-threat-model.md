# Threat model of the pin module

This covers `/dev/pinwheel-pin`, the kernel module in `controller/rust_pinwheel_pin.rs`. It is about what a local user of the machine can do to another user of the device. It is not about the page-cache timing leak, which is a separate result (`experiments/hardware-evaluation/plans/security-and-neighbour.md`, section 1).

## What the module is, and who is trusted

A misc device. Any process that can open it can pin pages of its own address space, register groups of byte ranges, move the shrinker's valve, and map the probability channel. The module checks no uid and no capability anywhere except where this document says so. **The file mode of the device node is the access control.** A freshly loaded module creates a root-only node (the misc options carry only a name). The sweep scripts run `chmod 666` on it so that the controller can run without sudo. That is fine on a single-user research machine and wrong on a shared one. On a shared machine give the node to one group (`chown root:pinwheel`, `chmod 660`) and put only the controller's user in it.

Trusted: root, the kernel, and every user who can open the node.
Not trusted: a local user who can open the node but is not the controller's user (the test plays `nobody`), and the model process being served.

## Findings

Found by reading the module before hardening it, then shown by `controller/pin_security_test.c` run in a VM on the real custom kernel with the module as measured in (sha256 prefix `0d146714fa4d0a07`). Logs: `experiments/hardware-evaluation/results/module-security/`.

| # | What a second user could do | Before | After |
|---|---|---|---|
| F1 | Unregister a group that another file registered. That also drops the other file's pins on it and zeroes its probability slot. | allowed | refused (`EPERM`) |
| F2 | Switch the shrinker's valve to page counting (`PINWHEEL_VALVE`). One pass of reclaim then drains every client's pins. | allowed | refused (`EPERM`) |
| F3 | Map the probability channel read-write and read or overwrite any group's slot. The channel is one set of pages shared with every opener, on purpose. | allowed | allowed, **not fixed** |
| F4 | Pin up to the device-wide 1 GiB cap, so that another user's pin gets `EDQUOT`. | allowed | allowed, **not fixed** |

### What the fix is

Two checks, both in the ioctl path only, not in any path the measurements exercise per token:

* **F1.** Every group records the open file that registered it (`registrant`). Unregistering needs to be that file, or a task with `CAP_SYS_ADMIN`. A group whose registering file was closed has no registrant and any opener may unregister it, because groups are meant to outlive one controller process (a restarted controller must be able to clean up).
* **F2.** Changing the valve to a value it does not already have needs `CAP_SYS_ADMIN`. Setting the value it already has is allowed, so an unprivileged controller that asks for the default (page counting off) still works. The `V` arm (page counting) needs a controller run by root.

The test also checks that the things which must keep working still do (controls C0 to C4): a user registers and unregisters its own group, root can remove anyone's group, setting the valve to its current value works, an orphan can be cleaned up.

### What is not fixed, and why

* **F3 channel isolation.** The channel is a single shared-memory array so that controllers update probabilities without a syscall. Any opener can read and write every slot. Per-opener channels would cost the property that made the channel worth building. Consequence: an untrusted opener can poison priorities (make groups look unlikely or likely) and so degrade the controller's choices. It cannot read model data through it and cannot pin or unpin anything with it. Mitigation is the file mode above.
* **F4 pin cap.** The 1 GiB device-wide cap and the 256 MiB per-file cap bound the damage to the machine, and pins are released when the file closes, so nothing outlives a killed client. Per-user accounting would need a uid on every pin and a place to hold the limits. `RLIMIT_MEMLOCK` is not used by this module. Mitigation is the file mode above.
* **Local denial of service by an authorised user** (pinning memory the model needs, registering 4096 groups) is bounded by the caps and by the device mode, not prevented.

## What was not looked at

* A malicious pin list or tensor map. These are produced by our own scripts from a model file and are trusted input.
* The kernel patches themselves (`CONFIG` changes, tracepoints) and the recorder, which needs root by design.
* Side channels other than the one in `security-and-neighbour.md`.
* Memory safety of the module beyond what the Rust type system and the existing tests give. A real review by someone outside the project has not been done.

## Hardened module vs the measured module

All and model-study hardware numbers come from the module as first built (sha256 prefix `0d146714fa4d0a07`, source at commit `aab5fef`). The hardened module (source in this repo from the commit that adds this file) changes no code on the per-token path. It was checked in a VM on the same kernel image: the security test, the three module test programs, and rehearsal runs of S, G465, D465 (as the controller user) and V465 (as root) all pass and show the same behaviour (shrinker releases, no pin failures, no kernel log trouble). It has **not** been re-measured on hardware. The hardware sweeps keep using the measured binary on purpose, so that the numbers in the thesis come from one binary. Build the hardened one into a separate directory (`controller/build_for_real_kernel.sh KERNEL_TREE OUT_DIR`) and do not overwrite the measured one.

To reproduce: `runner/vm/security_test.sh open MEASURED.ko` and `runner/vm/security_test.sh hardened HARDENED.ko`.
