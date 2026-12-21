# Accuracy round 2: more GSM8K questions and a second task (HumanEval)

Written 16 Dec 2026, before any round 2 run. Round 1 (`plan_accuracy.md`, 100 GSM8K questions) found bonus 1 (KHB1) at 94% against 92% for the unchanged model (KH), at 1.58 times KH's decode speed. With 100 questions the paired interval still allows a loss of several points, and one task is one task. Round 2 narrows the first and adds a second task. Only KH and KHB1 are run: the other bonuses are settled.

## What runs (`./run_acc.sh round2`, in this order)
1. **Identity check.** KH without the memory limit (arm KHU) on GSM8K questions 0 to 24, compared with the round 1 KH answers (6 GiB limit). KH has no bias, so its text should not depend on memory. The speed runs showed this for three prompts. If all 25 answers are identical, KHU stands in for KH in the rest of round 2. KHU is the same server, flags, threads and CPUs, with no memory limit, so it runs faster and round 2 takes about 9 hours instead of about 15. If any answer differs, KH runs with the limit for the rest (fallback, automatic).
2. **GSM8K questions 100 to 299** (same shuffled sample as round 1), KH or KHU and KHB1, blocks of 25, cold start per block as in round 1. Together with round 1 this gives 300 questions.
3. **HumanEval problems 0 to 24 with KH under the limit.** This gives a decode speed baseline for code, and a second identity check against KHU.
4. **All 164 HumanEval problems**, KH or KHU and KHB1, in the original order, blocks of 25. Prompt: the problem's signature and docstring, and a request for the whole function in one code block. Greedy decoding, thinking off, at most 768 tokens. Scoring: the problem's own tests run on the answer in a separate process, with no network, 2 GiB of memory and a 20 s limit. The scorer passes all 164 reference solutions and fails stub answers.

KHB1 always runs under the 6 GiB limit: with a bias, the answer depends on what is in memory. Stopping rule: fixed at 300 GSM8K questions and 164 HumanEval problems, with no look at results in between.

## Predictions
- Identity: KHU text identical to KH on 25 of 25 GSM8K questions and 25 of 25 HumanEval problems.
- GSM8K, 300 questions: KH 89 to 94%. KHB1 within 2 points of KH, McNemar not significant. The 95% interval for the paired difference has a lower end no worse than −4 points.
- HumanEval: KH pass@1 75 to 92%. KHB1 within 3 points of KH, McNemar not significant. Code may be more fragile than arithmetic, because one changed token can break a program.
- Speed: KHB1's median decode speed on GSM8K is 4.5 to 5.5 tok/s (round 1: 4.92). On HumanEval, KHB1 is at least 1.4 times KH under the limit (problems 0 to 24).

## Pass or fail
- KHB1 holds "faster at the same accuracy" on a task if its point estimate is no more than 2 points below KH, McNemar is not significant at 0.05, and it decodes at least 1.5 times as fast as KH under the limit. The same bar as round 1.
- Reported for each task separately. If it holds on GSM8K and fails on HumanEval, the claim is limited to the task where it holds, and the code result is reported as measured.

## Known limits
- One model (Gemma-4-26B-A4B). A second MoE model would need an 18 GB download, which takes about 1.5 days on this connection; it is planned separately.
- KH's speed in round 2 comes from round 1 (GSM8K) and from HumanEval problems 0 to 24 (code), not from every question.
- 300 questions still cannot rule out a 2 to 3 point loss; the interval is reported.

## Result (run finished 19 Dec 2026, 01:27)
Full tables: `results/accuracy_round2.md`. Log: `data/remaining.log`. All 300 GSM8K questions and all 164 HumanEval problems answered by both arms.

| Task | KH (unchanged model) | KHB1 | Difference (95% CI, paired) | Discordant (KH only / KHB1 only) | McNemar p | Speed KHB1 / KH |
|---|---|---|---|---|---|---|
| GSM8K, 300 | 93.7% (90.3–95.9) | 94.3% (91.1–96.4) | +0.7 (−1.2 to +2.5) | 3 / 5 | 0.73 | 1.55 (4.83 / 3.11) |
| HumanEval, 164 | 95.7% (91.5–97.9) | 95.7% (91.5–97.9) | 0.0 (0 to 0) | 0 / 0 | 1.00 | 1.54 (5.51 / 3.57) |

On HumanEval the two arms pass and fail exactly the same problems.

### Against the predictions
- Identity: **held**. KHU text identical to KH on 25 of 25 GSM8K and 25 of 25 HumanEval answers, so KHU stood in for KH.
- GSM8K KH 89 to 94%: **held** (93.7%). KHB1 within 2 points, McNemar not significant, lower end no worse than −4: **held** (+0.7, p 0.73, −1.2).
- HumanEval KH 75 to 92%: **wrong**, 95.7%. The model is better at these problems than expected. KHB1 within 3 points, McNemar not significant: **held** (0.0, p 1.00).
- KHB1 median GSM8K speed 4.5 to 5.5 tok/s: **held** (4.83). HumanEval KHB1 at least 1.4 times KH on problems 0 to 24: **held** (5.69 / 3.57 = 1.59).

### Pass or fail
KHB1 **passes** "faster at the same accuracy" on both tasks.

### Incident: the server's prompt cache
llama-server keeps every finished request's state in memory (`--cache-ram`, 8 GiB by default). Under the 6 GiB limit this squeezed the page cache, slowed decoding within each block, and got the KHB1 server killed twice (18 Dec 23:52 and 19 Dec 01:02, HumanEval blocks 100 and 125). The chain resumed at the next unanswered question both times. `run_acc.sh` passes `--cache-ram 0` from 19 Dec 01:10 (HumanEval problem 156 on). Answers are not affected: requests start fresh and KHU matched KH on all 50 identity answers. The accuracy-run speeds above are, so they were remeasured with the cache off (`plan_remeasure.md`).
