# Plan: task accuracy of the cache-aware router bonus

Written 15 Dec 2026, before the accuracy runs. Follows `plan.md` and `results/summary.md`.

## Question
The bonus makes Gemma-4-26B-A4B 1.8 to 2.5 times faster under a 6 GiB limit, but moves the output away from the unchanged model (bonus 4: KLD 0.80, 79% same top token). Does it lower task accuracy, or does it pick different but equally good experts?

## Setup
- Task: GSM8K test set (1,319 grade-school math problems, openai/grade-school-math `test.jsonl`, SHA-256 3730d312…9d14), shuffled with `random.Random(0)`, taken in that order.
- Prompt: chat format, thinking off (empty thought channel), "Reason briefly, step by step, then give the final answer … Answer: <number>". Greedy, at most 512 tokens.
- Scoring: number after the last "Answer:" (else the last number) against the number after "####".
- Arms (all with the dense tensors locked and the hint on): KH (no bonus: the unchanged model's answers), KHB0.5, KHB1, KHB2, KHB4.
- Each arm runs as one llama-server under MemoryMax 6144 MiB, no swap, cold start per block of 25 questions. The cache carries over between questions within a block, as in a real server.
- Blocks are run in order and every arm finishes a block before the next block starts, so stopping early leaves all arms with the same questions.
- Stopping rule: fixed at 100 questions (4 blocks of 25), set before the run. The script stops by itself. Analysis uses every block all arms finished, so an early stop still gives a fair comparison.

## Smoke test before the plan (3 questions, not counted)
KH 3/3 at about 3.2 tok/s, 230 tokens per answer. KHB4 2/3 at about 7.4 tok/s. These questions are the first 3 of the sample and are answered again in the real run.

## Expected size
About 80 s per question for KH and 45 s for KHB4, so about 4.5 min per question over all five arms: about 100 questions in 8 hours. With 100 questions, only accuracy drops of about 8 points or more are likely to show as significant (McNemar). Smaller differences are reported as point estimates with intervals, not as "no difference".

## Predictions
- KH accuracy 85 to 93%.
- KHB0.5 and KHB1 within 3 points of KH.
- KHB2 3 to 8 points below KH.
- KHB4 5 to 15 points below KH.
- Generation speed (server timings) of KHB4 about 2 to 2.5 times KH.

## Pass or fail
- "Faster at the same accuracy" holds for a bonus if it generates at least 1.5 times as fast as KH and its accuracy is no more than 2 points below KH (point estimate), with the McNemar test not significant at 0.05. With about 100 questions this is a weak claim; it has to be stated with the interval.
- If every bonus fast enough loses more than 2 points, the result is the speed against accuracy curve, reported as measured.

## Known limits
- One task (math reasoning), one model, one machine. GSM8K is decode-heavy, which is where the bonus acts. Multiple-choice tests that answer with one letter right after the prompt would show almost no effect, because the bonus is off in the prompt pass.
- With the bonus, answers depend on what is cached, so they depend on the questions before them. The order is fixed, so reruns should be close but not identical.

## Result (run finished 16 Dec 2026, 00:45)
Full table: `results/accuracy.md` (`./run_acc.sh summary`). 100 questions per arm, all 500 answered.

| Arm | Accuracy | vs KH | McNemar p | Gen tok/s (median) | Speed vs KH |
|---|---|---|---|---|---|
| KH | 92% (85.0–95.9) | – | – | 3.11 | 1.00 |
| KHB0.5 | 94% (87.5–97.2) | +2 | 0.50 | 3.99 | 1.28 |
| KHB1 | 94% (87.5–97.2) | +2 | 0.63 | 4.92 | 1.58 |
| KHB2 | 78% (68.9–85.0) | −14 | 0.001 | 6.50 | 2.09 |
| KHB4 | 55% (45.2–64.4) | −37 | <0.001 | 7.05 | 2.27 |

Median speed per block of 25 is stable (KH 3.06–3.14, KHB4 7.01–7.45), so the ratios do not depend on the slow start of the first blocks.

### Against the predictions
- KH 85 to 93%: **held** (92%).
- KHB0.5 and KHB1 within 3 points: **held** (+2 each).
- KHB2 3 to 8 below: **wrong**, 14 below.
- KHB4 5 to 15 below: **wrong**, 37 below. KHB4 also runs into the 512-token limit 22 times against 2 for KH, so part of the loss is answers that wander and never finish.
- KHB4 speed 2 to 2.5 times KH: **held** (2.27).

### Pass or fail
- KHB1 **passes** "faster at the same accuracy": 1.58 times KH, accuracy 2 points above KH, McNemar not significant. With 100 questions this only says the loss is small, not zero: the interval allows several points either way.
- KHB0.5 keeps accuracy but is 1.28 times KH, below the 1.5 bar.
- KHB2 and KHB4 fail: the speed costs accuracy, significantly. Above a bonus of 1, the result is a speed against accuracy curve.
- KLD and same-top-token from the quality runs underrated the damage: KHB4 kept 78.6% of top tokens, but over a 250-token answer the changes add up.
