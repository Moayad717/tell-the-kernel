# Simulator v0. A small pure Python model of the page cache during decode.

Every token reads all weight pages in the same order. The script replays that loop against a cache that holds a fixed share of the model and counts the page faults per token.

## Policies

| Name | What it does |
|------|--------------|
| `lru` | Evicts the page used longest ago. Textbook LRU. |
| `pin` | Pins as many pages as fit, keeps one slot to stream the rest. |
| `opt` | Evicts the page used most recently. Best possible for a strict loop. |
| `partial` | Keeps a fixed share of the cache (`frac`), the rest is a window that never hits. Steady state of a two list (active and inactive) LRU. |

## Run

```
python simulator/sim_v0.py --model-mib 637 --caps 100 80 60 40 --out simulator/sim_v0_tinyllama.csv
python simulator/test_sim_v0.py
python simulator/check_cliff.py
```

Options for `sim_v0.py`: `--page-kib` (simulated page size, default 256), `--tokens` (default 100), `--policies`.

`check_cliff.py` reads `experiments/pilot-cap-sweep/results/runs.csv` and writes `sim_vs_real.csv` and `sim_vs_real.png` to `experiments/cliff-and-amplification/results/`.

## Output columns

`faults_per_token`, `read_mib_per_token`, `missing_mib` (model size minus cache) and `amplification` (read divided by missing). The first token is left out because it is the cold load.

## First result, TinyLlama 637 MiB

In `sim_v0.py` the cap is a percent of the model only. In `check_cliff.py` the cache is the real cap minus 48 MiB of non model memory (685 MiB uncapped peak minus 637 MiB model). Real reads come from `analysis/runlib.py`.

| Cap | Real read per token | LRU | Partial, 50% kept | Pin |
|-----|--------------------|-----|-------------------|-----|
| 80%, 577 MiB | 355 MiB | 637 MiB | 373 MiB | 108 MiB |
| 60%, 450 MiB | 448 MiB | 637 MiB | 436 MiB | 235 MiB |
| 40%, 322 MiB | 607 MiB | 637 MiB | 500 MiB | 363 MiB |

At 80% and 60% real Linux keeps about half of the cache and rereads the rest, close to `partial`. At 40% it falls back to almost pure LRU. Details in `docs/report.md`, section 4.

## Limits

No readahead, no model load phase, no other processes, one access order with no noise. `partial` uses a fixed share, it does not model how the kernel picks it.
