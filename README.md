# Tell the Kernel, Don't Bypass It

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25504174.svg)](https://doi.org/10.5281/zenodo.25504174)

Code and data for the paper *Tell the Kernel, Don't Bypass It: The Memory Cliff of Memory-Mapped LLM Inference* (Moayad K. Salloum, Yousef R. Younis, Abdel-Mehsen Ahmad; Lebanese International University; submitted to the Journal of Systems Architecture).

When a memory-mapped model is larger than the memory it may use, Linux evicts the page used longest ago. Decoding reads every weight in the same order for every token, so that is the page needed next, and speed falls off a cliff instead of a slope. This repository contains the measurements, the tools and the kernel module used to study the problem and to test fixes on real hardware.

*pinwheel* was the project's working name. The tools, scripts and run cards keep it.

## Results

| | |
|---|---|
| The cliff | Losing 6 to 9% of the memory a model needs removes 70 to 90% of decode speed, and losing 16 to 19% removes 94 to 95% (TinyLlama 61.4 to 2.90 tok/s, Qwen3-8B 8.42 to 0.51 tok/s). Linux reads 1.7 to 3.3 times more per token than is missing. |
| Why | Linux evicts in two groups because of the multi-generational LRU. Two fixed-size lists reproduce the measured reads within 0 to 10%. |
| A simple fix | Locking the tensors in the order one decode step uses them gives 1.6 to 1.9 times stock speed on six models (three families) at a 70% cap. A model whose working set already fits (Gemma-4-E4B) ties. |
| What did not help | A userspace drop-behind and fetch-ahead watcher; locking experts on a mixture-of-experts model; handing locks back through a kernel shrinker. |
| Security | A page-cache timing probe found no leak above chance at the main setting, and the kernel mechanism adds none. |
| Bypassing the kernel cache | Direct I/O is killed when memory is taken away mid-run and cannot share a model between processes. |
| Bypass speed in the page cache | A bounded-cache bypass with parallel direct I/O runs at 1.6 times the lock. Locking, then at each layer announcing the next layer and dropping the finished one, gives 1.47 to 1.73 times the lock and 2.7 to 3.1 times stock on six models, within 7% of the bypass, with the weights in the shared page cache and the output unchanged. Two copies of a model under one cap run 2.1 times faster than two bypass copies. |
| Large expert models | On Gemma-4-26B-A4B and Qwen3-30B-A3B in 6 GiB, locking the dense weights and hinting the router's picks to the kernel gives 1.23 to 1.65 times stock speed with unchanged output. A small router bonus toward cached experts gives 1.74 to 2.45 times, with accuracy tested on GSM8K and HumanEval. |
| Second platform | On a Raspberry Pi 4 with a USB flash drive, the lock gives 1.6 to 2.9 times stock speed. |

The full write-up is [docs/report.md](docs/report.md). An interactive explanation of the problem and the results is [docs/explainer.html](docs/explainer.html) (open it in a browser, no server needed).

## Repository layout

```
experiments/            one folder per experiment: data/ (raw run folders), results/ (tables, figures)
  pilot-cap-sweep/          TinyLlama under memory caps
  cliff-and-amplification/  Qwen3-8B cliff, read amplification, CPU priority
  page-traces/              page-level traces, expert routing, replay of access order
  simple-fixes/             MGLRU and zones, locking in order of use, expert predictors
  watcher-accounting/       drop-behind and fetch-ahead watcher
  hardware-evaluation/      OLMoE arms, seven models, lock size, security, neighbour
                            (plans/ holds the run plans written before the runs)
  bypass-comparison/        direct I/O against the kernel path
  bounded-cache/            bounded-cache bypass, read-ahead hints, next and done (KD), two copies on one file
  moe-streaming/            Gemma-4-26B-A4B and Qwen3-30B-A3B: lock, hint, router bonus, accuracy
  pi4-evaluation/           the lock result repeated on a Raspberry Pi 4
docs/
  report.md                 the project report
  research-log.md           dated record of decisions, corrections and retracted results
  reproducibility.md        machine, versions, hashes, one command per result
  setup.md                  build steps for the base environment
  data-format.md            columns of every trace and map file
  security-threat-model.md  findings on the kernel module
  literature.md             related work
  run-card.md               fields every run card records
  explainer.html            interactive explanation
recorder/               eBPF recorder (Rust, aya): per-token counters and page-level traces
controller/             llama.cpp patches, pin lists, watcher, kernel module (Rust), module tests
simulator/              replay of measured access orders through LRU, MGLRU and optimal policies
analysis/               parsers, tables, plots and the scripts that apply the decision rules
runner/                 run and sweep scripts (record_run.sh, sweep_*.sh) and VM rehearsals
shared/                 prompts and a template for local model paths
```

## Requirements

* Linux with cgroup v2, root for the recorder and cgroup setup. The kernel module needs a kernel built with Rust support (`docs/setup.md`, `controller/build_for_real_kernel.sh`).
* llama.cpp at the commit in `controller/llama-pinwheel.commit`, with `controller/llama-pinwheel.patch` applied (all the project's llama.cpp changes in one diff). The earlier experiments used `controller/pin-mlock.patch` and `controller/expert-log.patch`, whose code it contains (`docs/reproducibility.md`).
* Rust (recorder), a C compiler (watcher and tests), Python 3 (analysis; the scripts use the standard library, the notebooks need `analysis/requirements.txt`, and `olmoe_routing.py` needs `analysis/requirements-moe.txt` (PyTorch)).
* The GGUF models listed in `docs/reproducibility.md`. They are not in the repository.

## Quick start

```
cp shared/model_paths.example.env shared/model_paths.env    # set the paths for this machine

# one model under four caps (percent of the model size), 3 repetitions, 100 tokens
MODEL=tinyllama EXPERIMENT=pilot-cap-sweep N_TOKENS=100 AUTO_PEAK=1 ./runner/pilot_cap_sweep.sh file 3 100 80 60 40

# checks for the analysis scripts (each test file is a plain script)
for t in analysis/test_*.py; do python3 "$t"; done    # test_olmoe_routing.py needs requirements-moe.txt
```

Every official run is one call of `runner/record_run.sh`, which drops the page cache, starts the model in a cgroup with the cap, records, and writes a run card. The sweep scripts in `runner/` repeat a whole experiment and stop at the first failed run. `docs/reproducibility.md` lists the command, the plan and the analysis script for each result.

```
python3 analysis/analyze_models.py            # seven-model study
python3 analysis/analyze_olmoe_arms.py        # OLMoE arms
python3 analysis/analyze_lock_fraction.py     # lock size and other prompts
python3 analysis/analyze_security.py          # timing probe
python3 analysis/analyze_neighbour.py         # noisy neighbour
```

## How results are produced

* Official numbers come from one reference laptop and need a cold model file (at most 64 MiB cached at the start), exit code 0 and a clean kernel log.
* Repetitions are the outer loop. A difference counts only if it is larger than the spread of the repetitions compared. Only ratios inside one session are compared.
* Expected outcomes are written in a plan before the hardware runs, and the analysis scripts apply them as written. Misses are reported (`docs/report.md`, section 10).
* Every cap is reported in MiB as well as percent.
* Raw run folders are never edited.

## Notes

* Model files and large traces are not committed.
* Source papers are cited in `docs/literature.md`.

## License

Code is under the MIT License (`LICENSE`), except the Linux kernel module `controller/rust_pinwheel_pin.rs`, which is GPL-2.0 as the kernel requires, and the eBPF program in `recorder/recorder-ebpf`, which is dual MIT/GPL. The llama.cpp patches apply to llama.cpp, which is MIT. Run data, figures and documents are under CC BY 4.0.

## Citation

If you use this code or data, please cite the paper. `CITATION.cff` has the details. The code and run data are archived on Zenodo: https://doi.org/10.5281/zenodo.25504174 (all versions; version 1.1, used by the paper: https://doi.org/10.5281/zenodo.25522278). The raw page traces (7 GiB, 12 runs) are a separate dataset: https://doi.org/10.5281/zenodo.25505330
