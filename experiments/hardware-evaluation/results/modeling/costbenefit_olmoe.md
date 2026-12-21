# Cost-benefit rule, OLMoE at 1,254 MiB (simulator/costbenefit.py)

Fit on 12 official runs, 1308 decode tokens from 10 on.

| Run | Pin (MiB) | ms per token | Faults per token | MiB per token |
|---|---|---|---|---|
| _K_M.gguf_cap1254mib_file_r2 | 0 | 442.1 | 2,085 | 353.5 |
| cap1254mib_file_pin314mib_r1 | 314 | 712.4 | 4,658 | 660.0 |
| cap1254mib_file_pin627mib_r1 | 627 | 780.3 | 4,273 | 717.6 |
| cap1254mib_file_pin940mib_r1 | 940 | 697.6 | 3,989 | 681.4 |
| _K_M.gguf_cap1254mib_file_r3 | 0 | 436.9 | 2,071 | 351.1 |
| cap1254mib_file_pin314mib_r2 | 314 | 695.4 | 4,667 | 663.0 |
| cap1254mib_file_pin627mib_r2 | 627 | 778.4 | 4,272 | 718.7 |
| cap1254mib_file_pin940mib_r2 | 940 | 693.9 | 3,999 | 681.4 |
| _K_M.gguf_cap1254mib_file_r4 | 0 | 456.1 | 2,089 | 352.7 |
| cap1254mib_file_pin314mib_r3 | 314 | 559.3 | 4,293 | 668.3 |
| cap1254mib_file_pin627mib_r3 | 627 | 597.8 | 3,914 | 716.3 |
| cap1254mib_file_pin940mib_r3 | 940 | 564.7 | 3,680 | 685.6 |

| Time model | ms | per fault (ms) | per MiB (ms) | R squared |
|---|---|---|---|---|
| faults only | 204.8 | 0.1127 | | 0.583 |
| faults and MiB | 183.3 | 0.0643 | 0.3291 | 0.601 |

Faults and MiB per token correlate at 0.92 across these tokens, so the split between the two terms is weak.

## Estimated time against LRU, faults only

| Setting | Estimated ms per token | Against LRU |
|---|---|---|
| lru | 460 | 1.00 |
| freq | 441 | 0.96 |
| hint here, k 8, fetch idle | 441 | 0.96 |
| hint here, k 8, fetch instant | 441 | 0.96 |
| hint here, k 8, fetch none | 441 | 0.96 |
| hint here, k 16, fetch idle | 643 | 1.40 |
| hint here, k 16, fetch instant | 643 | 1.40 |
| hint here, k 16, fetch none | 645 | 1.40 |
| hint last, k 8, fetch idle | 430 | 0.93 |
| hint last, k 8, fetch instant | 430 | 0.93 |
| hint last, k 8, fetch none | 430 | 0.93 |
| hint last, k 16, fetch idle | 646 | 1.40 |
| hint last, k 16, fetch instant | 646 | 1.40 |
| hint last, k 16, fetch none | 646 | 1.40 |
| hint prev, k 8, fetch idle | 440 | 0.96 |
| hint prev, k 8, fetch instant | 343 | 0.75 |
| hint prev, k 8, fetch none | 441 | 0.96 |
| hint prev, k 16, fetch idle | 441 | 0.96 |
| hint prev, k 16, fetch instant | 302 | 0.66 |
| hint prev, k 16, fetch none | 441 | 0.96 |

Instant fetch with emulated hints, against the live probability alone (freq). Below 1 pays.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 0.95 | 0.89 | 0.83 | 0.77 | 0.65 | 0.54 |
| 4 | 0.98 | 0.91 | 0.84 | 0.78 | 0.66 | 0.54 |
| 16 | 1.03 | 0.94 | 0.85 | 0.78 | 0.65 | 0.54 |

Rule: an expert read under LRU costs 27 faults, so a right fetch saves 3.05 ms and a wrong one costs 0.00 ms. Break-even probability p* = 0.00.

## Estimated time against LRU, faults and MiB

| Setting | Estimated ms per token | Against LRU |
|---|---|---|
| lru | 429 | 1.00 |
| freq | 410 | 0.95 |
| hint here, k 8, fetch idle | 411 | 0.96 |
| hint here, k 8, fetch instant | 411 | 0.96 |
| hint here, k 8, fetch none | 409 | 0.95 |
| hint here, k 16, fetch idle | 605 | 1.41 |
| hint here, k 16, fetch instant | 606 | 1.41 |
| hint here, k 16, fetch none | 601 | 1.40 |
| hint last, k 8, fetch idle | 399 | 0.93 |
| hint last, k 8, fetch instant | 399 | 0.93 |
| hint last, k 8, fetch none | 399 | 0.93 |
| hint last, k 16, fetch idle | 604 | 1.41 |
| hint last, k 16, fetch instant | 603 | 1.41 |
| hint last, k 16, fetch none | 603 | 1.40 |
| hint prev, k 8, fetch idle | 418 | 0.97 |
| hint prev, k 8, fetch instant | 408 | 0.95 |
| hint prev, k 8, fetch none | 409 | 0.95 |
| hint prev, k 16, fetch idle | 418 | 0.97 |
| hint prev, k 16, fetch instant | 484 | 1.13 |
| hint prev, k 16, fetch none | 409 | 0.95 |

Instant fetch with emulated hints, against the live probability alone (freq). Below 1 pays.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 1.25 | 1.17 | 1.08 | 1.01 | 0.86 | 0.70 |
| 4 | 1.28 | 1.20 | 1.11 | 1.03 | 0.87 | 0.71 |
| 16 | 1.32 | 1.22 | 1.11 | 1.03 | 0.85 | 0.69 |

Rule: an expert read under LRU costs 27 faults, so a right fetch saves 1.74 ms and a wrong one costs 1.20 ms. Break-even probability p* = 0.41.

