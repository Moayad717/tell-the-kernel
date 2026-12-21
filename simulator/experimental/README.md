# Experimental kernel models

Status: do not match the real runs yet. Kept for the trace study trace replay.

| File | What it models |
|------|----------------|
| `sim_linux.py` | Classic Linux two list LRU (active and inactive lists, refault activation) |
| `sim_mglru.py` | Simplified MGLRU (generations, aging through page tables, look around) |

Rules were taken from `mm/workingset.c`, `mm/vmscan.c` and `include/linux/mm_inline.h` (Linux master, Oct 2026).

## Result so far

On a strict loop (every page read once per token, same order) both models protect nothing and read the whole model every token, at every cap. Real file mode runs protect about half of the cache at 80% and 60% and almost nothing at 40%.

Both kernel rules only protect a page that is seen in use twice while it is still in memory. A strict loop never gives that, so the real llama.cpp access pattern must differ from a strict loop (threads, embedding lookups, readahead, large folios).

Ubuntu enables MGLRU by default since 23.10, so `sim_mglru.py` is the one that matters for the test machine, once `/sys/kernel/mm/lru_gen/enabled` confirms it.

## Next

Done in the trace study: `simulator/replay.py` replays the real order of use (from the tensor map and the page traces) with corrected MGLRU rules. On the real order these rules still protect nothing. Results in `docs/report.md`, section 5.

## Run

```
python simulator/experimental/sim_linux.py --caps 80 60 40
python simulator/experimental/sim_mglru.py --caps 80 60 40
```
