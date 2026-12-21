# Remeasure: Gemma speed in the accuracy runs, with the server's prompt cache off

Written 19 Dec 2026, before the run.

## Why
llama-server has a prompt cache (`--cache-ram`, 8192 MiB by default). It keeps the state of every finished request in anonymous memory. Under the 6 GiB limit it grew to about 4 GB over a block of 25 questions. That squeezed the page cache, slowed decoding within each block (KHB1 fell from about 4 to 1.5 tok/s), and got the server killed twice (18 Dec 23:52 and 19 Dec 01:02, round 2, KHB1 HumanEval blocks 100 and 125). `run_acc.sh` passes `--cache-ram 0` from 19 Dec 01:10 on.

Answers do not depend on it: every request starts fresh (`cache_prompt: false`), KHU (no limit) gave the same text as KH (limit) on 25 of 25 GSM8K and 25 of 25 HumanEval answers, and the per-question resume kept every finished answer. Speeds do. The speeds logged by the Gemma accuracy runs before 01:10 are low: all of round 1, the round 2 GSM8K questions, and HumanEval up to problem 149. The Qwen accuracy runs (from 02:16) and the speed runs (`run_moe.sh`, llama-completion, no server) are not affected.

## What runs
Gemma-4-26B-A4B, 6 GiB limit, the fixed server. KH, then KHB1, on GSM8K questions 0 to 24 (the first round 1 block), then KH, then KHB1, on HumanEval problems 0 to 24. One block of 25 each, cold start per block, as in rounds 1 and 2. Answers go to `data/remeasure/` (`ACC_OUT`), so the round 1 and 2 files are not touched. About 1.5 hours.

Old values on the same questions (prompt cache on): GSM8K KH 3.11, KHB1 5.10 tok/s (1.64×). HumanEval KH 3.57, KHB1 5.69 (1.59×). Medians.

## Predictions
- R1. KH text identical to the round 1 KH answers on 25 of 25 GSM8K and 25 of 25 HumanEval problems (no bias, so memory cannot change the text).
- R2. KH median speed higher than before on both tasks (more page cache left for experts).
- R3. KHB1 median speed higher than before on both tasks.
- R4. KHB1 against KH between 1.4 and 1.9 times on both tasks. Speed runs give 1.48 (Gemma) and 1.42 (Qwen). The clean Qwen accuracy runs give 1.88.
- KHB1 text may differ from round 1 (the bias depends on what is cached). Its accuracy on these 25 is reported, not tested.

## Use
The remeasured KH and KHB1 speeds replace the old ones in the explainer and the paper wherever accuracy-run speeds are quoted. Accuracy figures stay as they are.

## Result (run finished 19 Dec 2026, 12:05)
Answers in `data/remeasure/`, log `data/remeasure.log`. Command: for TASK in gsm8k and humaneval, `TASK=$t ARMS="KH KHB1" START=0 N=25 ACC_OUT="$PWD/data/remeasure/$t" ./run_acc.sh run`. Medians, tok/s:

| Task, 25 each | KH before → after | KHB1 before → after | KHB1 / KH before → after |
|---|---|---|---|
| GSM8K | 3.11 → 3.97 | 5.10 → 6.49 | 1.64 → 1.64 |
| HumanEval | 3.57 → 4.68 | 5.69 → 7.65 | 1.59 → 1.63 |

- R1: **held**. KH text identical to the earlier KH answers on 25 of 25 GSM8K and 25 of 25 HumanEval problems.
- R2 and R3: **held**. With the prompt cache off, both arms are 25 to 34% faster.
- R4: **held** (1.64 and 1.63).

KHB1 text changed on 24 of 25 GSM8K answers and 4 of 25 HumanEval answers, as allowed: the bonus depends on what is cached. Its score on these 25: GSM8K 23 (before 24), HumanEval 24 (before 25). Not tested, and not added to the accuracy totals.

### Use
The prompt cache slowed both arms by about the same factor, so the speed ratios of the accuracy runs (round 1: 1.58 for KHB1; round 2: 1.55 and 1.54) stand. Absolute tok/s from Gemma accuracy runs before 19 Dec 01:10 are about 25% low and are not quoted as speeds. The paper's absolute speeds come from the speed runs, which do not use the server.
