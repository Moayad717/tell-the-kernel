# Eviction amplification, file mode

Official runs, no stress. Read per token has the one time model load taken out. Missing = uncapped peak minus cap (research-log.md, 2026-10-18). TinyLlama rows are 200 token runs from pilot-cap-sweep, Qwen3-8B rows are 100 token runs from cliff-and-amplification.

| Model | Cap | Cap (MiB) | Cap, % of peak | Tokens | Runs | tok/s | Read per token (MiB) | Missing (MiB) | Extra read (MiB) | Amplification (min to max) | Share of model read |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3-8B | 80% | 4071 | 81% | 100 | 3 | 0.51 | 2504 | 933 | 1571 | 2.68 (2.57 to 2.77) | 52% |
| Qwen3-8B | 60% | 3070 | 61% | 100 | 3 | 0.38 | 3657 | 1934 | 1723 | 1.89 (1.86 to 1.91) | 76% |
| tinyllama-1.1b-chat-v1.0 | 80% | 577 | 84% | 200 | 3 | 2.90 | 355 | 108 | 247 | 3.28 (3.27 to 3.31) | 55% |
| tinyllama-1.1b-chat-v1.0 | 60% | 450 | 66% | 200 | 3 | 2.43 | 448 | 235 | 212 | 1.90 (1.89 to 1.92) | 69% |
| tinyllama-1.1b-chat-v1.0 | 40% | 322 | 47% | 200 | 3 | 2.00 | 606 | 363 | 243 | 1.67 (1.67 to 1.67) | 93% |
