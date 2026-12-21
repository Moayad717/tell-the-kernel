# OLMoE and lock modeling notes

Replay-based modeling behind the project report ([../../../../docs/report.md](../../../../docs/report.md), sections 6 to 9): the expert hint sweep, the cost-benefit rule for fetching ahead, predictions of the OLMoE arms made before the runs and set against the VM rehearsal and the hardware, and the lock grid for the dense models. First written 2026-11-30, last updated 2026-12-07.

Status: the hint sweep covers 19 prompts with emulated and real hint sources. The cost-benefit rule has a first pass on the 12 official OLMoE runs of 2026-11-30 (section 8). The price of a fetched MiB is not yet pinned down: it needs runs where faults and MiB read move apart. The arm predictions were written before the runs, then set against the VM rehearsal (section 10) and the hardware sweep (section 11). Section 12 explains why lock K works and how far it is from the best possible.

## 1. The question

- Hint sweep: an emulated hint source for OLMoE that names the experts expected next, with a lead time L and an accuracy a. Replay the decode at the cap of the trace study under plain LRU, the group-aware policy fed by the hints, and the optimal policy. Output: faults and reads per token over a grid of L and a, and where the hints beat LRU.

## 2. What was done

1. `simulator/hints.py` and `simulator/test_hints.py`. The decode is replayed page by page (4 KiB) from the real routing in the order llama.cpp reads it (the embedding row, the attention tensors and the router of each layer, then the up, gate and down slices of the chosen experts in expert order, output.weight last). Each prompt starts cold, prefill runs once as the union of its experts per layer, decode tokens from 10 on are counted. Page cache 1,076 MiB (the 1,254 MiB cap of the trace study), 256 KiB read-around as in `simulator/readahead.py`. 19 prompts (p13 left out, as in the expert predictors), about 2,240 decode tokens.
2. Policies:
   - `lru`: stock baseline, one LRU list with read-around.
   - `pin`: the first 75% of the cache pinned in the order of use, as `make_pin_list.py` ranks it (the method of the locking study).
   - `group`: LRU, but an expert leaves the cache whole.
   - `prob`: `group` plus dense pages (probability 1) evicted only when no expert is left.
   - `freq`: the group mechanism with no hints. Each expert carries a live probability, its decayed count of use (0.9 per token), and reclaim evicts the resident expert with the lowest one, whole.
   - `hint`: `freq` plus the hints. A named expert gets the hint's probability while the hint is pending, is protected until its layer has run, and its missing pages can be fetched ahead.
   - `opt`: Belady on the true stream, the floor for reads.
3. Hint sources:
   - Emulated: each of the 8 named slots is a used expert with probability a, otherwise a random unused one. Lead time 1, 4 and 16 layers (16 is one token ahead). Accuracy 0.125 (random) to 1.
   - Real: the expert predictors of the locking study, recomputed per prompt with tables from the other prompts. Previous layer (1 layer ahead), last token and most used in the prompt (15 layers ahead), naming 8 or 16 experts. Their hit rates match the locking study within 0.01. The probability they give is their hit rate.
4. Fetch ahead in three settings: none (the hint only raises the probability and protects), while computing (one disk shared with the faults, so fetches only move during compute, 1,000 MiB/s), and instant (the upper bound).
5. Check against a real run: the traced run `20261130_234015_*_r5` (2026-11-30), replayed with its own `--log-experts` routing. Measured 1,947 major faults and 352.9 MiB per token (the page trace agrees: 349.9 MiB added per decode token), replay 2,269 faults and 303.9 MiB. The replay reads 14% less, the same direction as the TinyLlama replay (MGLRU keeping and young evictions are not modeled). Its faults bracket the real ones between a 256 KiB window (2,269) and a 384 KiB window (1,553), since Linux reads about 186 KiB per fault here against 137 KiB in the replay. The ranking does not depend on the window: on 6 prompts with a 384 KiB window, the live probability gives 0.92 of LRU's faults and the last token 0.89, against 0.92 and 0.88 with 256 KiB.

## 3. Results

Full tables: `hints_olmoe.md`, data `hints_olmoe.csv`.

**Policies without hints**

| Policy | Faults per token | Read per token (MiB) | Faults against LRU |
|---|---|---|---|
| LRU | 2,268 | 304.2 | 1.00 |
| Pin 75% in order of use | 4,909 | 653.0 | 2.16 |
| Whole groups (LRU) | 2,317 | 310.3 | 1.02 |
| Whole groups, dense first | 2,324 | 311.3 | 1.02 |
| Group mechanism, live probability, no hints | 2,096 | 278.0 | 0.92 |
| Optimal policy | | 129.7 | |

**Real hint sources** (faults against LRU, read per token in MiB in brackets)

| Predictor | k | No fetch ahead | Fetch while computing | Instant fetch |
|---|---|---|---|---|
| Last token, 15 layers ahead | 8 | 0.88 (264) | 0.88 (264) | 0.88 (264) |
| Previous layer, 1 layer ahead | 8 | 0.92 (278) | 0.92 (303) | 0.54 (442) |
| Previous layer, 1 layer ahead | 16 | 0.92 (278) | 0.92 (303) | 0.38 (745) |
| Most used in the prompt, 15 layers ahead | 8 | 0.92 (278) | 0.92 (281) | 0.92 (282) |
| Last token, 15 layers ahead | 16 | 1.73 (508) | 1.73 (513) | 1.73 (512) |
| Most used in the prompt, 15 layers ahead | 16 | 1.72 (506) | 1.72 (521) | 1.72 (524) |

![hint sweep](hints_olmoe.png)

**Emulated hints, one token ahead** (faults against LRU)

| Accuracy | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| No fetch ahead | 0.92 | 0.90 | 0.87 | 0.85 | 0.81 | 0.77 |
| Fetch while computing | 0.92 | 0.90 | 0.87 | 0.85 | 0.80 | 0.68 |
| Instant fetch | 0.97 | 0.82 | 0.67 | 0.55 | 0.32 | 0.12 |

At 1 and 4 layers ahead with no fetch ahead, every accuracy gives 0.92, the same as no hints.

## 4. What it means

- **Pinning in the order of use does not carry to MoE.** It pins all 64 experts of the first layers while a token uses 8, and doubles the faults. On MoE the unit to protect is the expert, which is the case for groups.
- **Whole groups alone do not help.** Evicting an expert whole costs 2% more faults than LRU. Dense pages never fault at this cap (under 1 fault per token), so putting them first changes nothing on OLMoE. The gain comes from choosing which experts to keep.
- **A live probability helps without any hint.** The decayed count of use cuts faults by 8% and reads by 9%. This is what the mechanism gives with no help from the application.
- **The best real hint today is the last token, and it needs no fetch.** Its experts are mostly still in the cache, so the hint works by keeping them, not by reading them early: faults 0.88 of LRU, reads 264 MiB.
- **A hint a layer ahead only helps if its experts can be read in time.** Previous layer changes nothing over `freq` without fetch ahead. With instant fetch it cuts faults to 0.54 (k 8) and 0.38 (k 16), but reads grow to 442 and 745 MiB, because the wrong experts are fetched too. Fetch while computing gets almost none of this, since disk time per token is about ten times compute (the Phase 4 watcher result again).
- **Protecting too much is worse than protecting nothing.** Naming 16 experts per layer a token ahead protects about 930 MiB of a 1,076 MiB cache, and faults rise to 1.73 of LRU. The kernel side needs a cap on how much can be protected at once.
- **The emulation is close to the real sources.** Last token (0.88) and previous layer with instant fetch (0.54) sit where the emulated grid puts the same accuracy and lead time (0.87 and 0.53), so random wrong hints are not too pessimistic here.
- **Still far from the optimum.** The best realistic setting without extra reads reads 264 MiB per token, against 130 for Belady.

## 5. Rules for the kernel side

1. Keep a live probability per expert even with no hints (8% fewer faults for free).
2. Protect a hinted expert only if it is likely to be evicted before its use: a hint a token ahead is worth acting on, a hint a few layers ahead is not, unless it brings a fetch.
3. Cap the protected set well below the cache (8 experts per layer a token ahead, about 465 MiB, works, 16, about 930 MiB, does not).
4. Fetch ahead only when the disk has time for it and the hint is accurate enough to pay for its wrong reads. Where that line sits needs the cost of a fetched MiB against a fault, from the official OLMoE runs.

## 6. Limits

- Speed is estimated at 25.7 ms plus 194 us per fault, from one dev run and the uncapped speed. It ranks the policies only.
- One cap and one seed. The 6 threads of decode and MGLRU are not modeled.
- The routing is from the Hugging Face run of the trace study. Replayed on the llama.cpp routing of the dev run (another prompt), LRU gives 2,269 faults per token against 2,268 here.

## 7. Next

1. Runs that separate the cost of a fault from the cost of a MiB (section 8), then fix p*.
2. Belady replay on the Qwen3-4B traced run once it is downloaded.

## 8. The cost-benefit rule: time model and fetch threshold

`simulator/costbenefit.py` fits the time per decode token of the 12 official OLMoE runs at 1,254 MiB (pins 0, 314, 627 and 940 MiB, 3 runs each, 1,308 tokens), prices every setting of the sweep, and derives the rule for fetching a hinted expert ahead. Full output: `costbenefit_olmoe.md`.

| Time model | ms | per fault (ms) | per MiB (ms) | R squared |
|---|---|---|---|---|
| faults only | 204.8 | 0.113 | | 0.58 |
| faults and MiB | 183.3 | 0.064 | 0.329 | 0.60 |

- **Pinning in the order of use is slower on OLMoE at every size**, 1.27 to 1.79 tok/s against 2.22 to 2.30 with no pin, with about twice the faults and MiB. The replay predicted this before the runs (2.16 times the faults at 75%).
- **The fit is weak.** Faults and MiB per token correlate at 0.92, so the two costs cannot be told apart from these runs. The third run of every pinned setting was 19 to 23% faster than the first two with only about 8% fewer faults, which the model does not explain. The intercept (about 200 ms against 25.7 ms of compute uncapped) says much of the time per token is not spent waiting on faults.
- **The rule.** A right fetch saves the faults the expert would cost (27 faults per expert read under LRU) and reads nothing extra. A wrong one reads the whole expert (3.6 MiB) for nothing. Fetch when p > p* = M / (F + M), with F the cost of the saved faults and M the cost of the wasted MiB. With the faults and MiB model, F = 1.74 ms and M = 1.20 ms, so **p* = 0.41**. The sweep puts the break-even of instant fetch at an accuracy of 0.5, a little higher because a fetch also evicts something. With the faults only model a wrong fetch costs nothing and fetching always pays, which is not credible.
- **Estimated time against LRU** (faults and MiB model): live probability alone 0.95, last token 0.93, previous layer with instant fetch 0.95 (k 8) and 1.13 (k 16), 16 experts named a token ahead 1.40. The gains in faults shrink in time because of the large fixed part.

Rule for the kernel side, v0:
1. Every expert keeps a live probability, ordered at reclaim, whole groups, oldest first on a tie.
2. Protect only what is hinted a token or more ahead, with the protected set capped at about half the cache.
3. Fetch ahead (flag bit 0) only when p > 0.4 to 0.5 and the fetch can finish before the layer runs.

## 9. The OLMoE arms, predicted before the runs

`simulator/arms_olmoe.py` replays the six arms of `experiments/hardware-evaluation/plans/olmoe-arms.md` with the page cache of the hint sweep (1,076 MiB, 256 KiB read-around) on the routing of the runner's prompt (`--log-experts` of run `20261130_234015_*_r5`), and on 3 prompts of the trace study as a check. Probability as in the hint sweep: a count per expert, times 0.9 each time its layer runs, plus 1 when used, probability = count times 0.1. A pinned expert missing from the cache is read whole by the controller (MiB read, not a model fault). The valve of the real module fires inside reclaim, which the replay cannot see, so it is modeled as: when the model faults and the unpinned cache is below a reserve R, release the pinned expert with the lowest probability. R is swept. Feedback means a released expert is not pinned again at the next token. Full tables: `arms_olmoe_olmoe_runner_prompt.md`, `_prompts3.md`, `_small_budgets.md`.

Predicted on the runner's prompt (faults and estimated time against stock, time from the faults and MiB fit of section 8, counting the MiB read to pin):

| Arm | Faults per token | Faults against S | Time against S |
|---|---|---|---|
| S | 2,269 | 1.00 | 1.00 |
| P (static, 465 MiB) | 2,291 | 1.01 | 1.01 |
| D465 | 3,677 | 1.62 | 1.35 |
| D930 | 3,935 | 1.73 | 1.48 |
| G465, R 128 to 512 | 3,677 | 1.62 | 1.35 (valve never fires) |
| G930, R 256 | 4,034 to 4,056 | 1.78 | 1.50 |
| G930, R 512 | 4,118 to 4,160 | 1.81 to 1.83 | 1.61 to 1.64 |

On 3 prompts of the trace study the order is the same (D465 1.39, D930 1.68, G930 1.73 to 1.74 of stock faults).

What the replay predicts:
- **H1 holds in form but not in value.** At 465 MiB the valve never fires (the unpinned cache stays at about 611 MiB, above every reserve tried), so G465 equals D465. But both are predicted well below stock, 1.62 times its faults.
- **H2 fails on the valve.** D930 is predicted bad (1.73 times stock faults), as expected. The valve does not rescue it: G930 is a little worse than D930, because the controller pins the released experts again at the next token boundary and reads them back. With a reserve of 780 MiB the valve fires 47 times per token at 465 MiB and 174 at 930 MiB, recovering part of the loss at 465 (1.26) and none at 930 (1.82 to 1.86). The controller and the valve fight unless the controller lowers its own budget after a release.
- **H3 fails.** The best static pin (P) is about equal to stock, and every group arm at 465 or 930 MiB is slower.
- **The budget has a cliff near 300 MiB.** Same policy, smaller budgets (runner's prompt): 58 MiB 0.98, 116 MiB 0.97, 232 MiB 0.93, 300 MiB 0.92, 350 MiB 1.05, 400 MiB 1.40, 465 MiB 1.62 of stock faults. A token needs about 720 MiB (about 256 MiB of dense weights and 465 MiB of experts), and once the pins leave less than that to the rest of the cache, every token loops through LRU again. 300 MiB is about the most that can be pinned at this cap.

Suggested changes before the runs, for the run plan:
1. Add a D300 and G300 arm, the predicted best budget, so the plan has a setting where pinning is expected to help.
2. Make the back-off feedback lower the controller's budget after a release (for example by the released MiB), not only skip the released expert for one token. Without that, the replay predicts the valve costs more than it saves.
3. If the valve's trigger can be set, it should keep about one token of working set (about 720 MiB here) unpinned.

These are predictions from a replay that reads 14% less than Linux and faults 9 to 17% more (section 2), so the ranking is the claim, not the exact values.

## 10. Arm predictions against the VM rehearsal (2026-12-05)

The OLMoE arms session was rehearsed in a VM (same kernel image, module, binary, model, cap and prompt, `experiments/hardware-evaluation/results/vm-rehearsal/`, `docs/research-log.md` 2026-12-05). A rehearsal, not a result: the VM runs faster than the laptop, so only ratios inside one session count. The predictions of section 9 are left as written.

| Arm | Predicted faults against S | VM faults against S | VM speed against S |
|---|---|---|---|
| P465 | 1.01 | 1.08 | 0.96 |
| D300 | 0.92 | 1.17 | 0.89 |
| D465 | 1.62 | 1.54 | 0.70 |
| D930 | 1.73 | 1.57 | 0.52 |
| G465 | 1.62 | 1.36 | 0.80 |
| G930 | 1.78 to 1.83 | 1.32 to 1.47 | 0.76 to 0.80 |

- **Held:** the order of the six planned arms (D930 worst, then D465, P about equal to stock), and that pinning experts by live probability at 465 and 930 MiB is clearly worse than stock.
- **Missed, D300:** predicted as a small gain, measured as a loss. The cliff exists but sits lower than the replay puts it.
- **Missed, the valve:** the replay had it never firing at 465 MiB. In the VM it releases about 15 experts per token there, which is why G465 (1.36) does better than D465 (1.54). The replay's trigger (the unpinned cache below a reserve) is not how the kernel calls a shrinker: it was measured that it is asked in proportion to how much reclaim scans, which under a decode loop is all the time.
- **Missed, the dense weights:** locking only the dense weights (P242) gives 0.93 of stock faults and 1.09 of its speed in the VM. The replay gives exactly stock (2,269 faults) for the same pin, because in the replay dense pages never leave the cache. The r5 page trace shows real Linux does reread them, but little: 3.9 MiB per decode token of dense weights against 345.8 MiB of experts. Small reads of that kind cost many faults per MiB, which fits a gain in faults larger than the MiB suggest. The replay's LRU keeps every recently used dense page, and real MGLRU does not.
- **Not yet explained:** why D300 loses in the VM. Candidates, none tested: the controller pins after it reads the routing log, so its set lags the model, the dense rereads above grow when pins shrink the rest of the cache, and the VM's disk is a file on another disk.
- **Arm P list.** It was found that `arms_olmoe.py` kept p00 in the held-out list of arm P when the routing came from a llama.cpp capture (named "run"). Fixed with `--exclude` (default p00). Rerun with the fix, P on the runner's prompt is 2,297 faults (1.01 of stock) against 2,291 before, so the prediction does not change.

What this means for the replay: it ranks large changes correctly and misses effects of a few percent that come from what MGLRU keeps (dense pages, young evictions) and from when pins land. The hardware runs decide the arms. The replay's use from here is the ranking, not the size.

## 11. Predicted against measured on hardware (2026-12-06)

The OLMoE arms sweep ran on the laptop: custom kernel, OLMoE at 1,254 MiB, prompt p00, 120 tokens, 11 arms by 3 runs at first, all 33 valid, later extended to 5 runs (`experiments/hardware-evaluation/results/olmoe_arms_hardware_summary.csv`, `docs/research-log.md` 2026-12-06). Faults against stock, with the replay prediction of section 9 (written before any run), the VM rehearsal and the hardware:

| Arm | Replay | VM | Hardware | Hardware speed against stock |
|---|---|---|---|---|
| S | 1.00 | 1.00 | 1.00 | 1.00 |
| P242 (dense weights only) | 1.00 | 0.93 | 0.91 | 1.08 |
| P465 | 1.01 | 1.08 | 1.04 | 0.96 |
| D300 | 0.92 | 1.17 | 1.16 | 0.87 |
| G300 | 0.92 | 1.22 | 1.20 | 0.84 |
| D465 | 1.62 | 1.54 | 1.49 | 0.71 |
| G465 | 1.62 | 1.36 | 1.32 | 0.80 |
| D930 | 1.73 | 1.57 | 1.51 | 0.53 |
| G930 | 1.78 to 1.83 | 1.32 to 1.47 | 1.31 | 0.80 |

The hardware columns are means of 5 runs per arm (`olmoe_arms_hardware_summary_5reps.csv`, 55 runs). The VM comparison in section 10 was made against the first 3 runs per arm, so differences of 0.01 to 0.03 against the figures quoted there come from the two extra runs.

P242 was not an arm of section 9. Its replay value is the static pin of the dense weights alone, run after the VM rehearsal (section 10).

- **What the replay got right:** pinning experts by live probability is worse than stock at 465 and 930 MiB, worse at 930 than at 465, and a static pin of 465 MiB is about equal to stock. These are the large effects.
- **What it got wrong:** the sign at 300 MiB (predicted 0.92, measured 1.15), the valve (predicted never firing at 465 MiB, measured about 15 releases per token, which is why G465 beats D465), and the gain from locking the dense weights (predicted none, measured 0.91 of the faults and 1.08 of the speed). The first and the last have one cause the trace already showed (section 10): real MGLRU rereads a few MiB of dense weights every token, the replay's LRU never does, and pinning experts makes that worse while pinning the dense weights removes it.
- **The VM was the better predictor:** within 0.02 of the hardware speed for every arm in its first session, and within 0.06 in faults apart from one later G930 session (1.47). For a kernel change, a rehearsal of the real binary on the real kernel image predicts better than a model of the cache, and costs no more machine time.

What this changes for the hint sweep and the fetch rule. The replay's conclusions about hints hold as rankings (a hint a token ahead is worth more than one a few layers ahead, protecting more than the working set allows is harmful), but its gains of 8 to 12 percent in faults from a live probability were never reached on hardware: the arms that pin by that probability are all slower than stock, and the one that wins pins the dense weights. The the fetch rule threshold for fetching ahead stays unmeasured, since the kernel module does not fetch and the read-ahead runs that would price a MiB against a fault were not run.

Reproduce:
```
python simulator/costbenefit.py
python simulator/arms_olmoe.py --routing experiments/hardware-evaluation/data/20261130_234015_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r5/experts.csv --label runner_prompt
python simulator/arms_olmoe.py --prompts 3 --reserve 256 --label prompts3
python simulator/arms_olmoe.py --routing experiments/hardware-evaluation/data/20261130_234015_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r5/experts.csv --budgets 58 116 232 --reserve 256 --label small_budgets
python simulator/test_hints.py
python simulator/hints.py --check-run experiments/hardware-evaluation/data/20261130_012329_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r1
python simulator/hints.py --grid --jobs 2 --resume
```

## 12. The lock grid: why lock K works, and how far it is from the best possible (2026-12-07)

Script: `simulator/lockgrid.py`. Results: `lockgrid_summary.csv` and `lockgrid_<model>.csv` in this folder.
Run with `python simulator/lockgrid.py`. Inputs are the tensor maps, the K and L lock lists in `controller/`
and `models_hardware_summary.csv` (5 reps, limit 70 percent of the file, lock 75 percent of the limit).
The decode stream of each dense model is built page by page from its tensor map in the order of use,
with one embedding row per token and the whole table again when the output layer is tied to it.
Gemma-4-E4B is left out: one token touches 2,884 MiB, less than its limit, so stock already reads
only 124 MiB per token and there is nothing to model.

**The lock rule.** With lock K at 75 percent of the limit, hardware reads every page of the token that
is not locked, again, each token, plus a little. Linux keeps almost nothing of the unlocked part:
it is a loop larger than the cache that is left, and LRU on such a loop reads all of it.

| Model | Read per token, stock (MiB) | K, hardware | K, every unlocked page | Extra on hardware | Optimum, lock as cache | Optimum, whole limit | Gap closed by K (lock / limit) |
|---|---|---|---|---|---|---|---|
| TinyLlama 1.1B | 466.5 | 279.2 | 273.6 | 2.0% | 260.7 | 154.6 | 0.91 / 0.60 |
| Qwen3-1.7B | 998.7 | 584.5 | 516.0 | 13.3% | 490.8 | 311.2 | 0.82 / 0.60 |
| Qwen3-4B | 2116.0 | 1205.1 | 1151.2 | 4.7% | 1122.5 | 708.8 | 0.92 / 0.65 |
| Qwen3.5-4B | 2335.9 | 1310.5 | 1245.4 | 5.2% | 1219.0 | 773.7 | 0.92 / 0.66 |
| Qwen3-8B | 3443.1 | 2141.2 | 1949.0 | 9.9% | 1930.0 | 1099.0 | 0.86 / 0.56 |
| Qwen3.5-9B | 3220.4 | 2202.2 | 2003.5 | 9.9% | 1990.5 | 1069.1 | 0.83 / 0.47 |

The optimum is Belady's policy on the same stream. "Lock as cache" gives it only the memory K locks,
"whole limit" gives it the whole limit. The gap closed is (stock minus K) over (stock minus optimum).

**Lock L, predicted with no fitting.** The same rule predicts L within 0.2 percent on TinyLlama
(311.5 against 310.8 MiB) and 8 percent low on Qwen3-8B (2,286 against 2,490) and Qwen3.5-9B
(2,569 against 2,811). Hardware does worse than the rule on the two larger models, as it does for K.

**What it says.**

1. K works because it turns three quarters of the limit into pages every token reads and that are never
   read again. The remaining quarter does no work for the weights at this limit.
2. With the lock as its only memory, the optimum is 7 to 16 percent below the hardware read of K (1 to 5
   percent below the every-unlocked-page rule). With the whole limit it is 41 to 51 percent below the
   hardware read. So most of what is left is in the unlocked quarter, which an LRU-like cache
   wastes on a loop. A policy that kept a fixed part of the unlocked layers (scan resistance) could take
   some of it. Lock share is the simplest knob for this.
3. More lock is better at every limit the grid tried. At 70 percent of the file, reads fall about linearly
   with the share (Qwen3-4B: 2,376, 1,950, 1,541 and 1,151 MiB at 0, 25, 50 and 75 percent). The lock share
   runs measured on hardware went the same way, up to 85 percent.
4. At limits of 50 and 40 percent of the file the same holds (the grid files). These are predictions:
   only Gemma was measured at those limits, and it is not modeled here.

**Limits.** LRU with read-around stands for Linux, which uses MGLRU. The extra 2 to 13 percent on hardware
is not modeled. KV cache and runtime memory are not modeled: "whole limit" is a floor that overstates what
any policy could get. Prompt tokens are not modeled. The OLMoE dense-weight miss of section 11 is not
explained here: the same rule gives an LRU replay with no gain from locking dense weights, as before.
