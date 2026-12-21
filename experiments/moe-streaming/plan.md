# MoE streaming: a 26B mixture-of-experts model on an 8 GB budget

Written 2026-12-14, about 04:20, before the runs in `run_moe.sh`. Smoke-test numbers below come from short runs (16 to 40 tokens) used to build and check the tools, and are not results.

## Question
Gemma-4-26B-A4B (17,035 MB Q4_K_M file, 30 layers, 128 experts, 8 picked per token per layer) needs about 1 GB of expert weights per token if nothing is cached. Under a 6 GiB memory limit (an 8 GB machine minus the OS) and a 4 GiB limit, how fast can it decode on stock Linux, and how much do three changes help:

1. **Lock** every non-expert tensor (1,802 MiB: attention, shared MLP, router, embedding, which is also the output layer).
2. **Hint**: right after the router picks, `madvise(MADV_WILLNEED)` the picked experts that are not fully cached, from 8 helper threads, in 128 KiB pieces. One WILLNEED is capped at the device readahead size (128 KiB on this NVMe), so one call per expert would fetch only its first 128 KiB. Output unchanged.
3. **Router bonus** (`--moe-bias x`): in decode, each of the top 8 + 16 router candidates gets `x` times the share of its pages in the page cache added to its logit. The mixing weights of the picked experts are then restored to the model's own probabilities, so only *which* experts run changes. This changes the output.

## Mechanism check (done before the plan, `controller/expert_io_bench.c`)
Random routing replayed on the real file, cold: page faults from 6 threads 1,713 MiB/s, WILLNEED of all picked experts first 2,344 MiB/s (1.37 times), pread from 6 threads 1,777 MiB/s. Faster reading alone is worth at most about 1.4 times. Reading less (a higher cache hit rate) is the only large lever.

## Arms
S0 stock. S stock with `--moe-map` (measurement callback only, same as every arm below). H hint. K lock. KH lock + hint. KHB1, KHB2, KHB4, KHB8 lock + hint + bonus 1, 2, 4, 8. HB4 hint + bonus 4 without lock.

## Runs
Speed: 128 tokens, greedy, chat-formatted prompt, cold file (posix_fadvise DONTNEED, checked with fincore), `--no-warmup`, 6 threads on 6 cores.
- 6144 MiB: prompt p00 × 3 repetitions, prompts p01 and p02 × 1, every arm.
- 4096 MiB: p00 × 2, every arm.
- Trace runs (router log on) for S and KHB4, kept out of the tables.

Quality: the unchanged model answers p00, p01, p02 (up to 900 tokens). Each arm is teacher-forced on that text one token at a time (`-ub 1`, so routing and the cache behave as in generation): mean KL divergence from the unchanged model and top-1 agreement over tokens 256 to 511. KH has no bonus and must give a KLD of about 0 (method check).

## Predictions
- S0 at 6144 MiB: 2 to 4 tok/s.
- H about 1.1 to 1.3 times S0, identical text. K at most 1.1 times. KH 1.2 to 1.4 times.
- KHB4 at 6144 MiB: 1.6 to 2.2 times S0. Bonus 8 faster still, worse quality.
- 4096 MiB: all slower, bonus gains larger in ratio.
- Quality: KLD grows with the bonus. Bonus 1 below 0.05 mean KLD and at least 95% same top token. Bonus 4 between 0.05 and 0.3.

## Pass or fail
- The no-change claim holds if H and KH print the same text as S0 on every prompt and cap.
- "Large win at small cost" holds if some bonus gives at least 1.5 times S0 at 6144 MiB with mean KLD at most 0.05 and at least 95% same top token on all three prompts. For scale, Q4_K_M against the full-precision model is commonly a KLD of a few hundredths.
- If no bonus meets both, the result is the speed against quality curve, reported as measured.

## Added after the planned runs (06:57, 14 Dec)
- The quality runs showed bonus 0.5 as the only one near the quality bar, but bonus 0.5 had no speed runs. KHB0.5 speed runs were added after seeing the results, same list as the other arms. They are not part of the plan above.

## Known limits before running
- No eBPF recorder and no `drop_caches` (no sudo overnight). Cold start is per file. Decode reads come from the process's own `/proc/self/io`. The official rerun is `OFFICIAL=1 ./run_moe.sh speed`, which goes through `runner/record_run.sh` (sudo).
- This llama.cpp build gives nonsense perplexity from the second chunk on for Gemma 4 (1.06 on chunk 1, about 800 on chunk 2, smoke test), so only the first 512-token chunk of each text is scored.
- KLD on the model's own greedy answers measures closeness to the unchanged model, not task accuracy.
- One model, one machine, one drive.
