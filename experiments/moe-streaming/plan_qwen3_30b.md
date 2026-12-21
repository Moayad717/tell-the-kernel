# Second MoE model: Qwen3-30B-A3B-Instruct-2507

Written 16 Dec 2026, before the model was downloaded and before any run. Question: do the Gemma results hold for a second model from another family? The Gemma results are hint and lock lossless, and bonus 1 faster at the same accuracy.

## Model
Qwen3-30B-A3B-Instruct-2507, Q4_K_M (bartowski), 18,632,183,808 bytes, SHA-256 382b4f5a…3a95. It has 48 layers, 128 experts and 8 used per token, and no thinking mode. Expert data is 16,740 MiB (94% of the file), about 2.5 to 2.9 MiB per expert. A token touches about 1,040 MiB of expert data, against about 900 MiB for Gemma.
Maps come from the file header (`analysis/gguf_map.py --url`, no download needed): `tensor_map_qwen3_30b.csv`, `expert_map_qwen3_30b.csv`, `gguf_summary_qwen3_30b.txt`. The lock list is `controller/pin_list_qwen3_30b_dense.csv`: every non-expert tensor in order of use, 856 MiB. It is built with `make_pin_list.py --skip-sparse`, because Qwen has a separate output layer and reads only a few rows of `token_embd` per token. The same method rebuilds the Gemma list exactly.

## Runs (`run_remaining.sh`, after Gemma round 2)
1. Function check: one 24-token run with lock, hint and bonus 1 under 6 GiB. It must report a lock, routing picks and bonus changes, or Qwen is skipped and reported as not working.
2. Speed: `MOE_MODEL=qwen3_30b ARMS_SPEED="S0 S KH KHB0.5 KHB1 KHB2 KHB4" ./run_moe.sh speed`, the same design as Gemma: 128 tokens, 3 prompts, caps 6144 and 4096 MiB, and 3 repetitions at 6144 on p00. The no-sudo path (fadvise cold start, disk counter). The Gemma official sudo rerun matched it.
3. Accuracy: `MOE_MODEL=qwen3_30b ./run_acc.sh qwen`. KH under the limit on GSM8K questions 0 to 24, then KHU (no limit) on the same 25 as an identity check, then KH (or KHU if identical) and KHB1 on questions 0 to 199. The same sample, scoring and server setup as Gemma, with the chat format `<|im_start|>`/`<|im_end|>`.
Not run for Qwen: the KLD quality phase (round 1 showed accuracy is the measure that matters), HumanEval, and the official sudo rerun.

## Predictions
- Function check passes. Arms without a bonus print the same text as S.
- Qwen's training balances expert use more strongly than Gemma's, so fewer picks hit the cache and it reads more per token than Gemma at the same cap.
- Speed at 6 GiB: KH 1.1 to 1.4 times S0. KHB1 1.4 to 2.2 times S0. KHB4 at least 2 times S0.
- At 4 GiB: KH 1.3 to 1.8 times S0.
- GSM8K: KH 88 to 96%. KHU identical to KH on 25 of 25. KHB1 within 2 points of KH, McNemar not significant.

## Pass or fail
The same bar as Gemma. KHB1 holds "faster at the same accuracy" if its point estimate is no more than 2 points below KH, McNemar is not significant at 0.05, and its decode speed is at least 1.5 times KH's under the limit. Speed for this bar comes from the speed runs (KHB1 against KH, 6 GiB). Whatever comes out is reported as measured, including a model where the bonus does nothing.

## Result (run finished 19 Dec 2026, 06:58)
Speed: `results/qwen3_30b/summary.md`. Accuracy: `results/accuracy_qwen3_30b.md`. Log: `data/remaining.log`. All Qwen runs used the fixed server (prompt cache off, `plan_remeasure.md`).

| Arm | tok/s 6 GiB | vs S0 | MiB read/token | tok/s 4 GiB | vs S0 |
|---|---|---|---|---|---|
| S0 | 3.49 | 1.00 | – | 1.90 | 1.00 |
| KH | 4.28 | 1.23 | 142 | 2.72 | 1.44 |
| KHB1 | 6.07 | 1.74 | 61 | 4.00 | 2.11 |
| KHB4 | 8.07 | 2.31 | 26 | 6.76 | 3.57 |

GSM8K, 200 questions: KH 94.5% (90.4–96.9), KHB1 93.0% (88.6–95.8). Difference −1.5 points (−3.2 to +0.2), discordant 3 / 0 (all three against KHB1), McNemar p 0.25. Accuracy-run speed: KH 2.85 (limit, questions 0 to 24), KHB1 5.35 tok/s (1.88 times).

### Against the predictions
- Function check: **held**. Arms without a bonus print the same text as S on all four prompt and cap pairs.
- Fewer picks cached and more reads per token than Gemma at the same cap: **wrong**. S reads a little more at 6 GiB (240 against 225 MiB per token) but less at 4 GiB (528 against 554), more of its picks are fully cached (71% against 68% at 6 GiB), and KH reads less than Gemma's KH (142 against 174).
- Speed at 6 GiB: KH 1.1 to 1.4 (**held**, 1.23), KHB1 1.4 to 2.2 (**held**, 1.74), KHB4 at least 2 (**held**, 2.31). At 4 GiB, KH 1.3 to 1.8: **held** (1.44).
- GSM8K: KH 88 to 96% (**held**, 94.5%), KHU identical to KH on 25 of 25 (**held**), KHB1 within 2 points with McNemar not significant (**held**, −1.5, p 0.25).

### Pass or fail
KHB1 **fails** the bar on speed, narrowly. Accuracy passes (−1.5 points, not significant), but the bar takes speed from the speed runs, where KHB1 is 1.42 times KH at 6 GiB (6.07 / 4.28), under 1.5. On the same measure Gemma's official rerun gives 1.48. In the accuracy runs KHB1 is 1.88 times KH. Reported as: same accuracy within the test's power, 1.74 times stock and 1.42 times KH. The three discordant questions all go against KHB1, so a small loss is possible; 200 questions cannot rule out 3 points.
