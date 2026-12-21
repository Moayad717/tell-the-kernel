# qwen3_30b: GSM8K accuracy, KH against KHB1 (plan_qwen3_30b.md)

## GSM8K: 200 questions answered by both

| Arm | correct | accuracy | 95% CI | gen tok/s (median) | tokens/answer (mean) | hit token limit |
|---|---|---|---|---|---|---|
| KH (unchanged model) | 189/200 | 94.5% | 90.4 to 96.9% | 2.85 (with the limit, 25 answers) | 188 | 5 |
| KHB1 | 186/200 | 93.0% | 88.6 to 95.8% | 5.35 | 191 | 5 |

KHB1 vs KH: -1.5 points; KH right and KHB1 wrong 3, the reverse 0; exact McNemar p = 0.250.

95% interval for the difference (paired): -3.2 to +0.2 points.

Identity check, KHU (no memory limit) against KH (6 GiB limit), same questions: acc: 25/25 identical.

