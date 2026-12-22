# Reproducibility notes

Everything that produced a number in the hardware results, pinned down. Written 2026-12-07. Build steps for the base setup are in `docs/setup.md`. This file records what was actually used.

## Machine

| | |
|---|---|
| Laptop | Dell G15 5515 |
| CPU | AMD Ryzen 7 5800H, 8 cores, 16 threads. Model on logical cores 0,2,4,6,8,10 (6 threads, one per physical core), recorder on 12, the other helpers (controller, probe, neighbour) on the remaining free cores, see `runner/record_run.sh` |
| RAM | 14.8 GB (14,816 MiB), swap not allowed for the run's cgroup (`memory.swap.max` 0) |
| Disk with the models | `/dev/nvme0n1` (WDC PC SN530 512 GB), ext4, read-ahead 128 KiB, not rotational |
| Power | AC for every official run (the scripts refuse otherwise) |
| Boot | Secure Boot disabled (the custom kernel is unsigned) |
| Other settings | `vm.swappiness=60`, multi-gen LRU enabled (`0x0007`) in all runs |

## Software

| | Version |
|---|---|
| Normal kernel | `7.0.0-44-generic` (the model study, and the stock-kernel runs of the earlier experiments at the time they were made, see each run card) |
| Custom kernel | `7.0.0-38-generic+pinwheel` (security redo). Image sha256 `4a6e4aa63db0e9a9...`, byte-identical to the one the VM rehearsals booted |
| Kernel tree | `Clones/linux-7.0.0-38-src`, Rust support on, built with `LLVM=1` |
| Rust for the module | `rustc 1.93.1` (`RUSTUP_TOOLCHAIN=1.93.1`, the version the kernel tree was configured with). The recorder uses the system `rustc 1.99.0` |
| Compilers | clang 21.1.8 (kernel and module), gcc 15.2.0 (tools and tests) |
| Python | 3.14.4, standard library only for the analysis scripts |
| llama.cpp | commit `6184e92c5` (2026-10-09) plus `controller/pin-mlock.patch` (sha256 `e69dfc67483711bd...`) and `controller/expert-log.patch` (sha256 `f77ac6067b478d7c...`). Applied to the working tree: 3 files, 680 lines. Rebuilt after the flush fix of 2026-12-05 |
| llama.cpp for the bounded-cache experiment | commit `6184e92c5` plus `controller/llama-pinwheel.patch` (sha256 `76f46d0d8de8b508...`, all the project's llama.cpp changes in one diff: lock, expert hint and bonus, and the `--bc-*`, `--hint-*` and `--kd*` arms). Apply with `git apply` on a clean checkout of the commit in `controller/llama-pinwheel.commit` |
| Recorder | `recorder/` (Rust, aya), commit `e85a7ba`. Tracepoints, a kprobe and a uprobe. Runs as root |
| Module as measured in and the model study | `rust_pinwheel_pin.ko`, sha256 prefix `0d146714fa4d0a07`, built from the module source at commit `aab5fef` |
| Module with access checks | built from the commit that adds `docs/security-threat-model.md`. Not used in any hardware measurement |

## Models

All Q4_K_M GGUF files in `~/models`, paths in `shared/model_paths.env` (not committed, it is machine specific). First 16 hex digits of sha256:

| Key | File | Bytes | sha256 prefix |
|---|---|---|---|
| olmoe | OLMoE-1B-7B-0125-Q4_K_M.gguf | 4,213,512,256 | 0d2041079673f86d |
| tinyllama | tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf | 668,788,096 | 9fecc3b3cd76bba8 |
| qwen3_1_7b | Qwen3-1.7B-Q4_K_M.gguf | 1,107,409,472 | b139949c5bd74937 |
| qwen3_4b | Qwen3-4B-Q4_K_M.gguf | 2,497,281,312 | f6f8517777098610 |
| qwen35_4b | Qwen3.5-4B-Q4_K_M.gguf | 2,740,937,888 | 00fe7986ff5f6b46 |
| qwen3 | Qwen3-8B-Q4_K_M.gguf | 5,027,783,488 | d98cdcbd03e17ce4 |
| qwen35_9b | Qwen3.5-9B-Q4_K_M.gguf | 5,680,522,464 | 03b74727a860a563 |
| gemma4_e4b | gemma-4-E4B-it-Q4_K_M.gguf | 4,977,171,584 | 85a896a047553e84 |

## How a run is made

Every run is one call of `runner/record_run.sh`. It drops the page cache, starts the model inside a cgroup with `memory.max` set to the cap and swap off, starts the recorder and (for controller arms) the controller in the same cgroup, writes a run card (`run_card.txt`) next to the raw output, and appends a row to `experiments/hardware-evaluation/results/runs.csv`. A run counts only if the model file was cold at the start (64 MiB or less cached), the exit code is 0, a speed line exists, and the kernel log shows no trouble. The sweep scripts check this and stop at the first failure. Prompt: the fixed prompt in `record_run.sh`, `--temp 0 --seed 1 --ignore-eos`, 6 threads, context 1024, `--no-repack`.

## Commands per result

Custom kernel (boot it once with `grub-reboot "Advanced options for Ubuntu>Ubuntu, with Linux 7.0.0-38-generic+pinwheel"`), AC power, nothing else open:

| Result | Command | Plan |
|---|---|---|
| OLMoE, 11 arms | `./runner/sweep_olmoe_arms.sh setup && ./runner/sweep_olmoe_arms.sh sweep` | `experiments/hardware-evaluation/plans/olmoe-arms.md` |
| Security redo, cold cache | `./runner/sweep_security_neighbour.sh sweep security` | `experiments/hardware-evaluation/plans/security-and-neighbour.md` |
| Neighbour workload | `./runner/sweep_security_neighbour.sh sweep neighbour` | `experiments/hardware-evaluation/plans/security-and-neighbour.md` |

Normal kernel:

| Result | Command | Plan |
|---|---|---|
| Lock fraction and other prompts | `./runner/sweep_lock_fraction.sh sweep`, then `python3 analysis/analyze_lock_fraction.py` | `experiments/hardware-evaluation/plans/lock-fraction-and-prompts.md` |
| Seven-model study at cap 70% | `./runner/sweep_models.sh sweep` | `experiments/hardware-evaluation/plans/model-study.md` |
| Gemma at 50% and 40% | `CAP_PCT=50 MODELS=gemma4_e4b ./runner/sweep_models.sh sweep` and the same with `CAP_PCT=40` | same, section 6 |
| Output identity | `experiments/hardware-evaluation/results/` identity check, entry 2026-12-07 in `docs/research-log.md` | |
| Bounded-cache bypass, hints, next and done, second prompt, two copies (kernel 7.0.0-48) | `experiments/bounded-cache/probe_runtime.sh` (resident sizes), then `./runner/sweep_bounded_cache.sh all`, then `python3 analysis/analyze_bounded_cache.py` | `experiments/bounded-cache/plan.md` |

More repetitions (the official matrix wants 5 or more per setting): run the same sweep command with `REPS=5`. The scripts skip what is already listed in their done file and run only the missing ones.

Analysis (reads the run folders, prints the tables and applies the pre-written decision rules):

```
python3 analysis/analyze_olmoe_arms.py
python3 analysis/analyze_models.py
python3 analysis/analyze_models.py --cap-pct 50
python3 analysis/analyze_security.py
python3 analysis/analyze_neighbour.py
python3 analysis/analyze_bounded_cache.py
```

VM rehearsals (no hardware, on the real kernel image): `runner/vm/rehearse.sh`, `runner/vm/rehearse_dense.sh`, `runner/vm/security_test.sh`. A rehearsal predicted the speed ratios of the hardware runs within 0.02 (OLMoE) and 0.08 (dense models). Only comparisons inside one session carry over, never absolute speeds.

## Rebuilding the module

```
controller/build_for_real_kernel.sh KERNEL_TREE OUT_DIR     # both absolute paths
```

It builds as an external module, checks that the vermagic equals the installed kernel, and refuses otherwise. Use a new `OUT_DIR` for a new variant, so a measured binary is never overwritten.

## Known limits of this record

* Absolute tok/s depend on the machine's state that day (temperature, background). Only ratios inside one sweep are comparable.
* The run folders in `experiments/hardware-evaluation/data/` are the raw evidence. The earlier 2026-11-30 security runs and the unofficial 63 MiB dense-only lead were on a warm cache and are not part of the official results.
* The ext4 partition, the model files and the `~/models` path are this machine's. The `sha256` prefixes above identify the model files.
