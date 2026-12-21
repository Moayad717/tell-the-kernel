# Round 2: more GSM8K questions and HumanEval (plan_round2.md)

## GSM8K: 300 questions answered by both

| Arm | correct | accuracy | 95% CI | gen tok/s (median) | tokens/answer (mean) | hit token limit |
|---|---|---|---|---|---|---|
| KH (unchanged model) | 281/300 | 93.7% | 90.3 to 95.9% | 3.11 (with the limit, 100 answers) | 273 | 6 |
| KHB1 | 283/300 | 94.3% | 91.1 to 96.4% | 4.83 | 274 | 10 |

KHB1 vs KH: +0.7 points; KH right and KHB1 wrong 3, the reverse 5; exact McNemar p = 0.727.

95% interval for the difference (paired): -1.2 to +2.5 points.

## HumanEval (pass@1, greedy): 164 questions answered by both

| Arm | correct | accuracy | 95% CI | gen tok/s (median) | tokens/answer (mean) | hit token limit |
|---|---|---|---|---|---|---|
| KH (unchanged model) | 157/164 | 95.7% | 91.5 to 97.9% | 3.57 (with the limit, 25 answers) | 254 | 4 |
| KHB1 | 157/164 | 95.7% | 91.5 to 97.9% | 5.51 | 250 | 3 |

KHB1 vs KH: +0.0 points; KH right and KHB1 wrong 0, the reverse 0; exact McNemar p = 1.000.

95% interval for the difference (paired): +0.0 to +0.0 points.

Identity check, KHU (no memory limit) against KH (6 GiB limit), same questions: acc: 25/25 identical; acc_humaneval: 25/25 identical.

