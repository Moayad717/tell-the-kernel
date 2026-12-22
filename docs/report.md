# Project report

Memory-constrained LLM inference on Linux: why decoding collapses when a model does not fit in RAM, what fixes it, and what does not.

This is the single report for the project. Each section names the experiment folder that holds its raw runs and tables. The dated chronological record of decisions, corrections and retracted results is in [research-log.md](research-log.md). How to repeat any measurement is in [reproducibility.md](reproducibility.md).

## Contents

1. [Summary](#1-summary)
2. [Problem and setting](#2-problem-and-setting)
3. [Method](#3-method)
4. [The cliff](#4-the-cliff)
5. [What Linux does with the model](#5-what-linux-does-with-the-model)
6. [Locking by order of use](#6-locking-by-order-of-use)
7. [Drop behind and fetch ahead from outside the kernel](#7-drop-behind-and-fetch-ahead-from-outside-the-kernel)
8. [Mixture-of-experts models](#8-mixture-of-experts-models)
9. [Seven models](#9-seven-models)
10. [Lock size and other prompts](#10-lock-size-and-other-prompts)
11. [Security and a noisy neighbour](#11-security-and-a-noisy-neighbour)
12. [What a bypass system gives up](#12-what-a-bypass-system-gives-up)
13. [A bounded-cache bypass, and telling the kernel next and done](#13-a-bounded-cache-bypass-and-telling-the-kernel-next-and-done)
14. [Negative and unconfirmed results](#14-negative-and-unconfirmed-results)
15. [Limitations](#15-limitations)
16. [Where things are](#16-where-things-are)

## 1. Summary

When a memory-mapped model is larger than the memory it may use, Linux evicts the page that was used longest ago. Decoding reads every weight in the same order for every token, so that page is the one needed next. The result is a cliff, not a slope.

| Finding | Number | Section |
|---|---|---|
| Losing 20% of the memory needed removes this share of decode speed | 94 to 95% (TinyLlama 61.4 to 2.90 tok/s, Qwen3-8B 8.42 to 0.51 tok/s) | 4 |
| Data read per token against data actually missing | 1.7 to 3.3 times more | 4 |
| Linux evicts in two groups because of the multi-generational LRU; two fixed-size lists reproduce the reads within 0 to 10% | | 5 |
| Locking the tensors in order of use, 75% of the cap, TinyLlama | 1.48 to 1.96 times stock speed; closes 53 to 71% of the gap to the optimal policy | 6 |
| Same rule on six models of three families, cap at 70% of the file | 1.61 to 1.92 times stock speed; Gemma-4-E4B, which mostly fits, ties | 9 |
| What a lock leaves to read | every unlocked page of a token, plus 2 to 13% on hardware (replay of six models); a perfect policy with the whole memory would still read 41 to 51% less | 9 |
| More locking, up to 85% of the cap | still faster (TinyLlama 1.94, Qwen3-4B 2.08 times); the 75% rule is a lower bound | 10 |
| A userspace watcher that drops pages behind and fetches ahead | does not beat locking (3.69 against 4.05 to 4.19 tok/s) | 7 |
| Mixture-of-experts (OLMoE): locking the dense weights | about 8% faster; locking experts, or handing locks back through a kernel shrinker, did not help | 8 |
| Page-cache timing probe, cold cache, five repetitions | no leak above chance at the main setting (12.4% against 12.6%) | 11 |
| A bypass system (direct I/O) under a memory squeeze | killed in 3 of 3 runs where the mmap path survives | 12 |
| A bounded-cache bypass with parallel direct I/O, six models | 1.56 to 1.59 times the lock (TinyLlama, Qwen3-8B): the lock's gap is read speed | 13 |
| Lock, then at each layer announce the next and drop the finished one (KD), six models | 1.47 to 1.73 times the lock, 2.69 to 3.10 times stock, within 7% of the bypass, weights in the page cache, same output | 13 |
| Two copies of Qwen3-8B on one file, one cap | KD 2.1 times the bypass; the bypass with its single-copy cache is killed | 13 |

## 2. Problem and setting

LLM decoding generates one token at a time, and each token reads essentially every weight once, in the same order. With the model file mapped into memory (`mmap`, the llama.cpp default), the page cache is the model's memory. If the cache is smaller than the file, the access pattern is a repeated scan larger than the cache, which is the worst case for LRU: every page is evicted just before it is needed again, so nearly every access misses.

Terms used throughout:

* **Cap**: the cgroup `memory.max` set for a run, given in MiB and as a share of the model file or of the model's peak memory.
* **Fault**: a major page fault, a read from the SSD.
* **Amplification**: data read per token divided by data actually missing from memory (peak minus cap).
* **Lock**: pinning a byte range in memory (`mlock`, or the module's pins) so the kernel cannot evict it.
* **K**: the lock list used in the later experiments. Tensors in the order one decode step uses them, up to a budget, leaving out `token_embd` when the model has a separate output layer (a token then reads one row of it) and `per_layer_token_embd` (Gemma). **L**: the earlier list, same order but with `token_embd` first.
* **S** stock Linux, **P** plain static pins, **D** pins chosen by live probability from userspace, **G** the same pins bound to groups the kernel shrinker may release, **H** dense weights locked plus a few experts chosen live (plain pins), **A** the controller lowers its budget after a release (section 8).

## 3. Method

**Machine.** One laptop (Ryzen 7 5800H, 14.8 GiB RAM, NVMe SSD, ext4), Ubuntu with kernel 7.0, multi-gen LRU enabled, swap off for the run's cgroup, AC power. Full versions and hashes are in [reproducibility.md](reproducibility.md).

**Software.** llama.cpp at a pinned commit plus two patches (`controller/pin-mlock.patch` for `--pin-list` and `--pin-mib`; `controller/expert-log.patch` for per-token expert logs). An eBPF recorder (`recorder/`, Rust with aya) logs per-token counters and, optionally, every page added, evicted and faulted. A Rust kernel module (`controller/rust_pinwheel_pin.rs`, `/dev/pinwheel-pin`) provides pins, groups of byte ranges, a shrinker that releases pins when a cgroup runs short, and a shared-memory probability channel. A Python simulator (`simulator/`) replays measured access orders through LRU, MGLRU and optimal policies.

**Models.** Q4_K_M GGUF files: TinyLlama 1.1B, Qwen3-1.7B, 4B and 8B, Qwen3.5-4B and 9B, Gemma-4-E4B, and OLMoE-1B-7B (mixture of experts). Sizes and hashes are in the reproducibility notes.

**Run rules.**

* One call of `runner/record_run.sh` per run. The page cache is dropped first and a run counts only if at most 64 MiB of the model file was cached at the start (cold-file rule), the exit code is 0 and the kernel log shows no trouble.
* Repetitions are the outer loop, so drift spreads over settings instead of landing on one.
* A difference counts only when it is larger than the spread of the repetitions compared (spread rule). Only ratios inside one session are compared, never absolute speeds across days or kernels.
* Every run has a run card (`docs/run-card.md`). Expected outcomes were written before the hardware sessions (plans in `experiments/hardware-evaluation/plans/`), and the analysis scripts apply them as written. Where a written expectation missed, the miss is reported.
* A virtual machine rehearsal on the real kernel image precedes each hardware session. Its predicted speed ratios were within 0.02 (OLMoE) and 0.08 (dense models) of the hardware ratios.

## 4. The cliff

Experiment folder: `experiments/pilot-cap-sweep/` and `experiments/cliff-and-amplification/`. File mode means the model is memory-mapped and counted as page cache, so a cap is a true memory shortage. Mean of 3 runs.

**TinyLlama 1.1B** (637.8 MiB file), 200 tokens:

| Cap | MiB | File mode (tok/s) | Faults per token |
|---|---|---|---|
| none | | 61.4 | 1 |
| 100% | 705 | 60.3 | 1 |
| 80% | 577 | 2.90 | 3,746 |
| 60% | 450 | 2.43 | 4,064 |
| 40% | 322 | 2.00 | 4,213 |

**Qwen3-8B** (4,794 MiB file), 100 tokens:

| Cap | MiB | File mode (tok/s) |
|---|---|---|
| 100% | 5,072 | 8.42 |
| 80% | 4,071 | 0.51 |
| 60% | 3,070 | 0.38 |

* It is a cliff. Losing 20% of the memory removes 94 to 95% of the speed on both models. Losing more costs little more.
* It starts between 95 and 90%. A second session (19 Dec, `plans/cliff-edge.md`, `results/cliff_edge.md`) added caps of 95, 90 and 85%, each normalised to that session's own 100% speed. At 95% neither model loses speed. At 90% TinyLlama keeps 29.8% and Qwen3-8B 10.3%; at 85%, 5.2% and 7.7%. The lock is 1.77 and 2.28 times stock at 90%, 2.94 and 2.19 at 85%, and equal to stock at 95%.
* The slowdown is set by the disk. Read per token times speed gives 1,030 to 1,390 MiB/s across the caps in the amplification table below (TinyLlama 80/60/40%: 1,030, 1,089, 1,212; Qwen3-8B 80/60%: 1,277, 1,390). The drive delivers 1,178 MiB/s to one reader and 2,299 MiB/s to 32 readers with the cache dropped (`controller/disk_bench.c`, research log 2026-10-30). An earlier check divided a single dev run's reads by its own duration, which matches by construction, so it is not used.
* **Amplification.** Linux reads about one third of the model per token more than the minimum, at every cap tested, on both models:

| Model | Cap, % of peak | Amplification | Extra read per token |
|---|---|---|---|
| TinyLlama | 84% | 3.28 | 247 MiB (38% of the model) |
| Qwen3-8B | 81% | 2.68 | 1,571 MiB (33%) |
| TinyLlama | 66% | 1.90 | 212 MiB (33%) |
| Qwen3-8B | 61% | 1.89 | 1,723 MiB (36%) |
| TinyLlama | 47% | 1.67 | 243 MiB (37%) |

* **CPU priority does not fix it.** With 16 `stress-ng` workers, `nice -20` on every model thread recovers 88% of the undisturbed speed at a 100% cap but only 38% at an 80% cap, and faults per token do not fall.
* **Default (anonymous) mode** uses about 1.7 times more memory (1,140 MiB peak against 685 MiB on TinyLlama) because of anonymous memory, so a percentage cap is not the same pressure in both modes. Caps are reported in MiB. Its collapse comes later and ends in the same place, somewhere between 45% and 55% of its own peak on both models.

## 5. What Linux does with the model

Experiment folder: `experiments/page-traces/` (traced runs, eviction ages, kept sets, replay) and `experiments/simple-fixes/results/zones` (zone and MGLRU check).

* **The recorder does not change what it measures.** With the page trace off, TinyLlama at 60% runs at 2.43 tok/s against 2.41 with no recorder. With it on, decode is 20 to 28% slower, but the read per token matches the untraced runs (355, 442 and 601 MiB against 355, 448 and 607). No dropped events in any run.
* **Decode reads in order of use, not file order.** Between consecutive faults the layer index goes back in at most 0.02% of steps. The file stores tensors by name, so `output.weight`, used last, is first in the file on all three dense models.
* **What Linux keeps** (file mode, one traced run per cap):

| Model | Cap (MiB) | Cache held (MiB) | Read per token (MiB) | Kept through a token (MiB) |
|---|---|---|---|---|
| TinyLlama | 577 | 523 | 355 | 224 |
| TinyLlama | 450 | 407 | 442 | 113 |
| TinyLlama | 322 | 280 | 601 | 0.6 |
| Qwen3-8B | 4,071 | 3,842 | 2,191 | 2,209 |
| OLMoE-1B-7B | 1,254 | 1,076 | 351 | 727 |

  At about 80% of peak, Linux keeps a stable third to half of the model, spread over every tensor. At 322 MiB nothing is kept and the whole model is read every token.
* **A fifth of the reads are wasted.** 16 to 23% of the reads on TinyLlama and 20% on Qwen3-8B (445 MiB per token) are evicted before the model uses them. Every wasted page belongs to a tensor the model had already finished: it is readahead around faults.
* **Who evicts.** The model's own six threads do 99.8 to 99.97% of evictions (direct reclaim against the cgroup limit). kswapd does almost none.
* **Two eviction groups come from MGLRU, not from memory zones.** All model pages sit in the Normal zone. With MGLRU off, the two eviction ages (about 200 and 400 MiB after use at 322 MiB) collapse into one spike at the cache size, the textbook LRU result.
* **Simulator calibration.** Replaying the real order of use, textbook LRU and the MGLRU rules as written reread the whole model at every cap (100% error on the kept pages). A model of two LRU lists of fixed size, where a new page joins one at random, matches:

| | TinyLlama 577 | TinyLlama 450 | TinyLlama 322 | Qwen3-8B 4,071 |
|---|---|---|---|---|
| Real Linux, read / kept (MiB) | 355 / 224 | 442 / 113 | 601 / 0.6 | 2,191 / 2,209 |
| Two lists, read / kept (MiB) | 362 / 239 | 485 / 116 | 601 / 0 | 2,206 / 2,250 |
| Error on read | 2% | 10% | 0% | 1% |

  The list that keeps pages holds 25 to 30% of the cache on both models. The model does not reproduce the eviction ages of Qwen3-8B.
* **Best case.** An optimal (Belady) policy would read 78, 194 and 322 MiB per token on TinyLlama at the three caps, and 614 MiB on Qwen3-8B, 1.9 to 4.6 times less than Linux. Locking by order of use beats locking the start of the file by 37 MiB per token on TinyLlama and 340 MiB on Qwen3-8B, because the start of the file holds the embedding table, which a token barely reads.

## 6. Locking by order of use

Experiment folder: `experiments/simple-fixes/`. The patch `controller/pin-mlock.patch` locks whole tensors from a list in order of use, up to a budget, and checks the result against the kernel's own `VmLck` counter (asked for 200 MiB, locked 203.3 MiB, kernel reported the same).

TinyLlama, 3 runs per setting, 75% of the cap locked:

| Cap (MiB) | No lock (tok/s) | 75% locked (tok/s) | Speed ratio | Read per token (MiB), none to locked | Gap to optimal closed |
|---|---|---|---|---|---|
| 577 | 2.20 | 4.31 | 1.96 | 347 to 206 | 53% |
| 450 | 2.42 | 3.74 | 1.54 | 454 to 309 | 56% |
| 322 | 1.98 | 2.93 | 1.48 | 611 to 405 | 71% |

* The rule holds on a second model. Qwen3-4B (peak 2,591 MiB, 14.83 tok/s uncapped), 80% cap: stock loses 95% of its speed, and a 75% lock runs 2.06 times stock at 2,140 MiB (0.77 to 1.59 tok/s) and 1.92 times at 1,622 MiB (0.57 to 1.10 tok/s). At 2,140 MiB the stock cache holds 1,449 MiB of the model, the optimum reads 622.8 MiB per token, and a 75% lock closes 80% of that gap (an upper bound: the lock holds more of the model than the stock cache did).
* **A small lock can be worse than none.** At 450 MiB, 10% locked reads 554 MiB per token against 454 with no lock. Locking only matches no lock at about 30% and wins from 40%. A traced run at a 45 MiB lock shows two real causes: of 120 MiB per token extra, 48 MiB is extra readahead waste (scattered locked tensors break readahead for the rest of the file) and 71 MiB is pages no longer kept between tokens (the lock removes what MGLRU kept for free). Layout and size of a protected set matter, not only whether it is protected.
* **Prediction.** The simulator predicted the shape, not the size: with locking, the replay reads 7 to 22% less than was measured (12.5% on average), because it leaves out readahead waste. Time per token over 48 runs is 79 ms plus 95 µs per major fault (R² 0.94, against 0.73 for MiB read).

## 7. Drop behind and fetch ahead from outside the kernel

Experiment folder: `experiments/watcher-accounting/`. A separate process (`controller/dropbehind_watcher.c`) drops each tensor right after the model uses it (`process_madvise`, `MADV_PAGEOUT`) and fetches the next ahead of use (`MADV_WILLNEED`), reading position from the recorder's live counter. TinyLlama, 450 MiB cap, 381 MiB locked, 120 tokens. Read per token includes the watcher's own reads.

| Setting | tok/s | Read per token (MiB) | Gap to ceiling closed |
|---|---|---|---|
| Stock Linux, nothing locked | 2.42 | 454.4 | 0% |
| Locking alone, 381 MiB | 4.05 to 4.19 | 269.1 | 71% |
| Watcher with locking, 1 MiB ahead | 3.69 (3.59 to 3.74) | 301.6 | 59% |
| Same, adaptive window | 3.68 (3.59 to 3.73) | 302.5 | 58% |
| Watcher alone | 2.30 | 425.9 | 11% |
| Optimal policy (replay) | | 193.9 | 100% |

* **A retracted result.** A first measurement (4.28 tok/s, best run 4.38) ran the watcher outside the model's cgroup, so part of what it fetched was not counted against the cap. With the watcher inside the cgroup the result is the table above. The retraction is recorded in the research log (2026-11-01).
* **There is almost no compute to hide reads behind.** Disk time per token is about ten times compute time. All six threads work on the same tensor and meet at a barrier after every operation, so there is one position, not a band, and every thread waits for the same read.
* Fetching ahead does not remove faults (1.99 against 2.08 thousand per token for locking alone), and inside the cgroup it lengthens each fault (97 against 81 µs). An in-process `mlock` window reached 4.13 tok/s and a `pin_user_pages_fast()` module 4.17, both near locking alone.
* With any kept set fixed, the optimal ceiling is the same (78.4, 193.9, 321.6 MiB at the three caps), so what is kept does not matter at the optimum.
* **Mixed quantization** (full quality for the locked part, Q2_K for the rest) reached 7.45 tok/s, but it changes the output. It was checked only by eye and is not adopted.

Conclusion for a stock kernel: told the order of use from outside, with no kernel change, locking alone gets 71% of the way to the optimum and drop behind adds nothing.

## 8. Mixture-of-experts models

Experiment folders: `experiments/page-traces/` (routing, experts), `experiments/hardware-evaluation/` (arms).

**Routing and eviction.** On OLMoE-1B-7B each expert is one contiguous region of the file, three slices per layer. The previous four tokens' experts contain 62.9% of the next token's, against 62.1% for the 32 most used overall. Linux reads 7.5 of the 8 experts a layer needs per token and evicts experts that come back soon: 53% of evicted experts are needed again within 4 tokens, against 39% for a random expert. **70.9% of expert evictions take only part of an expert** (median 76% of its resident pages); 25.6% take a whole one.

**Predictors.** Share of a token's 8 experts found in the 8 predicted per layer: previous layer 0.50, last token 0.39, most used in the prompt 0.35, most used overall 0.20, random 0.125, next in file order 0.09. File order is worse than random, so readahead on an MoE mostly reads experts that are not needed.

**Hardware arms.** OLMoE (4,018 MiB file), cap 1,254 MiB, 120 tokens, 5 repetitions, custom kernel. S stock; P plain static pin (P242: dense weights only; P465: dense weights plus experts used most on other prompts, held out so it cannot see the test prompt); H58 dense weights plus 58 MiB of experts chosen live; D pins by live probability from userspace; G the same pins bound to groups the shrinker may release; A the controller lowers its budget after a release. The number after the letter is the budget in MiB.

| Arm | tok/s | Speed against stock | Faults per token | Experts released per token |
|---|---|---|---|---|
| S | 3.20 | 1.00 | 2,160 | |
| P242 | 3.46 | 1.08 | 1,967 | |
| H58 | 3.41 | 1.07 | 1,937 | |
| P465 | 3.07 | 0.96 | 2,241 | |
| D300 | 2.79 | 0.87 | 2,502 | |
| G300 | 2.68 | 0.84 | 2,600 | 7.8 |
| D465 | 2.26 | 0.71 | 3,228 | |
| G465 | 2.57 | 0.80 | 2,850 | 14.9 |
| A465 | 3.18 | 0.99 | 2,149 | 1.0 |
| D930 | 1.70 | 0.53 | 3,268 | |
| G930 | 2.57 | 0.80 | 2,835 | 15.1 |

* Locking the dense (always-read) tensors is the only arm that beats stock, by about 8%, and that gain is small, close to the run-to-run spread, and has not been repeated (section 14).
* Locking experts hurts. A locked expert is reused on some tokens, a dense tensor on every token. The more is locked, the slower: 930 MiB of plain pins (D930) runs at 0.53 of stock.
* **The release valve works as designed and helps relative to plain pins at large budgets** (G930 0.80 against D930 0.53; G465 0.80 against D465 0.71): the shrinker hands back about 15 experts per token. It does not beat doing nothing. The expectation that the best group arm would at least match the best static pin did not hold.
* The explanation for "dense is worth locking, experts are not" is a reading consistent with the data, not a direct test.

## 9. Seven models

Experiment folder: `experiments/hardware-evaluation/` (plan `plans/model-study.md`). Cap 70% of the model file, lock budget 75% of the cap, one prompt, 5 repetitions, cold file, normal kernel. S stock, K lock list K, L lock list L.

| Model | File (MiB) | S (tok/s) | K (tok/s) | K / S | S read per token (MiB) | K read per token (MiB) |
|---|---|---|---|---|---|---|
| TinyLlama 1.1B | 637 | 2.23 | 4.05 | 1.82 | 466.5 | 279.2 |
| Qwen3-1.7B | 1,056 | 1.15 | 1.85 | 1.61 | 998.7 | 584.5 |
| Qwen3-4B | 2,381 | 0.58 | 1.12 | 1.92 | 2,116 | 1,205 |
| Qwen3.5-4B (hybrid) | 2,613 | 0.53 | 0.99 | 1.88 | 2,336 | 1,311 |
| Qwen3-8B | 4,794 | 0.41 | 0.75 | 1.84 | 3,443 | 2,141 |
| Qwen3.5-9B (hybrid) | 5,417 | 0.42 | 0.70 | 1.67 | 3,220 | 2,202 |
| Gemma-4-E4B | 4,746 | 12.27 | 12.33 | 1.00 | 124 | 121 |

* Locking in order of use gives **1.6 to 1.9 times** on all six models that do not fit (Llama, Qwen3 and Qwen3.5 families, the last two hybrid state-space and attention).
* **Gemma ties.** 39% of its file is per-layer embeddings read sparsely, so its per-token working set already fits at a 70% cap (294 faults per token stock, 18 locked). At 50% and 40% of the file, where it no longer fits, locking helps again: 0.63 to 1.10 tok/s at 50% and 0.48 to 0.84 at 40%.
* **L against K.** On the three models with a separate output layer (TinyLlama, Qwen3-8B, Qwen3.5-9B), K beats L (TinyLlama 4.05 against 3.70, Qwen3-8B 0.75 against 0.65, Qwen3.5-9B 0.70 against 0.56 tok/s): spending the lock budget on a table a token reads one row of is a loss. The earlier locking experiments on those models used L.
* Locking cuts reads per token on Qwen3-4B from about 2,116 to 1,205 MiB.

**Why the lock works, and what is left.** `simulator/lockgrid.py` replays each dense model page by page in the order of use (Gemma is left out, its working set fits). With K at 75% of the limit, hardware reads every page of a token that is not locked, again, each token, plus 2 to 13%: Linux keeps almost none of the unlocked part, because it is a loop larger than the cache that is left and LRU rereads all of such a loop. The same rule predicts lock L within 0.2% on TinyLlama and 8% low on Qwen3-8B and Qwen3.5-9B, with no fitting.

| Model | Stock read (MiB/token) | Unlocked pages (rule) | K, hardware | Above the rule | Optimum, whole limit | Gap closed by K |
|---|---|---|---|---|---|---|
| TinyLlama 1.1B | 466.5 | 273.6 | 279.2 | 2.0% | 154.6 | 60% |
| Qwen3-1.7B | 998.7 | 516.0 | 584.5 | 13.3% | 311.2 | 60% |
| Qwen3-4B | 2,116.0 | 1,151.2 | 1,205.1 | 4.7% | 708.8 | 65% |
| Qwen3.5-4B | 2,335.9 | 1,245.4 | 1,310.5 | 5.2% | 773.7 | 66% |
| Qwen3-8B | 3,443.1 | 1,949.0 | 2,141.2 | 9.9% | 1,099.0 | 56% |
| Qwen3.5-9B | 3,220.4 | 2,003.5 | 2,202.2 | 9.9% | 1,069.1 | 47% |

The optimum is Belady's policy on the same stream, here given the whole memory limit. Given only the memory K locks, it would read 7 to 16% less than K does, so inside the locked part there is little left to win. With the whole limit it reads 41 to 51% less than K: what is left is the unlocked quarter, which LRU wastes on a loop. A policy that kept a fixed part of the unlocked layers, or a larger lock share, could take some of it. The "whole limit" figure is a floor that overstates what any policy could reach, since the KV cache and runtime memory are not modeled. Details: `experiments/hardware-evaluation/results/modeling/README.md`, section 12.
* Output identity: no lock, pin, controller or valve changed an output. Across all 49 OLMoE runs (15 arms) and across the arms of each of the six other models, the generated text (same prompt, seed 1, temperature 0) is identical. For TinyLlama and Qwen3-4B the logits were also compared with llama-perplexity under K's cap: mean KL divergence 0, same top token 100%, and perplexity equal to stock's to six decimals, so the lock leaves the logits unchanged (`results/lock_logits.md`, research log, 2026-12-16).

## 10. Lock size and other prompts

Experiment folder: `experiments/hardware-evaluation/` (plan `plans/lock-fraction-and-prompts.md`, analysis `analysis/analyze_lock_fraction.py`). 66 runs, normal kernel, 3 repetitions. TinyLlama (cap 445 MiB) and Qwen3-4B (cap 1,666 MiB). Speed against stock in the same session, lock list K:

| Locked share of the cap | 25% | 50% | 75% | 85% |
|---|---|---|---|---|
| TinyLlama | 1.03 | 1.29 | 1.62 | 1.94 |
| Qwen3-4B | 1.12 | 1.42 | 1.94 | 2.08 |

At 75% locked, three other prompts: TinyLlama 1.74, 1.76, 1.74 and Qwen3-4B 1.87, 1.89, 1.73. Locking beat stock on every prompt.

The same four prompts on the other four models with a cliff at 70% (plan `plans/prompts-more-models.md`, analysis `analysis/analyze_prompts.py`, 96 runs, 18 Dec): Qwen3-1.7B 1.54 to 1.59, Qwen3.5-4B 1.76 to 1.85, Qwen3-8B 1.67 to 1.90, Qwen3.5-9B 1.59 to 1.74. Every expectation held: K beat stock on 16 of 16 pairs, all 12 other prompts were within 0.2 of the main prompt, and the main prompt matched the model study within 0.2. Across all six models and four prompts, K is 1.54 to 1.94 times stock.

Pre-written expectations that **missed**:

* A2, "85% is not faster than 75%": TinyLlama at 85% was faster (4.50 against 3.74 tok/s). Locking more was still better, so the 75% setting of section 9 is not the best share and the 1.6 to 1.9 range is a lower bound. Shares above 85% were not tested.
* A3, "TinyLlama at 75% within 0.15 of the model study": 1.62 against 1.82. One of three runs (3.35 tok/s) is far below the other eleven (3.84 to 4.15) with identical page faults, which points to CPU load at that moment rather than I/O. The run is kept because the rules do not allow dropping a run for being slow. Without it the ratio is about 1.70.
* B2, "prompt effect within 0.2 of the main prompt": met for five of six, Qwen3-4B on one prompt was 0.21 off.

## 11. Security and a noisy neighbour

Experiment folder: `experiments/hardware-evaluation/` (plan `plans/security-and-neighbour.md`, analysis `analyze_security.py`, `analyze_neighbour.py`, module tests in `results/module-security/`). OLMoE, custom kernel, cold cache, 5 repetitions (security) and 3 (neighbour).

**Timing probe.** An unprivileged process of the same user, outside the model's cgroup, reads one page of each expert every 200 ms and uses the read latency to guess which experts a token used, scored against the routing log. An earlier warm-cache result (19.7% top-8 precision against 12.5% chance) did not repeat when redone cold:

| Setting | Probe precision | Chance | Advantage (spread) |
|---|---|---|---|
| Stock, cap 1,254 | 12.4% | 12.6% | −0.2 pp (1.8) |
| Plain pins D465 | 12.9% | 12.3% | 0.6 pp (0.9) |
| Kernel mechanism G465, G930 | 12.2% | 12.3% | −0.1, 0.0 pp |
| Stock, tighter cap 1,000 | 14.4% | 12.6% | 1.8 pp (1.0) |
| Stock, looser cap 2,508 | 14.5% | 12.5% | 2.0 pp (1.5) |

No policy leaks more than stock at the same cap, so the mechanism adds no leak by this probe. Two expectations missed: stock at 1,254 does not leak above chance, and a looser cap did not leak less. The small advantages at 1,000 and 2,508 MiB are just outside the repetition spread and the leak does not track faults per token (Spearman 0.33, expected above 0.5), so the result is "no clear leak", not "no leak". It is one probe design; a smarter one could read more.

**Noisy neighbour.** A second process reads another model file in its own 1 GiB cgroup while OLMoE runs at a 1,254 MiB cap:

| Setting | tok/s | Neighbour read (MiB/s) |
|---|---|---|
| Stock, no neighbour | 3.23 | |
| Stock | 2.67 | 686 |
| P242 (dense lock) | 2.84 | 674 |
| D465 | 1.89 | 711 |
| G465 | 2.11 | 691 |
| G930 | 2.12 | 697 |

A neighbour slows stock by 17%. The dense lock still wins (2.84 against 2.67) and does not slow the neighbour. The shrinker released the same about 15 experts per token with or without the neighbour, because it acts only on the cgroup that is short of memory.

## 12. What a bypass system gives up

Experiment folder: `experiments/bypass-comparison/` (plan `plan.md`). A system that manages its own memory with direct I/O (`--load-mode dio`) avoids the page cache. OLMoE, normal kernel, 3 repetitions, 42 runs, plan written before the runs. S stock mmap, P mmap with the 241 MiB dense lock, B bypass.

| Test | S | P | B |
|---|---|---|---|
| Memory cut from 5,022 to 1,253 MiB after about 50 tokens | survives 3 of 3 | survives 3 of 3 | killed in 3 of 3 (exit 137, OOM) |
| Speed with plenty of memory (tok/s) | 52.5 | 52.8 | 50.8 |
| Two processes, one model, 6,027 MiB | both finish, peak 4,356 MiB (1.08 times the file, shared) | not run | both killed while loading, 3 of 3 |
| Restart, cold to warm (s) | 3.20 to 0.61 | 3.22 to 0.60 | 4.98 to 4.85 |

The kernel path lets a model give memory back, share it between processes and restart fast from a warm cache. The bypass gives up all three and has no speed edge when memory is plentiful. All six written expectations held. Not covered: one model and prompt, swap off (a private-memory system that could swap would survive the shrink, slowly), and direct I/O as the only bypass design. Operational note: lowering `memory.max` through systemd can leave a running model alive above the new limit until its next allocation, so the runner writes `memory.max` directly and counts a run as finished only if llama.cpp printed its closing report.

## 13. A bounded-cache bypass, and telling the kernel next and done

Experiment folder: `experiments/bounded-cache/` (plan `plan.md`, predictions written before each arm's code and runs; results `results/bounded_cache.md` from `analysis/analyze_bounded_cache.py`). Normal kernel 7.0.0-48, cap 70% of the file, 3 repetitions, 118 runs plus one rerun. Section 12 tested the simplest bypass, a whole model in private memory. Real bypass systems keep a bounded private cache and stream the rest with large parallel direct reads, and attribute most of their speed to that read path. All arms are in the llama.cpp patch (`controller/llama-pinwheel.patch`, flags `--bc-*`, `--hint-*`, `--kd*`), no kernel change.

Arms:
* **S** stock mmap; **K** the lock (75% of the cap, as in section 9).
* **B**, bounded-cache bypass: a resident set (the tensors outside the layers, then the K list) read once with `O_DIRECT` into private memory; every other layer streamed per token with `O_DIRECT` (8 threads, 1 MiB reads) into two private layer buffers, one layer ahead; embedding rows read only for the batch. Resident size = cap - runtime - 2 x largest streamed layer - 24 MiB (searched on TinyLlama and Qwen3-8B, within 3% of the rule; the rule alone on the other four).
* **KH**, the lock plus `MADV_WILLNEED` hints over a window ahead of the compute.
* **KD**, lock (same list and size as B's resident set), then when the compute enters layer L: drop layer L-1's unlocked pages (`MADV_DONTNEED` + `POSIX_FADV_DONTNEED`), then announce layer L+1 (`MADV_WILLNEED`, 128 KiB pieces, 8 helper threads). Weights stay in the shared page cache.
* **KDS**, KD with the share-safe drop `MADV_PAGEOUT`.

Tokens per second, mean of 3, first prompt; read per decode token in MiB:

| Model | S | K | KD | B | KD / K | KD / B | Read K / KD / B |
|---|---|---|---|---|---|---|---|
| TinyLlama | 2.32 | 4.06 | 6.46 | 6.32 | 1.59 | 1.02 | 268 / 277 / 284 |
| Qwen3-1.7B | 1.17 | 1.84 | 3.19 | 3.37 | 1.73 | 0.95 | 527 / 562 / 569 |
| Qwen3-4B | 0.58 | 1.13 | 1.76 | 1.82 | 1.56 | 0.97 | 1,123 / 1,056 / 1,069 |
| Qwen3.5-4B | 0.52 | 0.99 | 1.61 | 1.63 | 1.62 | 0.99 | 1,220 / 1,136 / 1,142 |
| Qwen3-8B | 0.42 | 0.76 | 1.12 | 1.21 | 1.47 | 0.93 | 1,931 / 1,632 / 1,595 |
| Qwen3.5-9B | 0.40 | 0.72 | 1.21 | 1.19 | 1.69 | 1.02 | 1,985 / 1,572 / 1,588 |

* The lock's gap to the bypass is read speed: on TinyLlama B reads slightly more per token than K and is 1.56 times faster, reading the drive at about 1,800 MiB/s against 1,090.
* Hints alone do nothing (KH 0.98 and 1.03 times K; Qwen3-8B reads 13% more). Under a full cap, untouched read-ahead pages are reclaimed first, so announced pages are reclaimed before use, as with the watcher of section 7.
* KD is 1.47 to 1.73 times K and 2.69 to 3.10 times S on all six models, beyond the spread. Against B: within the spread on four, 5% (Qwen3-1.7B) and 7% (Qwen3-8B) slower on two. KD and B read within 3% of the same bytes. KD locks less than K on TinyLlama and Qwen3-1.7B and still gains 1.59 and 1.73 times there, so the gain is not a larger lock.
* Second prompt: KD 1.58 and 1.49 times K (first prompt 1.59 and 1.47). Every run of every arm printed the stock text.
* Depth 2 (announcing two layers ahead) was slower in calibration: two layers ahead do not fit in the space left.
* KDS is 9% (TinyLlama) and 20% (Qwen3-8B) slower than KD: `MADV_PAGEOUT` left some finished pages in place.

Two copies of Qwen3-8B on one file in one cgroup of 3,830 MiB, 3 cores each, 40 tokens, summed speed: KD2 1.51 tok/s, KDS2 0.88, B2 0.72 (B with 1,450 MiB resident each, the rule for two private copies). One KD copy alone at the single cap: 1.12. B2-big (2,880 MiB resident in each copy, what one copy uses alone) was OOM-killed in both copies while loading. All other runs exited 0, both copies' texts equal.

18 of 25 predictions held. Missed: KD faster than predicted against K (TinyLlama 1.59, Qwen3-1.7B 1.73) and against B (TinyLlama 1.02); KH on Qwen3-8B (1.03 against 1.1 to 1.4) and its reads (+13% against within 10%); B's reads on TinyLlama (284 against 300 to 380) and Qwen3-8B (17% below K, against within 15%); KDS2 against KD2 (0.58, predicted at least 1). Details and the recording issues (the first B2-big card, two KH read counters) in the research log, 2026-12-22.

Not run on the Raspberry Pi 4: KD's gain is read speed from many reads in flight, and the Pi's USB drive gives 74 MiB/s to four readers against 77 to one, while the lock already reads it at 72 to 84 MiB/s.

## 14. Negative and unconfirmed results

* A userspace watcher does not beat locking (section 7), and its first, better-looking result was retracted for an accounting error. Drop behind and fetch ahead do pay inside the process at the layer boundary, with room for two layers (section 13).
* Read-ahead hints alone (KH) and the share-safe drop (KDS) do not help (section 13).
* A small lock can be worse than none (section 6).
* On OLMoE, locking experts or handing locks back through the shrinker does not beat locking only the dense weights (section 8).
* The timing probe found no leak above chance in the main setting, and an earlier warm-cache hint of one did not repeat (section 11).
* Mixed quantization was faster but changes the output and is not adopted (section 7).
* **Unconfirmed:** the 8% gain of locking the dense weights on OLMoE (3.46 against 3.20 tok/s) and the 2% neighbour-read gap. Both are small and have not been repeated. The large effects (1.6 to 1.9 times, the factor-of-three gaps between OLMoE arms) are well outside the spread of the runs.
* **One outlier:** a TinyLlama K75 run at 3.35 tok/s against 3.84 to 4.15 for the other eleven (section 10). Unexplained, kept in the mean.

## 15. Limitations

* One laptop, one SSD, one kernel family. Absolute speeds depend on the day; only ratios inside a session are compared. Kernel builds differ in speed, so sessions on the stock kernel and the custom kernel are not compared with each other.
* Four prompts of similar length for every dense model with a cliff (section 10); long contexts are not tested. Section 8 adds other prompts for OLMoE (where the pinned experts were chosen from other prompts).
* Dense models were tested at a few caps (mainly 70 to 80% of the file); the lock share was tested up to 85% only.
* The security and neighbour results are for one probe design and one kind of neighbour (sequential reads).
* The hardened kernel module (section 16, F1 and F2 fixed) was tested in a virtual machine, not re-measured on hardware. All hardware numbers come from the module as first built.
* No review of the module by someone outside the project (`security-threat-model.md`).
* The bounded-cache bypass of section 13 is our own build in its simplest form, not FlexInfer or PowerInfer-2, and was not cut mid-run. KD was measured on the NVMe laptop only, and streams whole layers, so it is for dense models.
* The simulator omits readahead waste, so it reads 7 to 22% too little with locking. In the lock grid it uses LRU with read-around in place of Linux's multi-gen LRU, and the 2 to 13% that hardware reads above the rule is not modeled.

## 16. Where things are

| What | Where |
|---|---|
| Raw run folders and run cards | `experiments/<experiment>/data/` |
| Run tables and result files | `experiments/<experiment>/results/` |
| Run plans with expectations written before the runs | `experiments/hardware-evaluation/plans/`, `experiments/bypass-comparison/plan.md`, `experiments/bounded-cache/plan.md` |
| Dated decisions, corrections, retractions | [research-log.md](research-log.md) |
| Exact machine, versions, hashes, commands | [reproducibility.md](reproducibility.md) |
| Build steps | [setup.md](setup.md) |
| Column definitions | [data-format.md](data-format.md) |
| Threat model and the four module findings (F1 and F2 fixed, F3 and F4 documented) | [security-threat-model.md](security-threat-model.md) |
| Related work | [literature.md](literature.md) |
| Interactive explanation | [explainer.html](explainer.html) |
| Kernel module, pin lists, patches, watcher, tests | `controller/` |
| Replay and lock-rule modeling notes | `experiments/hardware-evaluation/results/modeling/README.md`, `simulator/lockgrid.py` |
| eBPF recorder | `recorder/` |
| Simulator | `simulator/` |
| Analysis scripts and notebooks | `analysis/` |
| Sweep and run scripts | `runner/` |

Experiment folders:

| Folder | Content | Section |
|---|---|---|
| `pilot-cap-sweep` | TinyLlama under memory caps, file and default mode | 4 |
| `cliff-and-amplification` | Qwen3-8B cliff, amplification, CPU priority, first simulator | 4 |
| `page-traces` | Recorder, page traces, expert routing, kept sets, replay | 5, 8 |
| `simple-fixes` | Zones and MGLRU, locking in order of use, expert predictors | 5, 6 |
| `watcher-accounting` | Drop behind and fetch ahead, accounting, replay prediction | 7 |
| `hardware-evaluation` | OLMoE arms, seven models, lock size, security, neighbour, module tests | 8 to 11 |
| `bypass-comparison` | Direct I/O against the kernel path | 12 |
| `bounded-cache` | Bounded-cache bypass, hints, next and done, two copies on one file | 13 |
