# Controller

Pinning, back-off and scheduler layer.

| File | What it does |
|---|---|
| `make_pin_list.py` | Turns `tensor_map_<model>.csv` into an ordered list of byte ranges to pin, sorted by the order one decode step actually uses them, not by file position. Dependency-free, run on the Linux reference laptop. |
| `pin_list_tinyllama.csv` | The real ordered pin list for TinyLlama, already generated. |
| `pin-mlock.patch` | Patch for the pinned llama.cpp commit (`docs/setup.md`): adds `--pin-list FNAME --pin-mib N`, which locks byte ranges from the pin list in memory with `mlock`, from the top of the list until `N` MiB is reached. Also adds `--pin-ahead-mib N`: beyond that fixed set, keeps a sliding window of the next `N` MiB really `mlock()`ed too, tracked via a `ggml_backend_sched` eval callback as the model actually computes, moving and unlocking what falls behind. Replaces `controller/dropbehind_watcher.c`, an external process that could only ever hint eviction/prefetch, never guarantee it. |

## Why a separate list file instead of ranking inside the pinning code itself

The ranking logic (`use_rank`, `LAYER_ORDER`) already exists and is trusted in `analysis/pagetrace.py`. Rather than reimplementing it a second time inside the eventual llama.cpp patch, `make_pin_list.py` does the ranking once in Python and writes a plain ordered list. The pinning code's job is then only mechanical: read the list, call `mlock` on byte ranges from the top until it reaches the requested `--pin-mib`, stop. All the "which order" logic stays in one place.

```
python3 controller/make_pin_list.py --tensor-map experiments/page-traces/results/maps/tensor_map_tinyllama.csv --out controller/pin_list_tinyllama.csv
```

## How the patch finds the right memory to lock

`llama.cpp` doesn't map the model file from byte 0: it maps from just after the GGUF header (confirmed by reading `/proc/<pid>/maps` directly, not assumed), while `tensor_map`'s `file_offset` values are absolute from byte 0. The patch reads its own `/proc/self/maps` once to find where the model file is actually mapped, shifts that back by the mapping's own file offset to get the equivalent "as if byte 0 were mapped" base address, then computes each tensor's real virtual address from that. `mlock` needs page-aligned ranges, so each one is rounded to the page size before locking.

## Status

- `make_pin_list.py`: done, verified against the real TinyLlama tensor map (201 tensors, 636.2 MiB, `token_embd.weight` ranked first, `output.weight` last).
- `pin-mlock.patch`: done, built and tested for real. Asked for 200 MiB, locked 203.3 MiB (whole tensors, not split mid-tensor), confirmed independently via `/proc/<pid>/status`'s own `VmLck` counter (208,244 kB), not just a successful return code.
- `runner/pilot_cap_sweep.sh`: takes `PIN_LIST`/`PIN_MIB` (see its own header comment). Needs the memlock limit raised once (`/etc/security/limits.d`, a fresh login session to take effect), not `setcap` on the binary, see `docs/research-log.md` (2026-10-27) for why.
- pilot, TinyLlama at 322 MiB, one run per pin size: 1.51 to 2.29 tok/s, 531,702 to 361,477 faults, 73,427 to 48,693 MiB read, from 0 to 75% of the cap pinned. Monotonic on all three. Real, not simulated.
- Not yet done: (sweep pin size K across caps, 3 runs each, tagged official) and (compare against baseline and the optimal-policy ceiling).
