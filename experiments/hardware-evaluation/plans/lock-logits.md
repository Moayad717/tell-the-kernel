# Does the lock change the logits?

Written 2026-12-16, before any run. Script: `experiments/hardware-evaluation/lock_logits.sh`.

## Question

The output check so far compares generated text only (`docs/report.md`, output identity). A lock that changed a weight, a read or a computation could change the logits without changing the greedy text. This check compares the full output distributions of stock and the lock.

## Setup

* Models: TinyLlama 1.1B and Qwen3-4B, the two models of the lock-fraction study.
* Cap and lock as arm K of that study: cap 70% of the file (`MemoryMax`, swap off), lock 75% of the cap from `controller/pin_list_<model>_K.csv`.
* Tool: `llama-perplexity` from the patched llama.cpp build. Stock first with `--kl-divergence-base` (saves the logits), then K with `--kl-divergence` against that file.
* Text: the first 40,000 bytes of `docs/research-log.md` at commit `c3bfb64` (fixed, sha256 recorded), context 128, batch 128, 32 chunks (2,048 scored tokens), 6 threads on cores 0,2,4,6,8,10.
* Both arms use the same batch settings, so the matrix code paths are the same; only page residency differs.
* A control run C (stock again, compared with the saved stock logits), added after the first results and before the final run: the base file stores log-probabilities as 16-bit values, so even stock against itself shows a small maximum KLD. L3 compares the lock with this control, because the stock base run prints perplexity with fewer digits.
* No sudo. A run counts only if llama.cpp printed `pin: locked` with at least 99% of the requested MiB.

Change before any result: the first attempt used context 512 and was killed by the TinyLlama cap (445 MiB) at load, because llama-perplexity keeps n_ctx x n_vocab logits in private memory (453 MB with the default batch). Context 128 keeps that at 16 MB (TinyLlama) and 78 MB (Qwen3-4B). The second attempt was killed the same way: the real cause was the missing `--no-repack`, which every official run uses (`runner/record_run.sh`); without it llama.cpp copies the weights into private memory. Added; context 128 kept. Predictions unchanged.

## Predictions

| | Prediction | Fail if |
|---|---|---|
| L1 | Mean KLD between stock and K is 0 on both models | mean KLD above 1e-6 on either model |
| L2 | Same top token 100% on both models | below 100% on either model |
| L3 | Perplexity of K equals stock to all printed digits | any difference |

Reason: the lock only calls `mlock` on pages of the mapped file. The bytes the model computes with are the same file bytes in both arms.

## Results

Run 2026-12-16, kernel 7.0.0-48, full table in `results/lock_logits.md`, logs in `data/lock_logits/`.

| Model | Cap MiB | Locked MiB | PPL stock (control) | PPL lock | Mean KLD | Max KLD lock / control | Same top |
|---|---|---|---|---|---|---|---|
| TinyLlama | 445 | 333.2 | 51.818904 | 51.818904 | 0.000000 | 0.000060 / 0.000060 | 100% |
| Qwen3-4B | 1666 | 1252.4 | 47.607389 | 47.607389 | 0.000000 | 0.000061 / 0.000061 | 100% |

L1, L2 and L3 pass on both models. The lock run cannot be told apart from stock run against itself: every printed statistic is equal. The small maximum KLD is the 16-bit storage of the saved logits, present in the stock control too.

Verdict: the lock leaves the logits unchanged on both models.
