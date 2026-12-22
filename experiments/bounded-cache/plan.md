# Run plan: the lock against a bounded-cache bypass

Written 2026-12-22, before any code or run, and extended (sections 7 to 9) before each new arm's code or runs. Status: run on 2026-12-22 (118 runs, research log entry of that date). Sections 1 to 9 are kept as written before the runs. Results go in `experiments/bounded-cache/data/`, `experiments/bounded-cache/results/` and `docs/research-log.md`, not here.

## 1. Why

The bypass comparison (`experiments/bypass-comparison`) tested the simplest private-memory design, llama.cpp's `--load-mode dio`, which holds the whole model in private memory. Real bypass systems (FlexInfer, PowerInfer-2, the llama.cpp direct-I/O proposal) keep a bounded private cache instead and stream the rest with large parallel direct-I/O reads. FlexInfer attributes most of its gain over mmap (2.6 to 3 times) to that read path. So the open question is speed: at the same cap, how fast is a fair bounded-cache bypass against the order-of-use lock?

## 2. Design

Same setup as the six-model study (`experiments/hardware-evaluation/plans/model-study.md`): cap 70% of the file, prompt and flags as there, greedy, seed 1, 6 threads, `--no-repack`, context 1024, cold file before every run, reps the outer loop, 3 reps.

| Model | File | Cap | Tokens |
|---|---|---|---|
| TinyLlama 1.1B | 637 MiB | 445 MiB | 120 |
| Qwen3-8B | 4,794 MiB | 3,355 MiB | 40 |

Arms:
- **S**, stock mmap.
- **K**, the lock: K list, 75% of the cap (333 and 2,516 MiB), as in the six-model study.
- **B**, bounded-cache bypass, built in llama.cpp for this study (`--bc-*` flags, no kernel change):
  - A **resident set**: the first R MiB of the same K list (order of use), read once with direct I/O into private memory and kept.
  - A **stream set**: every other weight tensor, read with direct I/O (`O_DIRECT`, 4 KiB aligned) by T threads into one of two private layer buffers, one layer at a time. While layer i computes, layer i+1 is read into the other buffer. Pointers are switched at the layer boundary through the scheduler's eval callback. Embedding rows are read only for the tokens in the batch.
  - The model file mapping is never touched after the switch, and its page cache is dropped (`POSIX_FADV_DONTNEED`) before the first token.
  - R is the largest value that keeps the run's peak memory at least 24 MiB under the cap, found in calibration (section 3). T is chosen in calibration from 1, 4 and 8.

Recorded per run: tokens per second (llama.cpp's decode timing), exit code, peak memory (`memory.peak`), OOM kills, the run card, and for B the bytes read by the stream threads per decode token (counted in the code) and `/proc/<pid>/io` `read_bytes` as a cross-check. The recorder's page-cache counters do not see direct I/O, so for B read per token comes from the code's own count.

## 3. Calibration (dev runs, not reported as results)

1. Output identity: B and S on TinyLlama with no cap, same prompt and seed, 40 tokens. The texts must match exactly. If not, stop and fix.
2. For each model at its cap: B with T = 1, 4, 8 at a starting R, one run each, to pick T (fastest) and check memory. Then raise R in steps of 16 MiB (TinyLlama) or 64 MiB (Qwen3-8B) until the peak is within 24 MiB of the cap, and use the last safe value. One run per step.

## 4. Expected outcomes, written before the runs

From the six-model study (K: 4.05 tok/s and 279 MiB/token on TinyLlama, 0.75 tok/s and 2,141 MiB/token on Qwen3-8B, which is 1,130 and 1,610 MiB/s of drive) and the drive's 2,299 MiB/s with 32 readers:

- **Y1, output.** B's text is identical to S's in every run.
- **Y2, memory.** Every B run exits 0 with no OOM kill and a peak under the cap.
- **Y3, reads.** B's read per token equals its stream set per token within 3% (no readahead waste, nothing read twice).
- **Y4, reads against the lock.** On TinyLlama B reads more per token than K (predicted 300 to 380 MiB against 279), because B must keep two layer buffers and leaves no room for the page cache that K also uses. On Qwen3-8B B is within 15% of K (1,820 to 2,460 MiB).
- **Y5, speed.** B is faster than K on both models, by more than the spread of the runs, at 1.0 to 1.6 times K, because its large parallel reads run the drive faster than K's page faults and readahead.
- **Y6, against stock.** B is faster than S on both models.

Reported either way. A miss is a finding.

## 5. Limits

One machine, two dense models, one cap, one prompt. B is one bounded-cache design: a fixed resident set chosen by order of use and layer-at-a-time streaming with one layer of read-ahead. Systems such as FlexInfer add balanced locking and tensor preservation, so B is not a reproduction of any of them. Mixture-of-experts models are not covered: streaming whole layers would read every expert. The costs measured in `experiments/bypass-comparison` (giving memory back, sharing, warm restarts) are not repeated here.

## 6. Changes made during calibration, before any official run (2026-12-22)

Section 4 is unchanged. The changes, and why:

- **Resident set order.** The output layer (and the other tensors outside the layers: the final norm) goes in first, then the K list in order, stopping at the first tensor that does not fit. Reason: the K list puts the output layer last, and streaming it would need two buffers as large as the output layer (487 MiB each on Qwen3-8B, against 117 MiB for a layer). For a dense model every streamed byte is read once per token wherever it sits, so this costs B nothing and saves it two large buffers. `token_embd` is never resident. Its rows are read for the batch's tokens only.
- **Threads and read size.** The T sweep ran with T = 4, 8 and 16 (not 1, 4 and 8) and reads of 512, 1,024 and 4,096 KiB, on TinyLlama with no cap at R = 300 MiB, 60 tokens. All nine settings gave 5.4 to 6.1 tok/s with no order, and the reads ran at about 2.1 GB/s, close to the drive's limit. T = 8 and 1,024 KiB (the defaults) are used.
- **R.** Peak memory was R plus about 90 MiB (TinyLlama) or 425 MiB (Qwen3-8B) at every value tried. By the rule in section 2:
  - TinyLlama: R = 320 MiB (peak 410 of 445; 336 gave 427, within 24 MiB of the cap).
  - Qwen3-8B: R = 2,880 MiB (peak 3,305 of 3,355; the next step, 2,944, would pass the cap).
- **Output identity** (calibration step 1) passed on both models: identical text to S with no cap, at R = 60, 300 and 600 MiB on TinyLlama (40 tokens) and R = 2,600 MiB on Qwen3-8B (40 tokens).
- **The compute branch fix.** llama.cpp's graph carries an input branch it does not run (`ggml_build_forward_select`); the first build read embedding rows for it from uninitialised ids. Nodes without `GGML_TENSOR_FLAG_COMPUTE` are now skipped. This was found by the identity check before any timed run.
- **Y3 as written is true by construction**, because the stream per token is counted from the same layouts that are read. The real check is `/proc/<pid>/io` `read_bytes` per decode token against the code's count.

The calibration runs shared the machine with an upload reading the disk at about 1 MiB/s. The official runs wait for it to finish. S and K are run again in the same session as B, not taken from the six-model study.

## 7. A fourth arm: the lock plus read-ahead hints (KH). Written 2026-12-22, before its code or any run

**Why.** In calibration B was about 1.5 times K, and B's read counts show where the gap comes from:
- On TinyLlama both arms read about the same bytes per token (284 against 279 MiB), so the gap there is read speed: about 1,700 MiB/s for B against 1,130 for K.
- On Qwen3-8B, half the gap is read speed and half is bytes.

B reads ahead of the compute with many requests in flight. K reads through page faults, a few at a time, and the compute waits on each. Ahead-of-time reading does not need private memory: the kernel can be told what comes next. KH tests whether telling the kernel recovers B's read speed while the weights stay in the shared page cache.

**Arm KH.**
- Everything in K: same list, same 75% of the cap locked.
- In addition, a window of W MiB ahead of the compute, along the same list (order of use) and over the unlocked part only, is announced to the kernel with `madvise(MADV_WILLNEED)`. It is split into 128 KiB pieces, the device's readahead and request size (`read_ahead_kb` and `max_sectors_kb` are both 128), and issued by 8 helper threads so many reads are in flight. The compute's position comes from the scheduler's eval callback, like B's layer switch.
- The window wraps around: near the end of one token it already announces the first unlocked tensors of the next.
- No private copy, no `O_DIRECT`, no change to the output.
- W is chosen in calibration, one run each at 8, 16, 32 and 64 MiB on TinyLlama and 64, 128, 256 and 384 MiB on Qwen3-8B, cold file, at the cap; the fastest is used. The unlocked share of the cap left for the page cache is small: about 20 MiB on TinyLlama (less than one layer) and about 400 MiB on Qwen3-8B.

**Expected outcomes.**
- **Z1, output.** KH's text is identical to S's.
- **Z2, Qwen3-8B.** KH is faster than K by more than the spread, at 1.1 to 1.4 times K.
- **Z3, TinyLlama.** Little or no gain: 0.95 to 1.2 times K, because the page cache share is smaller than one layer, so announced pages can be evicted before use.
- **Z4, reads.** KH's read per token is within 10% of K's on Qwen3-8B. On TinyLlama it may be higher (pages read twice).
- **Z5, against B.** B stays faster than KH on both models: the page cache still allocates and reclaims a page for every page read under a full cap, and B reuses two fixed buffers.

KH runs in the same sweep as S, K and B (arms S K KH B within a rep).

**Calibration of KH so far (2026-12-22, dev runs):** WILLNEED hints gave TinyLlama 4.64 tok/s at W = 8 MiB against 4.36 for K (worse from 32 MiB). On Qwen3-8B they gave nothing at 64 MiB (0.77 against 0.77) and were slower from 128 MiB, with the run's reads up from 86 to 143–157 GiB. Read-ahead pages that nobody has touched yet are the first the kernel reclaims under a full cap, so announced pages were reclaimed before use. **Added before any official run:** a second form of the hint, `MADV_POPULATE_READ` (`--hint-populate`), which reads the pages and maps them into the process, so the kernel sees them as used, not as read-ahead. It is calibrated like WILLNEED (TinyLlama 8 and 16 MiB, Qwen3-8B 64 and 128 MiB), and KH uses whichever form and W is fastest per model. Z1 to Z5 are unchanged.

**POPULATE_READ calibration (dev runs):** the reads stayed at K's level (34 and 33 GiB on TinyLlama, 87 and 86 GiB on Qwen3-8B), so nothing was read twice, but the runs were slower than K: TinyLlama 3.00 and 3.39 tok/s at 8 and 16 MiB, Qwen3-8B 0.66 and 0.69 at 64 and 128 MiB. **KH as run:** WILLNEED, W = 8 MiB on TinyLlama and 64 MiB on Qwen3-8B, the fastest of all tried per model.

## 8. A fifth arm: lock, announce the next layer, drop the finished one (KD). Written 2026-12-22, before its code or any run

**Why.** KH showed what keeps the kernel route behind B: under a full cap the kernel must reclaim to make room for every page it reads, and it reclaims the read-ahead pages nobody has touched yet, which are the ones just announced. B avoids this because it decides both what to read and what to discard. KD gives the kernel both decisions, with no private copy.

**Arm KD.**
- **Lock** with the pin code as in K, but more of the cap. The list is the K list with the output layer and final norm moved to the front, the same order as B's resident set (`experiments/bounded-cache/lists/pin_list_<model>_O.csv`). The lock size is chosen in calibration, starting from B's resident size.
- **Next.** The unlocked tensors are streamed by layer, as in B. When the compute reaches the first node of layer L (the eval callback), layer L+1's unlocked ranges are announced with `MADV_WILLNEED` in 128 KiB pieces by 8 helper threads, wrapping into the next token.
- **Done.** At the same moment layer L-1 is finished. Its unlocked ranges are unmapped from the process (`MADV_DONTNEED`) and dropped from the page cache (`POSIX_FADV_DONTNEED`), queued before the announcements, so the next layer finds free room and the kernel never has to choose a victim.
- Weights stay in the page cache, mapped through mmap, the locked part shared with any other process. No `O_DIRECT`.
- Calibration: lock size, one run each at B's resident size and one step below (TinyLlama 288 and 320 MiB, Qwen3-8B 2,752 and 2,880 MiB), and read-ahead depth 1 and 2 layers at the better lock. The fastest is used.

**Expected outcomes.**
- **D1, output.** KD's text is identical to S's.
- **D2, against the lock.** KD is faster than K by more than the spread on both models: 1.2 to 1.5 times K on TinyLlama, 1.3 to 1.7 times on Qwen3-8B.
- **D3, against B.** KD reaches 0.75 to 1.0 times B's speed on both models. B keeps an edge from mapping cached pages into the process and allocating a page for every page read.
- **D4, reads.** KD's read per token is within 10% of B's stream per token at the same resident size (same bytes, nothing read twice).

**Limit.** Dropping a finished layer from the page cache also drops it for any other process using the same file. A shared deployment would drop it only from its own mapping. That form is not tested here.

KD runs in the same sweep (arms S K KH KD KDS B within a rep; KDS is KD with the share-safe drop, added below).

**KD calibration (dev runs, 2026-12-22):** all with text identical to K and no hint or drop errors.

| Model | Lock | Depth | tok/s | Read in the run |
|---|---|---|---|---|
| TinyLlama | 288 | 1 | 5.58 | 37,831 MiB |
| TinyLlama | 320 | 1 | 6.92 | 34,088 MiB |
| TinyLlama | 320 | 2 | 4.45 | 39,411 MiB |
| Qwen3-8B | 2,752 | 1 | 1.16 | 76,896 MiB |
| Qwen3-8B | 2,880 | 1 | 1.16 | 73,371 MiB |
| Qwen3-8B | 2,880 | 2 | 0.56 | 134,329 MiB |

Depth 2 announces more than the room left and is reclaimed again, as KH was. **KD as run:** depth 1; lock 320 MiB (TinyLlama) and 2,880 MiB (Qwen3-8B). On Qwen3-8B the two locks tied in speed, and 2,880 was taken because it read less, which is also B's resident size.

**Share-safe drop, added before any official run (2026-12-22).** KD's drop (`MADV_DONTNEED`, then `POSIX_FADV_DONTNEED`) never touches the locked part or pages another process has mapped, but it removes streamed pages another process has not reached yet. That costs the other process speed (it must read them again), never correctness. A second form, `--kd-pageout`, drops the finished layer with `madvise(MADV_PAGEOUT)` instead. The kernel evicts only pages that no other process maps, so a shared file keeps its shared pages. It is calibrated at KD's settings (one run per model). The faster form is used for KD, and a tie (within 5%) goes to the share-safe form. D1 to D4 are unchanged.

**Share-safe calibration (dev runs, 2026-12-22, alternating forms, text identical to K in all, no drop errors):**
- TinyLlama: KD 5.14, 6.64 and 6.81 tok/s; `--kd-pageout` 5.93 and 6.25.
- Qwen3-8B: KD 1.11 tok/s (74,033 MiB read); `--kd-pageout` 0.93 (82,325 MiB read). PAGEOUT left some finished pages in place, so the kernel had to reclaim again.

The share-safe form is about 8% slower on TinyLlama and 16% slower on Qwen3-8B, beyond the 5% tie rule, so **KD runs with the DONTNEED + FADV_DONTNEED drop**. Its sharing limit stands as written in section 8 (other processes' mapped pages and the locked part are never dropped). The share-safe form is reported as the cost of full sharing. One TinyLlama KD run (5.14) was well below the others (6.64 to 6.92) while an upload and a browser were running.

**KDS, added to the official sweep (2026-12-22):** KD with `--kd-pageout`, same lock and depth, so the cost of full sharing is measured in the official runs, not only in calibration.

## 9. Follow-up: KD on the other models, a rule instead of tuning, sharing, a second prompt. Written 2026-12-22, before any of its probes or runs

Four weaknesses a reviewer would raise, each answered by one test.

### 9.1 The lock size comes from a rule, not a search

For KD and B the split of the cap is:

    resident (lock or R) = cap - runtime - 2 x largest streamed layer - 24 MiB

`runtime` is everything the process holds besides weights (KV cache, compute buffers, the program itself). It is measured once per model with a probe: B at R = 0 with no cap, 20 tokens. runtime = peak - B's resident set at R = 0 - B's two layer buffers. The 24 MiB margin is the one in B's rule. On the two calibrated models the rule gives 331 MiB (TinyLlama) and 2,906 MiB (Qwen3-8B), against the 320 and 2,880 MiB found by search. That check is after the fact, not a prediction. On the four new models the rule is used with no search at all, the same value for KD's lock and for B's R.

### 9.2 KD on the other four models with the cliff

Qwen3-1.7B, Qwen3-4B, Qwen3.5-4B and Qwen3.5-9B, at the six-model study's cap (70% of the file) and tokens (120, 60, 60, 40).
- **Arms:** S, K (as in the six-model study), KD (depth 1, normal drop) and B (8 threads, 1 MiB reads), 3 reps, reps outer.
- **Lists:** the output-first list, as for KD before. On the three models whose output layer is `token_embd` (tied), `token_embd` goes first.
- **Probe checks:** the probe also checks that B's and KD's text equal S's with no cap (20 tokens) on each model. A mismatch stops the model from entering the sweep.
- **F1, output.** KD's and B's text equal S's in every run.
- **F2, against the lock.** KD is faster than K beyond the spread on all four, at 1.3 to 1.7 times K.
- **F3, against B.** KD is 0.8 to 1.15 times B on all four.
- **F4, against stock.** KD is 2.0 to 3.5 times S on all four.

### 9.3 Two processes on one file

Qwen3-8B. Two copies start together in one cgroup capped at 3,830 MiB: the single cap (3,355) plus one more process's runtime and streaming room (3,355 - 2,880 = 475). Same prompt, 40 tokens each, cold file, 3 reps per arm. Each copy gets 3 compute threads on 3 of the 6 cores the single runs use (cores 0, 2, 4 and 6, 8, 10).
- **KD2:** both copies run KD with the 2,880 MiB lock. The locked pages are the same page-cache pages for both, charged once.
- **KDS2:** the same with the share-safe drop.
- **B2:** both copies run B. Private memory is not shared, so each gets R = (3,830 - 2 x (207 + 234 + 24)) / 2 = 1,450 MiB (runtime 207 from the probe; first written as 1,466 with 191, an estimate from calibration peaks), the rule applied to two processes in the same memory.
- **B2-big:** one run of B with R = 2,880 in both copies, to show what private memory does when it cannot be shared.
- **P1.** KD2 and KDS2 finish with no OOM kill in every run.
- **P2.** B2-big is killed at the cap.
- **P3.** KD2's total speed (sum of both copies) is at least 1.3 times B2's: B2 streams about 3 GiB per copy per token against KD2's 1.6 GiB.
- **P4.** KDS2's total speed is at least KD2's. KDS2 keeps streamed pages the other copy has mapped; KD2 may drop them first.

Recorded per run: each copy's speed and exit code, the cgroup's peak and OOM kills, and both copies' `read_bytes`. A new script, `runner/sharing_test.sh`, does this (record_run.sh runs one process).

### 9.4 A second prompt

TinyLlama and Qwen3-8B with the prompt sweep's q1 ("Explain how a hash table works and give a small example in Python."), arms S, K, KD and B at the settings of sections 6 to 8, 3 reps.
- **Q1.** On each model KD's speed relative to K is within 10% of its ratio on the first prompt.
- **Q2.** KD's and B's text equal S's.

### 9.5 Order

All in `runner/sweep_bounded_cache.sh`, after the section 2 to 8 sweep: `models`, then `prompt`, then `sharing`. Each is resumable. Reported either way.

**Probe results (2026-12-22, `experiments/bounded-cache/probe_runtime.sh`, no cap, 20 tokens):** B's and KD's text equal S's on all six models.

| Model | Cap | Runtime | Largest layer | Rule (lock = R) |
|---|---|---|---|---|
| TinyLlama | 445 | 39 | 27 | 328 (search gave 320) |
| Qwen3-8B | 3,355 | 207 | 117 | 2,890 (search gave 2,880) |
| Qwen3-1.7B | 739 | 171 | 31 | 482 |
| Qwen3-4B | 1,666 | 206 | 61 | 1,314 |
| Qwen3.5-4B | 1,829 | 197 | 71 | 1,466 |
| Qwen3.5-9B | 3,791 | 201 | 136 | 3,294 |

The 331 and 2,906 in 9.1 were estimates from calibration peaks. Measured by the probe, the rule gives 328 and 2,890, within 3% and 0.3% of the searched values. The core sweep keeps the searched values, and the four new models use the rule.
