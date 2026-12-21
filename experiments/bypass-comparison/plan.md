# Run plan: what a bypass system gives up

Written 2026-12-07, before any run. Status: nothing in it has been run yet. Results go in `experiments/bypass-comparison/data/bypass/`, `experiments/bypass-comparison/results/bypass_runs.csv` and `docs/research-log.md`, not here. Normal kernel, no module. `./runner/sweep_bypass.sh sweep`.

## 1. Why

Everything in the thesis works with the kernel: the model file is memory mapped, the page cache is the cache, and a lock only protects the pages that every token reads. The alternative is a system that bypasses the kernel's cache and manages its own memory (llama.cpp's `--load-mode dio` reads the file with direct I/O into private memory). measures three things the kernel path gives that the bypass does not: memory can be taken back, a second process can share the same model memory, and a restart is fast when the file is still cached.

## 2. Design

OLMoE (file 4,018 MiB), prompt p00, greedy, seed 1, the same flags as every run (6 threads on cores 0,2,4,6,8,10, `--no-repack`, context 1024). Three arms: **S** stock (mmap), **P** mmap with the 242 MiB dense lock of (mlock inside llama.cpp, no module needed), **B** bypass (`--load-mode dio`). Cold cache before every run (the cold-file rule), reps are the outer loop, 3 reps. 42 runs, about an hour.

**E1, memory taken away mid-run.** Cap 5,022 MiB (125% of the file) at the start, so every arm fits. When the model has produced about 50 tokens, the cap is lowered to 1,254 MiB (31% of the file) while the model keeps running, 150 tokens. A control with no shrink at 5,022 MiB gives each arm's undisturbed speed. S, P and B, shrink and control, 3 reps: 18 runs. Recorded: exit status, tokens per second, how long the cap change took, the cgroup's OOM kill count, peak memory.

**E2, two processes, one model.** Two copies of the model start together in one 6,027 MiB cgroup (150% of the file), 3 threads each, 60 tokens. S and B only, 3 reps: 6 runs. Recorded: both exit statuses, both speeds, peak memory, OOM kills.

**E3, restart time.** No cap pressure (6,027 MiB). One token, wall time of the whole process (load and first token). Each rep: drop the cache and run (cold), then run again at once (warm). S, P and B, 3 reps: 18 runs.

## 3. Expected outcomes, written before the runs

From the kernel's behaviour (lowering `memory.max` makes the kernel reclaim page cache, and kills a task in the cgroup when the memory cannot be reclaimed, which private memory without swap cannot):
- X1. S survives the shrink in every run (exit 0) and is slower than its control.
- X2. P survives the shrink in every run and is slower than its control. The 242 MiB it locked is small enough to stay.
- X3. B does not survive: in every shrink run it is killed (OOM kill count above 0, no exit 0), since 4 GiB of private memory cannot fit in 1,254 MiB and there is no swap.
- X4. In E1 the controls all exit 0, and S and P are not slower than B by more than the spread (the bypass has no speed edge when the memory is plentiful).
- X5. E2: both S processes exit 0 and peak memory stays below 1.3 times the file size. At least one B process is killed in every rep, since two private copies (about 8.6 GiB) cannot fit in 6,027 MiB.
- X6. E3: a warm restart is at least 3 times faster than a cold one for S and for P. For B warm is not faster than cold by more than 1.3 times, because direct I/O reads the disk every time and does not use the cache.

Reported either way. A surprise (for example B surviving the shrink) is a finding.

## 4. Limits

One model, one prompt, one cap pair, one laptop. The shrink moment is "about 50 tokens" (decided by how much text the model has written), not an exact time. `dio` is one kind of bypass (a user-space cache with its own policy was not built). Swap is off in every cgroup, so a private-memory system that could swap would survive the shrink and slowly: that is a different system, not measured.
