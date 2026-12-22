# The lock against a bounded-cache bypass, and the kernel-side arms

Written by `analysis/analyze_bounded_cache.py` from `experiments/bounded-cache/data/` (plan: `experiments/bounded-cache/plan.md`). 108 of 108 single-process runs counted, 3 reps, kernel 7.0.0-48, cap 70% of the file.

## First prompt (p00): tokens per second, mean (spread)

| Model | S | K | KH | KD | KDS | B | KD / K | KD / B | KD / S |
|---|---|---|---|---|---|---|---|---|---|
| TinyLlama | 2.32 (0.05) | 4.06 (0.04) | 3.96 (0.27) | 6.46 (0.18) | 5.91 (0.22) | 6.32 (0.12) | 1.59 | 1.02 | 2.79 |
| Qwen3-1.7B | 1.17 (0.01) | 1.84 (0.01) |  | 3.19 (0.13) |  | 3.37 (0.05) | 1.73 | 0.95 | 2.74 |
| Qwen3-4B | 0.58 (0.01) | 1.13 (0.02) |  | 1.76 (0.12) |  | 1.82 (0.03) | 1.56 | 0.97 | 3.02 |
| Qwen3.5-4B | 0.52 (0.02) | 0.99 (0.04) |  | 1.61 (0.06) |  | 1.63 (0.05) | 1.62 | 0.99 | 3.10 |
| Qwen3-8B | 0.42 (0.03) | 0.76 (0.01) | 0.79 (0.02) | 1.12 (0.02) | 0.90 (0.03) | 1.21 (0.00) | 1.47 | 0.93 | 2.70 |
| Qwen3.5-9B | 0.40 (0.00) | 0.72 (0.00) |  | 1.21 (0.03) |  | 1.19 (0.01) | 1.69 | 1.02 | 3.03 |

Read per decode token (MiB), and text identical to stock in every run (yes/no):

| Model | S | K | KH | KD | KDS | B |
|---|---|---|---|---|---|---|
| TinyLlama | 450 yes | 268 yes | 324 yes | 277 yes | 278 yes | 284 yes |
| Qwen3-1.7B | 985 yes | 527 yes |  | 562 yes |  | 569 yes |
| Qwen3-4B | 2099 yes | 1123 yes |  | 1056 yes |  | 1069 yes |
| Qwen3.5-4B | 2333 yes | 1220 yes |  | 1136 yes |  | 1142 yes |
| Qwen3-8B | 3287 yes | 1931 yes | 2190 yes | 1632 yes | 1942 yes | 1595 yes |
| Qwen3.5-9B | 3202 yes | 1985 yes |  | 1572 yes |  | 1588 yes |

## Second prompt (q1): tokens per second, mean (spread)

| Model | S | K | KD | B | KD / K | KD / B | KD / S |
|---|---|---|---|---|---|---|---|
| TinyLlama | 2.32 (0.01) | 4.10 (0.05) | 6.48 (0.26) | 6.39 (0.06) | 1.58 | 1.01 | 2.79 |
| Qwen3-8B | 0.46 (0.09) | 0.76 (0.00) | 1.13 (0.03) | 1.21 (0.01) | 1.49 | 0.93 | 2.44 |

Read per decode token (MiB), and text identical to stock in every run (yes/no):

| Model | S | K | KD | B |
|---|---|---|---|---|
| TinyLlama | 454 yes | 268 yes | 277 yes | 284 yes |
| Qwen3-8B | 2916 yes | 1931 yes | 1632 yes | 1595 yes |

KD against B by the spread rule (p00): TinyLlama tie (+2%), Qwen3-1.7B B faster (-5%), Qwen3-4B tie (-3%), Qwen3.5-4B tie (-1%), Qwen3-8B B faster (-7%), Qwen3.5-9B tie (+2%); q1: TinyLlama tie, Qwen3-8B B faster.

## Two copies of Qwen3-8B on one file, one cgroup of 3,830 MiB

| Arm | Rep | Copy A tok/s | Copy B tok/s | Sum | Exits | Peak MiB | OOM kills | Texts equal |
|---|---|---|---|---|---|---|---|---|
| KD2 | 1 | 0.72 | 0.71 | 1.43 | 0/0 | 3830 | 0 | yes |
| KDS2 | 1 | 0.44 | 0.45 | 0.89 | 0/0 | 3830 | 0 | yes |
| B2 | 1 | 0.36 | 0.36 | 0.72 | 0/0 | 3763 | 0 | yes |
| KD2 | 2 | 0.77 | 0.92 | 1.69 | 0/0 | 3830 | 0 | yes |
| KDS2 | 2 | 0.44 | 0.44 | 0.88 | 0/0 | 3830 | 0 | yes |
| B2 | 2 | 0.36 | 0.37 | 0.73 | 0/0 | 3762 | 0 | yes |
| KD2 | 3 | 0.72 | 0.69 | 1.41 | 0/0 | 3830 | 0 | yes |
| KDS2 | 3 | 0.44 | 0.44 | 0.88 | 0/0 | 3830 | 0 | yes |
| B2 | 3 | 0.36 | 0.36 | 0.72 | 0/0 | 3763 | 0 | yes |
| B2big | 1 |  |  |  | 137/137 | 3830 | 2 | NA |

Sum of both copies, mean (spread): KD2 1.51 (0.28), KDS2 0.88 (0.01), B2 0.72 (0.01). One copy alone at the single cap (KD, 6 threads): 1.12.

## Predictions (plan sections 4, 7, 8, 9)

| | Result | Measured |
|---|---|---|
| Y1 | held | B text identical to S in every run: TinyLlama True, Qwen3-8B True |
| Y2 | held | every B run exits 0, no OOM, peak under the cap: peaks TinyLlama 420 of 445, Qwen3-8B 3316 of 3355 |
| Y3 | held | B /proc read_bytes against the code's count, largest gap 1.0% over 24 runs |
| Y4 | MISSED | B read per token: TinyLlama 284 (K 268, predicted 300-380 and above K); Qwen3-8B 1595 (K 1931, predicted within 15%: -17%) |
| Y5 | held | B / K: TinyLlama 1.56, Qwen3-8B 1.59 (predicted 1.0-1.6, beyond the spread) |
| Y6 | held | B / S: TinyLlama 2.73, Qwen3-8B 2.90 |
| Z1 | held | KH text identical to S |
| Z2 | MISSED | Qwen3-8B KH / K 1.03 (predicted 1.1-1.4, beyond the spread) |
| Z3 | held | TinyLlama KH / K 0.98 (predicted 0.95-1.2) |
| Z4 | MISSED | Qwen3-8B KH read per token 2190 against K 1931 (+13%, predicted within 10%) |
| Z5 | held | B above KH: TinyLlama B/KH 1.60, Qwen3-8B B/KH 1.54 |
| D1 | held | KD text identical to S |
| D2 | MISSED | KD / K: TinyLlama 1.59 (predicted 1.2-1.5), Qwen3-8B 1.47 (1.3-1.7); beyond the spread on both |
| D3 | MISSED | KD / B: TinyLlama 1.02, Qwen3-8B 0.93 (predicted 0.75-1.0) |
| D4 | held | KD read per token against B's: TinyLlama 277 / 284 (-3%), Qwen3-8B 1632 / 1595 (+2%) |
| F1 | held | KD and B text identical to S on the four models |
| F2 | MISSED | KD / K: Qwen3-1.7B 1.73, Qwen3-4B 1.56, Qwen3.5-4B 1.62, Qwen3.5-9B 1.69 (predicted 1.3-1.7, beyond the spread) |
| F3 | held | KD / B: Qwen3-1.7B 0.95, Qwen3-4B 0.97, Qwen3.5-4B 0.99, Qwen3.5-9B 1.02 (predicted 0.8-1.15) |
| F4 | held | KD / S: Qwen3-1.7B 2.74, Qwen3-4B 3.02, Qwen3.5-4B 3.10, Qwen3.5-9B 3.03 (predicted 2.0-3.5) |
| P1 | held | KD2 and KDS2: 6 runs, all exits 0, no OOM kill, texts equal in all: True |
| P2 | held | B2-big: exits 137/137, OOM kills 2, peak 3830 MiB |
| P3 | held | KD2 / B2 summed speed 2.09 (predicted at least 1.3) |
| P4 | MISSED | KDS2 / KD2 summed speed 0.58 (predicted at least 1) |
| Q1 | held | KD / K on q1 against p00: TinyLlama 1.58 vs 1.59, Qwen3-8B 1.49 vs 1.47 |
| Q2 | held | KD and B text identical to S on q1 |

