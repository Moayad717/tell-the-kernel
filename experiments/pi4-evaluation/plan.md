# Raspberry Pi 4 evaluation: plan

Written before any Pi run. Predictions are committed first, then the runs are made.
Goal: check whether the cliff and the lock fix appear on a second, much smaller platform.

## Setup (record all of it in the run cards)
- Pi 4 model and RAM size, OS image, kernel version, storage type (SD card, USB SSD or NVMe) and swap state (off).
- Memory cgroup v2 enabled (`cgroup_enable=memory cgroup_memory=1` in `cmdline.txt`).
- aarch64 llama.cpp at the laptop's commit (`controller/llama-pinwheel.commit`) with the same patch (`controller/llama-pinwheel.patch`), built on the Pi by `setup_pi.sh`. Memlock limit raised for the run user.
- Stock kernel only. Arms: S (stock mmap) and K (lock in order of use).
- Cold start before each run: the model file's cached pages are dropped (`posix_fadvise` DONTNEED, checked with `fincore`). A run counts only if at most 64 MiB of the model was cached at the start.
- Procedure and scripts: `README.md`, `setup_pi.sh`, `run_pi.sh`, `predict_pi.py`.

## Steps
1. Measure drive read speed (MiB/s, 1 and 4 threads, cold model file) and each model's uncapped speed before anything else.
2. Models: TinyLlama, Qwen3-1.7B, and a 4B model if it fits the Pi's RAM.
3. Cap = 70% of the model file. Lock = 75% of the cap. 3 repetitions per arm. Tokens per run: enough for about 10 minutes of stock decoding at the predicted speed, between 20 and 100 (an SD card is slow).
4. Fill the predictions table below and commit it.
5. Run S and K. Fill the results table. Flip `\pitrue` in the paper.

## Prediction rule (same as the laptop)
- Reads per token are set by the model's access order and the page cache, not by the machine, so they are taken from the laptop's measured reads in the same setting (cap 70%, lock 75% of the cap, 5 runs each, `experiments/hardware-evaluation`): TinyLlama 467 (S) and 279 (K) MiB, Qwen3-1.7B 999 and 585, Qwen3-4B 2,116 and 1,205.
- Speed = 1 / (1/fast + reads / drive speed), where `fast` is the uncapped speed measured on the Pi and drive speed is the single-thread read speed on the cold model file.
- `./run_pi.sh predict` computes the table below.

## Predictions (fill before runs)
| Model | Drive MiB/s | Fast tok/s | Reads S | Reads K | S pred | K pred | Ratio pred | Tokens |
|---|---|---|---|---|---|---|---|---|
| TinyLlama | 77 | 5.78 | 466 | 279 | 0.161 | 0.265 | 1.64 | 97 |
| Qwen3-1.7B | 42 | 3.43 | 999 | 584 | 0.042 | 0.071 | 1.69 | 25 |
| Qwen3-4B | 77 | 1.52 | 2116 | 1205 | 0.036 | 0.061 | 1.73 | 21 |

Computed by `./run_pi.sh predict` on the Pi at 2026-12-15 14:02 (+02:00), before any S or K run. Copied to `results/predictions.csv` (SHA-256 493c9f52…f219954), with `results/setup.txt`, `drive.csv` and `fast.csv`. Not committed yet at run time (the user was away): the timestamp and hash above are the record. Reads columns are the laptop's means as rounded by the script (Qwen3-1.7B K 584, not 585).

Recorded setup: Raspberry Pi 4 Model B Rev 1.5, 8 GB (7,818 MiB), Debian 13 (trixie) Raspberry Pi OS Lite 64-bit 2026-12-11 written by Imager 2.0.12, kernel 6.18.65+rpt-rpi-v8, models on a Kingston DataTraveler Duo USB stick on a USB 3 port (5 Gb/s link), read_ahead_kb 512, MGLRU 0x0001. The OS enables a 2 GB zram swap; every run's scope has MemorySwapMax=0, so the runs do not swap. Drive speed is low for USB 3 (about 77 MiB/s; Qwen3-1.7B 42 MiB/s single-thread, 74 with 4 threads).

## Pass / fail
- Cliff reproduced: S loses more than 50% of uncapped speed at 70% cap.
- Lock helps: K / S ≥ 1.2 on at least two models, outside the spread of the repetitions.
- Prediction holds: measured speed within 25% of predicted for S and K.
- Anything else (lock hurts, no cliff because the drive is fast) is reported as measured.

## Results (fill after runs)
| Model | S tok/s | K tok/s | Ratio | S pred | K pred |
|---|---|---|---|---|---|
| TinyLlama | 0.096 ± 0.021 | 0.257 ± 0.001 | 2.68 | 0.161 | 0.265 |
| Qwen3-1.7B | 0.066 ± 0.002 | 0.105 ± 0.000 | 1.59 | 0.042 | 0.071 |
| Qwen3-4B | 0.022 ± 0.002 | 0.063 ± 0.000 | 2.91 | 0.036 | 0.061 |

Mean of 3 runs ± half the range. Runs 15 Dec 2026, 14:03–18:02 (+02:00). Exact tok/s is taken from llama.cpp's eval time line (`runs.csv` keeps its 2-decimal rounding). `./run_pi.sh summary` → `results/summary.md`. All 18 runs exited 0, started cold (0 MiB of the model cached), and K locked the planned amount (333, 559, 1,252 MiB). Every S and K run of a model printed the same text (`check_outputs.py`).

Per run (tok/s): TinyLlama S 0.111, 0.069, 0.108; K 0.258, 0.257, 0.257. Qwen3-1.7B S 0.068, 0.064, 0.067; K 0.105, 0.105, 0.105. Qwen3-4B S 0.022, 0.019, 0.023; K 0.063, 0.063, 0.063.

Disk reads per generated token (whole run, load and prompt included, so an upper bound) against the laptop's reads used in the prediction: TinyLlama S 577 (466), K 281 (279); Qwen3-1.7B S 1,118 (999), K 733 (584); Qwen3-4B S 2,395 (2,116), K 1,337 (1,205).

### Verdict
- Cliff reproduced: **pass** on all three. S runs at 1.4–1.9% of the uncapped speed (0.096 of 5.78, 0.066 of 3.43, 0.022 of 1.52).
- Lock helps: **pass** on all three. K / S is 2.68, 1.59 and 2.91, and on every model the slowest K run beats the fastest S run.
- Prediction within 25%: **K pass on two of three, S fail on three of three.**
  - K: TinyLlama −3%, Qwen3-4B +3%, Qwen3-1.7B +48%.
  - S: TinyLlama −40%, Qwen3-1.7B +58%, Qwen3-4B −40%.
  - The predicted ratio (1.6–1.7) was low for two models (measured 2.7 and 2.9).

### Why the misses (found after the runs, so not a rescue of the prediction)
- Qwen3-1.7B: both misses come from its single-thread drive figure, 42 MiB/s, while the other two files and its own 4-thread run gave 70–77. Its runs read at about 74–77 MiB/s (reads per token × tok/s). With 77 MiB/s the rule gives S 0.075 and K 0.127, which measured −12% and −17%. The 42 was a one-off reading of the drive, not the drive.
- S on TinyLlama and Qwen3-4B: stock mmap on the Pi reads 13–24% more per token than on the laptop (readahead is 512 KiB on the Pi, 128 KiB on the laptop). It also gets only about 52–55 MiB/s from the drive, against 72–84 for K, because its reads are many small faults. The rule takes both terms from elsewhere (laptop reads, sequential drive speed), so it overestimates stock speed on a slow, small-request drive, which makes the lock's gain larger than predicted.
- TinyLlama S rep 2 (0.069, against 0.108–0.111): it read less (49.7 against 59 GiB) but took 112k major faults against 48k. Readahead brought pages in smaller pieces, so the drive got 2.3× more requests. It is stock mmap's variance and stays in the data; K has none (±0.2%).
