# MoE streaming results (gemma4_26b)

## Speed, prompt p00 (3 repetitions at 6144 MiB, 2 at 4096)

| Arm | Cap MiB | tok/s | spread | vs stock S0 | disk MiB/token | picked fully cached | picks changed |
|---|---|---|---|---|---|---|---|
| S0 | 6144 | 3.35 | 0.14 | 1.00 | n/a | n/a | 0% |
| S | 6144 | 3.00 | 0.32 | 0.89 | 225 | 68% | 0% |
| H | 6144 | 3.59 | 0.28 | 1.07 | 182 | 66% | 0% |
| K | 6144 | 3.46 | 0.11 | 1.03 | 212 | 68% | 0% |
| KH | 6144 | 3.92 | 0.05 | 1.17 | 174 | 65% | 0% |
| KHB0.5 | 6144 | 5.13 | 0.11 | 1.53 | 100 | 78% | 11% |
| KHB1 | 6144 | 6.25 | 0.07 | 1.87 | 68 | 85% | 20% |
| KHB2 | 6144 | 7.58 | 0.38 | 2.26 | 40 | 91% | 32% |
| KHB4 | 6144 | 8.42 | 0.15 | 2.51 | 26 | 94% | 40% |
| KHB8 | 6144 | 8.45 | 0.28 | 2.52 | 23 | 94% | 45% |
| HB4 | 6144 | 7.68 | 0.31 | 2.29 | 33 | 94% | 39% |
| S0 | 4096 | 1.66 | 0.01 | 1.00 | n/a | n/a | 0% |
| S | 4096 | 1.61 | 0.01 | 0.97 | 554 | 35% | 0% |
| H | 4096 | 2.24 | 0.06 | 1.35 | 432 | 35% | 0% |
| K | 4096 | 1.98 | 0.01 | 1.19 | 513 | 36% | 0% |
| KH | 4096 | 2.73 | 0.02 | 1.64 | 390 | 36% | 0% |
| KHB0.5 | 4096 | 3.29 | 0.02 | 1.98 | 260 | 53% | 14% |
| KHB1 | 4096 | 4.05 | 0.05 | 2.44 | 174 | 65% | 25% |
| KHB2 | 4096 | 4.91 | 0.05 | 2.96 | 100 | 77% | 37% |
| KHB4 | 4096 | 5.34 | 0.11 | 3.22 | 79 | 80% | 43% |
| KHB8 | 4096 | 5.50 | 0.12 | 3.31 | 75 | 81% | 45% |
| HB4 | 4096 | 4.32 | 0.17 | 2.60 | 102 | 80% | 43% |

Disk MiB per token: storage reads of the process from the first generated token on (/proc/self/io), measured by the engine, so S0 (no measurement) has none. Every arm except S0 carries the same measurement callback (sampling which picked experts are cached), and S against S0 shows what it costs. Ratios are against S0, so the callback's cost counts against every change tested.

## Speed on the other prompts (6144 MiB, one run each)

| Arm | p01 tok/s | p02 tok/s |
|---|---|---|
| S0 | 3.36 | 3.66 |
| S | 3.16 | 3.43 |
| H | 3.65 | 3.81 |
| K | 3.48 | 3.80 |
| KH | 4.21 | 4.34 |
| KHB0.5 | 5.60 | 5.33 |
| KHB1 | 6.30 | 6.22 |
| KHB2 | 8.00 | 7.78 |
| KHB4 | 8.40 | 8.30 |
| KHB8 | 8.64 | 8.45 |
| HB4 | 7.91 | 7.82 |

## Output identity (arms without a bias against S)

- H cap 4096 p00: identical to S
- H cap 6144 p00: identical to S
- H cap 6144 p01: identical to S
- H cap 6144 p02: identical to S
- K cap 4096 p00: identical to S
- K cap 6144 p00: identical to S
- K cap 6144 p01: identical to S
- K cap 6144 p02: identical to S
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

## Official rerun (drop_caches + recorder, sudo), prompt p00

| Arm | Cap MiB | tok/s | spread | vs stock S0 | disk MiB/token |
|---|---|---|---|---|---|
| S0 | 6144 | 3.30 | 0.02 | 1.00 | n/a |
| S | 6144 | 3.11 | 0.01 | 0.94 | 224 |
| H | 6144 | 3.51 | 0.15 | 1.06 | 184 |
| K | 6144 | 3.41 | 0.02 | 1.03 | 211 |
| KH | 6144 | 4.05 | 0.08 | 1.23 | 171 |
| KHB1 | 6144 | 5.98 | 0.26 | 1.81 | 70 |
| KHB2 | 6144 | 7.50 | 0.47 | 2.27 | 34 |
| KHB4 | 6144 | 8.27 | 0.21 | 2.50 | 24 |
| KHB8 | 6144 | 8.38 | 0.24 | 2.54 | 22 |
| HB4 | 6144 | 7.87 | 0.02 | 2.38 | 30 |
| S0 | 4096 | 1.60 | 0.01 | 1.00 | n/a |
| S | 4096 | 1.56 | 0.01 | 0.97 | 554 |
| H | 4096 | 2.25 | 0.11 | 1.40 | 440 |
| K | 4096 | 1.88 | 0.00 | 1.17 | 515 |
| KH | 4096 | 2.64 | 0.01 | 1.65 | 392 |
| KHB1 | 4096 | 3.92 | 0.11 | 2.45 | 174 |
| KHB2 | 4096 | 4.97 | 0.01 | 3.11 | 99 |
| KHB4 | 4096 | 5.21 | 0.01 | 3.26 | 80 |
| KHB8 | 4096 | 5.55 | 0.06 | 3.47 | 72 |
| HB4 | 4096 | 4.27 | 0.23 | 2.67 | 101 |

| Arm | p01 tok/s | p02 tok/s |
|---|---|---|
| S0 | 3.15 | 3.46 |
| S | 2.99 | 3.27 |
| H | 3.77 | 3.64 |
| K | 3.33 | 3.59 |
| KH | 4.11 | 4.11 |
| KHB1 | 6.83 | 5.62 |
| KHB2 | 7.68 | 7.20 |
| KHB4 | 8.31 | 8.42 |
| KHB8 | 8.60 | 8.09 |
| HB4 | 7.82 | 7.73 |

Arm match check against each run's moe report: all 70 runs consistent.


## Quality: teacher-forced on the unchanged model's own answers (3 prompts, first 512 tokens, last 256 scored)

| Arm | Cap MiB | mean KLD | KLD 99% | same top token | picks changed |
|---|---|---|---|---|---|
| KH | 6144 | 0.0000 | 0.000 | 100.0% | 0% |
| KHB0.5 | 6144 | 0.0363 | 0.489 | 95.3% | 11% |
| KHB1 | 6144 | 0.1016 | 1.562 | 91.8% | 18% |
| KHB2 | 6144 | 0.4630 | 5.328 | 83.9% | 33% |
| KHB4 | 6144 | 0.7951 | 7.212 | 78.6% | 41% |
| KHB8 | 6144 | 0.8003 | 8.000 | 77.0% | 42% |
| KHB2 | 4096 | 0.3886 | 4.451 | 85.1% | 37% |
| KHB4 | 4096 | 0.7430 | 8.099 | 80.8% | 42% |

KH has no bias, so its KLD should be about 0: it checks the method. For scale, Q4_K_M against the full-precision model is commonly a KLD of a few hundredths and 90 to 97% same top token.

