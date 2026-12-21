# Run plan: OLMoE pin arms with and without the release valve

Written 2026-12-04 and amended 2026-12-05 (section 9), before any hardware run. Status: executed, see the entries of 2026-12-06 and 2026-12-07 in `docs/research-log.md`. Raw runs are in `experiments/hardware-evaluation/data/`. Results are not repeated here.

## 1. The one question

Is the kernel's release valve worth having, compared with doing the same thing from userspace?

Both sides pin the experts they think are most likely to be used. The only difference is what happens when that guess is too big for the memory cap:

- Plain pins (userspace only) stay pinned. Too many of them starve everything else, and speed drops below stock.
- Group-bound pins (the kernel mechanism) are handed back by the shrinker, lowest probability first, when the cgroup runs short.

So the test is a budget the policy is allowed to over-protect, with and without the valve.

**Pre-registered hypotheses** (written before any run, so the result cannot be bent to fit):

- H1. At a sensible budget (465 MiB, about 120 experts) valve and no valve are about equal. The valve is rarely needed.
- H2. At an over-large budget (930 MiB, about 240 experts) the no-valve arm is clearly slower than stock, and the valve arm recovers most of the loss.
- H3. The best group arm is at least as fast as the best plain static pin.

**What counts as failure.** If the valve arm is not better than the no-valve arm at 930 MiB, the valve adds nothing on this workload. Report that as a limited or negative result. Nothing else in the evaluation depends on it.

The replay model says pinning by order of use makes OLMoE 2.16x worse and that 16 experts a token ahead (930 MiB) costs 1.73x the faults. So H2's first half (no-valve is bad at 930) is already expected from the model. The new, unmeasured part is whether the valve rescues it.

## 2. The arms

All at the hardware evaluation setting: OLMoE Q4_K_M, cap 1254 MiB, 120 tokens, prompt p00, 3 repetitions each, `TAG=official`.

| Arm | What it does |
|---|---|
| S | Stock. No pinning. |
| P | Best plain static pin: dense weights plus the experts used most often on *other* prompts, to the same MiB as the 465 budget. Built from held-out routing so it cannot cheat by having seen p00. |
| D465, D930 | Dynamic policy from userspace: every token, pin the top experts by live probability (decayed count of use, 0.9 per token) up to the budget. Plain pins, no valve. |
| G465, G930 | Same policy, same budgets, but the pins are group-bound, so the shrinker can hand them back. |

Six arms, 18 runs, repetitions as the outer loop, about 2 minutes each, so about 40 minutes of machine time plus cold-cache preparation.

**Same kernel for every arm, including stock.** The earlier OLMoE data is from the stock kernel 7.0.0-44 (GCC build). The module only loads into the custom `7.0.0-38-generic+pinwheel` kernel (Clang build). The watcher study already found the two build flavours differ in speed, so none of the old numbers can be reused as a baseline. Every arm is rerun on the custom kernel.

**What this is not.** The simulated `freq` policy evicts the lowest-probability expert whole. A module cannot reorder the page cache, so D and G approximate it by pinning the highest-probability experts and leaving the rest to the normal LRU. That is a different policy and the write-up must say so.

## 3. What gets built first (no sudo, no reboot)

Each item has a gate. Nothing touches the real machine until all of them pass.

| # | Item | Gate |
|---|---|---|
| B1 | **Controller client** (`controller/pinwheel_ctl.c`). Its own read-only mapping of the model file (it pins the same page-cache pages llama.cpp uses, as the earlier QEMU test showed). Registers the 1,024 expert groups from `expert_map_olmoe.csv`, tails the routing log, keeps decayed counts, writes probabilities through the channel, pins and unpins to follow the budget. Arm flag selects plain or group-bound pins. | Works in QEMU against a synthetic routing log, with a cgroup limit, on the debug kernel. |
| B2 | **Release feedback.** Today userspace cannot tell the kernel released a group. Without it the controller would re-pin a released group next token, and a re-pin that finds the pages evicted reads 3.9 MiB from disk, so the valve and controller would fight. Add one ioctl returning "groups released since last call". | Unit test in QEMU. Re-pin loop shown not to oscillate. |
| B3 | **Runner integration** (`ARM=`, `BUDGET_MIB=` in `record_run.sh`). The controller must join the model's cgroup (a watcher outside the cgroup already caused a wrong result once, `research-log.md` 2026-11-01), and the run card must record it. Also: verify the model file is cold with `fincore` before every run, capture the kernel log of release events, record the arm in the card. | A dry run records `controller_cgroup_colocated: yes` and a cold file. |
| B4 | Held-out frequency list for arm P. | Built from other prompts only. |
| B5 | **Predict first.** Run the simulator on the D and G arms (top experts by live probability pinned, rest LRU, with and without a valve) and record the predicted faults per token before any official run. Predicted-versus-measured is the strongest result this plan can produce. | Predictions written down before any official run. |
| B6 | Confirm the controller sees routing live. `--log-experts` flushes after every row (read from the patch), so it should, but this is checked in a test and not assumed. | Controller sees rows within one token. |

The controller must use the same decay and probability function as the simulator policy.

## 4. The real-machine stages

Every stage has a go/no-go. Stop at the first no-go.

| Stage | Where | Needs | Gate |
|---|---|---|---|
| R0 | Normal boot (7.0.0-44) | No sudo. Build the new module in the 7.0.0 source tree after backing up its old module and source. | `modinfo` vermagic is exactly `7.0.0-38-generic+pinwheel SMP preempt mod_unload modversions`. If it differs by a character, stop. |
| R1 | Boot | Sudo | One-time boot into the custom kernel with `grub-reboot` (see section 5). `uname -r` shows `+pinwheel`. |
| R2 | Custom kernel | Sudo | `insmod`, `/dev/pinwheel-pin` appears, make it usable by the user for this session only. |
| R3 | Custom kernel | None | The QEMU test programs run unchanged on the real kernel: DoS caps, group caps, channel, shrinker, and the cgroup tests using a real `systemd-run` scope. Kernel log clean. This is the first time the module meets the real kernel and real nested cgroups. |
| R4 | Custom kernel | Sudo (cache drop) | **Calibration, one run only:** G930. Read the release log. Does the valve fire at all? How often per token? Does it oscillate? Decide here whether the whole plan is meaningful before spending 40 minutes. |
| R5 | Custom kernel | Sudo | Official sweep, 18 runs. |
| R6 | Back to normal | Sudo | `rmmod`, reboot (without `grub-reboot` it boots the default 7.0.0-44), confirm `uname -r`. |

## 5. Safety rules (the same ones as every earlier kernel step)

- The custom kernel is booted with `grub-reboot`, which is one-time. If anything hangs, a power cycle returns to the normal kernel. Never change the default boot entry.
- The exact menu entry name is read from the system first (`sudo grep -E "menuentry|submenu" /boot/grub/grub.cfg | grep pinwheel`), not guessed.
- Before booting: on AC power, work saved, `sync`, browser and editors closed. A kernel panic can lose unsynced files.
- The module's behaviour inside reclaim was tested in QEMU on a kernel with lockdep, KASAN and sleep-in-atomic checks. The custom real kernel has none of those checks, so a bug there would show as a freeze or panic and not as a polite warning. That is why R3 runs before any model.
- The device is made world-usable only for the session (`chmod`), reset by the reboot.
- `~/initramfs/init` is not touched by any of this.

## 6. Decision rules for reading the result

Decided now, applied mechanically afterwards:

- A difference counts only if it is larger than the spread of the 3 repetitions of the arms compared (the watcher study lesson: 4.17 against 4.05 to 4.19 was noise).
- A run counts only if its card shows controller and model in the same cgroup, a cold file at the start, peak under the cap, AC power.
- Report tok/s, major faults and MiB read per token, plus release events per token for G.
- If an arm misbehaves (not a clean negative, an actual defect), fix it and rerun that arm in full, never cherry-pick runs.

## 7. Known gaps this plan does not close

- Only OLMoE and only one prompt (p00). Routing differs per prompt, so a win here is not yet a general claim.
- The valve fires when reclaim is already struggling. If it fires too late to help, that is the finding, not a bug in the plan.
- The module has not been compiled against the 7.0.0 tree yet, only checked for the interfaces it uses. R0 is where that is settled.
- The shipped channel is one packed slot per group, not the full v0 ring entry. "Also fetch" does not exist in the kernel.

## 8. Order of work

1. Build B1, B2, B3, B4 and B6 and test them in QEMU. No hardware is involved.
2. B5 (the prediction) is done in parallel.
3. When every gate is green, run R0, then R1 to R6 one stage at a time, checking each gate's output before the next stage.

Time at the keyboard: about 1 to 1.5 hours, mostly waiting between stages.

## 9. Amendment, 2026-12-05, written before any hardware run

Sections 1 to 8 are left as written. Where this section differs, this section applies.

**A correction.** B6 says `--log-experts` flushes after every row. That was wrong: the patch buffered 1 MiB and flushed at exit, so the controller would have seen no routing during a run. The patch now flushes, `llama-completion` has been rebuilt, and the sweep script stops if a controller arm saw fewer than 100 tokens.

**Why the arms changed.** A rehearsal of the whole experiment in a VM (same kernel, module, binary, model, cap and prompt; see `research-log.md` 2026-12-05 and `results/vm-rehearsal/`) showed that arm P differs from arms D and G in two ways at once: it locks the dense weights, and it chooses experts. The new arms separate the two.

**Arms, 11 x 3 reps = 33 runs, about 50 minutes.**

| Arm | Budget (MiB) | From |
|---|---|---|
| S, P465, D465, G465, D930, G930 | as in section 2 | the original plan, unchanged |
| P242 | 242 | new: dense weights only |
| H58 | 242 + 58 | new: dense weights locked, plus experts chosen live (plain pins) |
| D300, G300 | 300 | The budget the replay model favours |
| A465 | 465 | The controller lowers its budget after a release |

Arm V (back-off with the valve counting pages) is not run on hardware. In the VM it pinned almost nothing and behaved as stock, as A does.

**Expected outcomes, from the VM, written before the hardware runs.**

- E1. P242 is faster than S. P465 is not.
- E2. H58 is not faster than P242.
- E3. D300, D465 and D930 are slower than S, more so as the budget grows.
- E4. G465 and G930 are faster than D at the same budget, and still slower than S. G300 is not faster than D300.
- E5. A465 equals S within the spread.

H1 to H3 are judged as written in section 1, with "best plain static pin" in H3 read twice: against P465, as planned, and against the best of P242 and P465. The decision rules of section 6 are unchanged.

**Stages as they now stand.** R0 is done (`controller/build_for_real_kernel.sh`). R1 as in section 4. R2 to R6 are `runner/sweep_olmoe_arms.sh` (`setup`, `tests`, `calibrate`, `sweep`, `finish`). R3 runs only the group registration, probability channel and pin-limit tests on the real machine. The shrinker and cgroup tests drive a machine out of memory on purpose; they passed on this kernel image and module file under KVM and are not run on the desktop. The calibration passes if the controller saw the tokens and released is above 0.
