| Model | S tok/s | K tok/s | Ratio | S pred | K pred | Ratio pred | S read MiB/token | K read MiB/token |
|---|---|---|---|---|---|---|---|---|
| tinyllama | 0.0960 ± 0.0209 | 0.2570 ± 0.0005 | 2.68 | 0.161 | 0.265 | 1.64 | 577 | 281 |
| qwen3_1_7b | 0.0663 ± 0.0018 | 0.1051 ± 0.0002 | 1.59 | 0.042 | 0.071 | 1.69 | 1118 | 733 |
| qwen3_4b | 0.0217 ± 0.0020 | 0.0630 ± 0.0000 | 2.91 | 0.036 | 0.061 | 1.73 | 2395 | 1337 |

Read MiB/token is the whole run's disk reads (load and prompt included) over the generated tokens, so it is an upper bound.
Pass rules (plan.md): cliff = S below half of fast; lock helps = K/S >= 1.2 on two models; prediction = within 25%.
