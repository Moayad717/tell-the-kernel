# GSM8K accuracy under a 6 GiB memory limit (Gemma-4-26B-A4B Q4_K_M)

Questions answered by every arm: 100. Accuracy below is on those questions only.

| Arm | correct | accuracy | 95% CI | vs KH | KH right, arm wrong | KH wrong, arm right | McNemar p | gen tok/s (median) | tokens/answer (mean) | hit token limit |
|---|---|---|---|---|---|---|---|---|---|---|
| KH | 92/100 | 92.0% | 85.0 to 95.9% | - | - | - | - | 3.11 | 269 | 2 |
| KHB0.5 | 94/100 | 94.0% | 87.5 to 97.2% | +2.0 pts | 0 | 2 | 0.500 | 3.99 | 264 | 0 |
| KHB1 | 94/100 | 94.0% | 87.5 to 97.2% | +2.0 pts | 1 | 3 | 0.625 | 4.92 | 266 | 2 |
| KHB2 | 78/100 | 78.0% | 68.9 to 85.0% | -14.0 pts | 15 | 1 | 0.001 | 6.50 | 285 | 6 |
| KHB4 | 55/100 | 55.0% | 45.2 to 64.4% | -37.0 pts | 38 | 1 | 0.000 | 7.05 | 321 | 22 |

KH has no bias, so its answers are those of the unchanged model (bit-identical output was checked in the speed runs). The bias arms change which experts run during generation only (the prompt pass is unchanged). Each arm runs as one long-lived llama-server under the memory limit, so the cache carries over between questions, as in real use. McNemar: exact two-sided test on the questions where KH and the arm disagree.

