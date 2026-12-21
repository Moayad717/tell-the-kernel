# Setup

Environment and tool versions this project is pinned against, last verified 2026-10-10.

## System

| Item | Value |
|---|---|
| OS | Ubuntu 24.04.5 LTS |
| Kernel | 7.0.0-38-generic |
| CPU cores | 16 |
| RAM | 15329 MB total |
| Swap | 15624 MB total |
| MGLRU (`/sys/kernel/mm/lru_gen/enabled`) | 0x0007 |

## Memory zones (`cat /proc/zoneinfo`, 2026-10-25)

For which zone a page's `pfn` (`page_reads.csv.gz`) falls into, range is `[start_pfn, start_pfn + spanned)`.

| Zone | start_pfn | spanned | pfn range |
|---|---|---|---|
| DMA | 1 | 4,095 | [1, 4,096) |
| DMA32 | 4,096 | 1,044,480 | [4,096, 1,048,576) |
| Normal | 1,048,576 | 3,203,840 | [1,048,576, 4,252,416) |

DMA is legacy (managed 3,840 pages, 15 MiB) and essentially never holds page cache. In practice almost every page lands in DMA32 or Normal.

## Toolchain

| Item | Version |
|---|---|
| rustc | 1.99.0 (b940084d7, 2026-09-28) |
| cargo | 1.99.0 (5f94df478, 2026-08-27) |
| rustup | 1.29.1 (d95a37b6a, 2026-08-13) |
| systemd | 255 (255.4-1ubuntu8.17) |

## Pinned dependencies

| Item | Commit / Version |
|---|---|
| llama.cpp | `6184e92c57dcd34de8a3e381d7641a5e75250d5f`, plus `controller/pin-mlock.patch` |

`pin-mlock.patch` adds `--pin-list`/`--pin-mib` for (lock a fixed set of weight byte ranges, in use order, in memory), and `--pin-ahead-mib` for (beyond that fixed set, keep a sliding window really mlock()ed too, moving with real compute progress inside the model itself). Apply it after checking out the pinned commit, before building:

```
cd llama.cpp && git apply /path/to/pinwheel-llm/controller/pin-mlock.patch
```

`expert-log.patch` stacks on top of it (apply it second) and adds `--log-experts <file>`, which writes the expert ids the router picks for every token and layer of a MoE model, read-only (format in `docs/data-format.md` section 3.3). Rebuild `llama-completion` after applying it:

```
cd llama.cpp && git apply /path/to/pinwheel-llm/controller/expert-log.patch && cmake --build build --target llama-completion
```

The patch changed on 2026-12-05: it now flushes the log after every callback. A build from an older copy of the patch writes the log only when the process exits, which is fine for routing captures read afterwards and useless for `controller/pinwheel_ctl.c`, which follows the file live. Rebuild before any run of a controller arm.

Verified real: 203.3 MiB requested as 200, `/proc/<pid>/status`'s own `VmLck` showed 208,244 kB (≈ 203.4 MiB) for the same run, not just a successful return code.
