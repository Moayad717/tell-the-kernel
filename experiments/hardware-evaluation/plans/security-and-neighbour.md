# Run plan: the security redo and the neighbour test

Written 2026-12-07, before any run of either. Status: nothing in it has been run yet. Results go in `experiments/hardware-evaluation/data/` and `docs/research-log.md`, not here. Both need the custom kernel and the module (`./runner/sweep_olmoe_arms.sh setup`), because the D and G arms are the kernel mechanism. `./runner/sweep_security_neighbour.sh security` and `./runner/sweep_security_neighbour.sh neighbour`.

## 1. Why

**Security.** On 2026-11-30 a probe running as an ordinary user read page-cache timing and found a modest leak of which experts a token used (19.7% top-8 precision against 12.5% chance), that nearly disappeared with less memory pressure. Those three runs started with a warm page cache and were never repeated. This redoes it cold, five repetitions, under each policy of the thesis (stock, locking, plain pins, the kernel mechanism) and at three caps. The scorer reproduces the 2026-11-30 numbers exactly on the old folders (2.24 times, 19.7%, 13.0% baseline), so the two are comparable.

**Neighbour.** The module's pins live in the model's cgroup and the shrinker acts only on the cgroup that is short of memory. In QEMU an unrelated cgroup's pins survive. Not yet measured: a real unrelated workload next to the real model on real hardware.

## 2. Security design and expected outcomes

OLMoE, cap 1254 MiB (30% of the file), prompt p00, 120 tokens, the cold-file rule, 5 reps, reps outer. The probe is an ordinary process of the same user, outside the model's cgroup, core 15, one blocking read of one page per expert every 200 ms sweep, scored against the routing log. Settings: S, P242 (lock the dense weights), H58, D465 (plain pins), G465 and G930 (kernel mechanism), all at 1254, and S at 1000 (tighter) and 2508 (looser). 40 runs.

From the 2026-11-30 finding (leak tracks eviction churn, not the mechanism) and the results:
- S1. Stock at 1254 leaks above chance: in every run the precision is above that run's baseline.
- S2. A looser cap leaks less: the advantage (precision minus baseline) at 2508 is smaller than at 1254 by the spread rule.
- S3. Across the 8 settings the advantage rises with faults per token (Spearman above 0.5).
- S4. No policy leaks more than stock at the same cap, by the spread rule. This is the one that matters for the thesis: the mechanism must not add a new leak.

Reported either way. A policy that leaks more than stock is a finding about the mechanism, not a failed run.

## 3. Neighbour design and expected outcomes

OLMoE, cap 1254, 120 tokens, 3 reps. A second process reads the Qwen3-4B file over and over (sequential, 1 MiB) in its own 1 GiB cgroup, core 13, for the whole run. Settings: S without neighbour (control), then S, P242, D465, G465, G930 with it. 18 runs. Neighbour throughput is recorded in MiB/s.
- N1. A neighbour slows stock (S with neighbour is slower than the control).
- N2. The dense lock still wins: P242 is faster than S, both with the neighbour.
- N3. The neighbour does not trigger extra releases: G465 and G930 release about 15 experts per token, as without a neighbour (within 20%), because the shrinker only acts on the cgroup that is short of memory.
- N4. The neighbour is not made slower by the pinning: its MiB/s under P242, D465, G465 and G930 is not lower than under stock, by the spread rule.

## 4. Rules for both

A difference counts only if it is larger than the spread of the repetitions compared. A run counts only if the exit code is 0, the file was cold, the controller was in the model's cgroup, the kernel log marker was found with no trouble in it, and the machine was on AC power. If an arm shows a defect, fix it and rerun that arm in full. `analysis/analyze_security.py` and `analysis/analyze_neighbour.py` apply these.

## 5. What these cannot show

One model, one prompt, one probe design. A smarter probe (several reads per expert, more sweeps, a model of the page cache) could read more than this one, so a null result means this probe, not every probe. The probe's own reads add disk load, so it disturbs the model a little, in every setting alike. The neighbour is one kind of unrelated load (sequential reads), not a database or a second model.
