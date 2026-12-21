# MoE streaming results (qwen3_30b)

## Speed, prompt p00 (3 repetitions at 6144 MiB, 2 at 4096)

| Arm | Cap MiB | tok/s | spread | vs stock S0 | disk MiB/token | picked fully cached | picks changed |
|---|---|---|---|---|---|---|---|
| S0 | 6144 | 3.49 | 0.03 | 1.00 | n/a | n/a | 0% |
| S | 6144 | 3.00 | 0.02 | 0.86 | 240 | 71% | 0% |
| KH | 6144 | 4.28 | 0.27 | 1.23 | 142 | 73% | 0% |
| KHB0.5 | 6144 | 5.02 | 0.12 | 1.44 | 99 | 79% | 8% |
| KHB1 | 6144 | 6.07 | 0.08 | 1.74 | 61 | 86% | 14% |
| KHB2 | 6144 | 7.52 | 0.30 | 2.15 | 34 | 92% | 24% |
| KHB4 | 6144 | 8.07 | 0.10 | 2.31 | 26 | 94% | 31% |
| S0 | 4096 | 1.90 | 0.01 | 1.00 | n/a | n/a | 0% |
| S | 4096 | 1.76 | 0.00 | 0.93 | 528 | 49% | 0% |
| KH | 4096 | 2.72 | 0.04 | 1.44 | 298 | 50% | 0% |
| KHB0.5 | 4096 | 3.30 | 0.05 | 1.74 | 201 | 64% | 11% |
| KHB1 | 4096 | 4.00 | 0.25 | 2.11 | 135 | 73% | 19% |
| KHB2 | 4096 | 5.61 | 0.14 | 2.96 | 67 | 84% | 31% |
| KHB4 | 4096 | 6.76 | 0.29 | 3.57 | 48 | 88% | 39% |

Disk MiB per token: storage reads of the process from the first generated token on (/proc/self/io), measured by the engine, so S0 (no measurement) has none. Every arm except S0 carries the same measurement callback (sampling which picked experts are cached), and S against S0 shows what it costs. Ratios are against S0, so the callback's cost counts against every change tested.

## Speed on the other prompts (6144 MiB, one run each)

| Arm | p01 tok/s | p02 tok/s |
|---|---|---|
| S0 | 3.13 | 2.61 |
| S | 2.73 | 2.27 |
| KH | 4.21 | 3.33 |
| KHB0.5 | 5.11 | 4.07 |
| KHB1 | 5.93 | 5.41 |
| KHB2 | 7.41 | 6.12 |
| KHB4 | 8.30 | 7.17 |

## Output identity (arms without a bias against S)

- KH cap 4096 p00: identical to S
- KH cap 6144 p00: identical to S
- KH cap 6144 p01: identical to S
- KH cap 6144 p02: identical to S
- S cap 4096 p00: identical to S
- S cap 6144 p00: identical to S
- S cap 6144 p01: identical to S
- S cap 6144 p02: identical to S
- S0 cap 4096 p00: identical to S
- S0 cap 6144 p00: identical to S
- S0 cap 6144 p01: identical to S
- S0 cap 6144 p02: identical to S
