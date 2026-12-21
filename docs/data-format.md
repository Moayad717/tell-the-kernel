# Data format

Format version: 1. Last revised 2026-10-21, see the change log.

This file defines every data file from the trace study on. The recorder writes `per_token.csv` and `page_reads.csv`. The analysis scripts write `routing.csv`, `expert_map.csv` and `tensor_map.csv`. The parser and the simulator replay read them.

**Rule: add columns or files, never rename or delete one.** A new column goes at the end. A column that a recorder version cannot fill yet is left empty, not removed. Any change is written in the change log at the bottom with its date.

## 1. Rules for every file

- CSV, comma separated, one header row, UTF-8, Unix line ends.
- Integers are plain numbers, no thousands separators, no units in the cell. Units are in the column name (`_ns`, `_mib`) or below.
- An empty cell means "not measured". A zero means "measured, and it was zero".
- Offsets and lengths are in **bytes**, not pages, so large folios and different page sizes need no conversion.
- Times are in **nanoseconds** from the kernel monotonic clock (`bpf_ktime_get_ns`, the same clock as `CLOCK_MONOTONIC`). Values are raw, not shifted to zero. The run card holds `t0_ns`, and the parser subtracts it.
- Rows are sorted by `timestamp_ns`.
- Every recorder file carries `run_id` in each row, so files from several runs can be joined without losing track. It costs nothing once the file is compressed.
- Lists inside one cell are separated by a single space, for example `3 17 42`.

## 2. Where the files go

```
experiments/<experiment>/data/<run_id>/
  run_card.txt        as before, plus the recorder fields in section 5
  output.txt          as before
  time.txt            as before
  per_token.csv       small, always in the repo
  page_reads.csv.gz   in the repo if under 50 MB, otherwise kept outside the repo at the same relative path
```

`<run_id>` keeps the pilot sweep and the cliff study naming: `<date>_<time>_<model file>_cap<cap>_<mode>_r<rep>`.

A page level trace of Qwen3-8B at an 80 percent cap is about 2 million rows per 100 tokens (from the cliff study fault counts), around 200 MB as plain CSV. So `page_reads.csv` is always written compressed (`.csv.gz`). pandas reads it directly with `pd.read_csv(path)`. When a file goes to Drive, the run card says so in `notes`.

## 3. Recorder files

### 3.1 `per_token.csv`

One row per `llama_decode` call. In decode one call is one token. `llama-completion` first runs one warm-up call that is not part of the prompt (unless started with `--no-warmup`), marked `warmup`. The prompt is the next call (or several if it is longer than the batch size), marked `prefill`.

| Column | Type | Meaning |
|---|---|---|
| run_id | text | Same as the run folder name |
| token_index | int | Call number, from 0. The warm-up call comes first, then the prefill calls, then one per generated token |
| timestamp_ns | int | Start of the call. Recorder builds up to commit 9531cbe write the end of the call instead, see the change log of 2026-10-23 |
| latency_ns | int | Length of the call. The call ends at `timestamp_ns + latency_ns` |
| major_faults | int | Major faults of all threads of the process during the call |
| bytes_read | int | Bytes added to the page cache from the model file during the call. Equal to the sum of `length` over the `add` rows of `page_reads.csv` with the same `token_index` |
| phase | text | `warmup`, `prefill` or `decode` |

Optional columns, filled when the recorder can measure them. They are listed now so the names are fixed early.

| Column | Type | Meaning |
|---|---|---|
| batch_tokens | int | Tokens in the call. Prompt length for prefill, 1 for decode |
| minor_faults | int | Minor faults of all threads during the call |
| cpu_ns | int | Time on CPU, summed over the model's threads |
| sched_wait_ns | int | Time runnable but waiting for a CPU, summed over the model's threads |
| fault_wait_ns | int | Time blocked in page faults, summed over the model's threads |

The last three are the latency breakdown from the proposal (section 5.1) and answer the main thread against all threads renice question deferred in research-log.md.

### 3.2 `page_reads.csv.gz`

One row per page cache event on the **model file only**. The recorder filters by the model file's inode and device, so library pages and other files are left out. Inode numbers repeat across filesystems, so the inode alone cannot tell the model file apart from an unrelated file on a different disk. Both are in the run card.

Only written when the recorder is run with `--trace-pages`. Writing one row per page add/evict/fault sits on the model's own hot path; measured at about 2.25x slower decoding on TinyLlama at a 60% cap. `per_token.csv`'s `bytes_read` and `major_faults` come from separate, cheap, always-on counters, so they are correct with or without `--trace-pages`. Without it, this file is never created.

| Column | Type | Meaning |
|---|---|---|
| run_id | text | Same as the run folder name |
| timestamp_ns | int | When the event happened |
| token_index | int | The `llama_decode` call in progress at that time. `-1` during the model load, before the first call |
| file_offset | int | Start of the range in the model file, in bytes |
| length | int | Size of the range in bytes. One folio per row, so a large folio is one row with a larger length |
| tid | int | Thread that caused the event. For `evict` rows it is the thread doing the reclaim, which can be a kernel thread such as `kswapd` |
| kind | text | `add`, `mmap_fault` or `evict`, see below |
| phase | text | `load`, `warmup`, `prefill` or `decode` |
| pfn | int | Physical page frame number. `add` and `evict` rows only, `0` on `mmap_fault` (its tracepoint does not carry one). Added for to place a page in a memory zone (`docs/setup.md`) without guessing from `file_offset` |

Values of `kind`:

| kind | Meaning | Needed |
|---|---|---|
| `add` | A range was read from disk into the page cache. This is the disk read, demand or readahead | Yes, from the first version |
| `mmap_fault` | A fault on the model mapping, minor or major. Not the same as a major fault; see below | When confirms a usable probe |
| `evict` | A range was removed from the page cache | When confirms a usable probe |

A true major fault (the page was missing and the thread blocked for a disk read) does not get a row here, because the probe that catches it (a kprobe on `do_sync_mmap_readahead`) has no file offset to report. It is counted directly into `per_token.csv`'s `major_faults` instead. See `mmap_fault` versus `major_faults` below.

Why these kinds are in one file. The parser needs them on one timeline. `add` rows that no fault asked for are readahead. `evict` rows show which part of the model Linux throws out, which is the open question from the cliff study: why Linux keeps about half the cache near 80 and 60 percent and almost nothing at 47 percent. The plan only asked for reads, so only `add` is required, and the other two are added when the probes work.

`mmap_fault` versus `major_faults`. The obvious probe for a fault, the `mm_filemap_fault` tracepoint, fires on every fault through the generic file-mapping path, whether the page was already cached (fast, no disk read) or missing (slow, blocks for a disk read). It cannot tell the two apart. Checked against `/proc/<pid>/stat`'s own major fault counter on the same run: `mm_filemap_fault` alone counted about 3.5 times too high. `per_token.csv`'s `major_faults` instead comes from a kprobe on `do_sync_mmap_readahead`, which only runs on the slow, blocking path, and matched the real counter within 1%. `mmap_fault` rows here are kept anyway, as real, separate data (how often the mapping was touched at all, not just how often it had to wait), not as a stand-in for `major_faults`.

Note for the simulator. mmap hits make no event, so this file holds misses, not every access. The full access order is the order the model uses its tensors, which is not the order in the file (see `experiments/page-traces/results/maps/gguf_layout.md`). `tensor_map.csv` turns that order into file offsets, and the simulator is checked by comparing its miss stream with the `add` rows.

### 3.3 `experts.csv` (MoE models, `--log-experts`)

One row per token and layer, written by `llama-completion` itself when run with `--log-experts <file>` (`controller/expert-log.patch`, or `EXPERT_LOG=1` with `runner/record_run.sh`, which puts the file in the run folder). It records the experts the router picked in the same run as `per_token.csv` and `page_reads.csv.gz`, so routing and page traces share one run and one clock. It only reads the router's output, so it does not change what the model computes (token output checked byte for byte with the logger on and off).

| Column | Type | Meaning |
|---|---|---|
| timestamp_ns | int | `CLOCK_MONOTONIC` when the router result was ready for this layer, the same clock as the recorder's `timestamp_ns` |
| ubatch | int | Batch counter inside the process, 0 first. Warmup batches count too |
| token_index | int | Position of the token in the real sequence, 0 is the first prompt token. -1 on warmup rows |
| layer | int | Layer number, 0 first |
| expert_ids | text | The experts chosen for this token and layer, space separated, in the order the router's top-k returned them (believed highest router weight first, not yet checked) |
| phase | text | `warmup` (llama.cpp's fake 2-token run before the prompt), `prefill` (batch of more than one token), `decode` (one token) |

Two things to know when reading it. First, llama.cpp drops tokens that need no output before the last layer, so in the last layer a prefill batch has one row (its final token) and the rest of that batch is absent. Layers before it have every token. Second, a MoE layer that is not the first one can see fewer tokens than the batch only in that last-layer case, so token indices line up across layers by position in the batch, not by row count.

## 4. Model-derived files

These come from the model files and Python, not from a run, so they have no `run_id`.

### 4.1 `tensor_map.csv`

One row per tensor in a GGUF file, read from the header. Needed to label offsets with layers in the staircase plot and for replay. Saved in `experiments/page-traces/results/maps/tensor_map_<model>.csv`.

| Column | Type | Meaning |
|---|---|---|
| model | text | Model file name, for example `Qwen3-8B-Q4_K_M.gguf` |
| tensor | text | Tensor name from the header, for example `blk.12.ffn_down.weight` |
| layer | int | Layer number from the name, empty for tensors outside the blocks (embeddings, output) |
| file_offset | int | Absolute offset in the file, header and alignment included |
| length | int | Size in bytes |
| dtype | text | GGUF type, for example `Q4_K` |
| shape | text | Dimensions, space separated |

### 4.2 `routing.csv`

One row per token and MoE layer. Saved in `experiments/page-traces/results/maps/routing_<model>.csv`.

| Column | Type | Meaning |
|---|---|---|
| prompt_id | text | Name of the prompt, from the prompt list kept beside the file |
| token_index | int | Position in the sequence, from 0, prompt tokens included |
| layer | int | MoE layer |
| expert_ids | text | Chosen experts, space separated, highest router weight first |
| phase | text | `prefill` or `decode` |
| token_id | int | Token id from the tokenizer |
| expert_weights | text | Router weights of `expert_ids`, same order, space separated |

### 4.3 `expert_map.csv`

One row per layer, expert and tensor. Saved in `experiments/page-traces/results/maps/expert_map_<model>.csv`.

| Column | Type | Meaning |
|---|---|---|
| model | text | Model file name |
| layer | int | MoE layer |
| expert_id | int | Expert number, same numbering as `routing.csv` |
| file_offset | int | Absolute offset of this expert's slice in the file |
| length | int | Size of the slice in bytes |
| tensor | text | `gate`, `up` or `down` |

The plan had one row per layer and expert. The `tensor` column is added because llama.cpp stores all experts of a layer in three merged tensors (`ffn_gate_exps`, `ffn_up_exps`, `ffn_down_exps`). One expert is then three slices, one per tensor, not one slab. Whether each slice is contiguous is what checks.

## 5. Run card fields for traced runs

Added to `run_card.txt`, after the existing fields:

```
format_version:  1
recorder:        <recorder commit>
t0_ns:           <monotonic time when the process started>
model_inode:     <inode of the model file>
model_dev:       <device id of the model file, s_dev>
page_size:       <bytes, usually 4096>
trace_kinds:     none | add mmap_fault evict  (none unless --trace-pages is on; major faults are always counted into major_faults, never a page_reads kind)
warmup_calls:    <calls labelled warmup, 1 for llama-completion by default>
timestamp_ns:    start  (what timestamp_ns in per_token.csv means; absent in builds up to 9531cbe, which wrote the end)
dropped_events:  <events lost in the ring buffer, 0 expected>
```

A run with `dropped_events` above 0 is tagged `dev`, because its page trace has holes.

## 6. Checks the parser runs

The parser refuses a run that fails any of these and prints which one.

1. `timestamp_ns` never goes down in either file.
2. Every `token_index` in `page_reads` other than `-1` exists in `per_token`.
3. For each token, `bytes_read` equals the sum of `length` over its `add` rows.
4. Sum of `bytes_read` over decode tokens, divided by their count, is within 5 percent of the net read per token from `read_mib` (load taken out, as in research-log.md 2026-10-18).
5. `major_faults` has no row-count check against `page_reads`: it comes from a different probe (`do_sync_mmap_readahead`, see section 3.2) that carries no file offset, so it cannot appear there. `mmap_fault` rows exist independently and are not expected to match `major_faults`.
6. `dropped_events` is 0.

## 7. Sample

A few made up rows, to show the shape only.

`per_token.csv`
```
run_id,token_index,timestamp_ns,latency_ns,major_faults,bytes_read,phase
20261105_101500_Qwen3-8B-Q4_K_M.gguf_cap80_file_r1,0,509200000000,2600000000,98000,1580000000,warmup
20261105_101500_Qwen3-8B-Q4_K_M.gguf_cap80_file_r1,1,512000000000,1850000000,4120,410000000,prefill
20261105_101500_Qwen3-8B-Q4_K_M.gguf_cap80_file_r1,2,513850000000,1960000000,20510,2620000000,decode
```

`page_reads.csv.gz`
```
run_id,timestamp_ns,token_index,file_offset,length,tid,kind,phase,pfn
20261105_101500_Qwen3-8B-Q4_K_M.gguf_cap80_file_r1,513850120000,2,5672960,4096,48211,mmap_fault,decode,0
20261105_101500_Qwen3-8B-Q4_K_M.gguf_cap80_file_r1,513850125000,2,5672960,131072,48211,add,decode,1182340
20261105_101500_Qwen3-8B-Q4_K_M.gguf_cap80_file_r1,513850300000,2,880803840,65536,95,evict,decode
```

## 8. Resolved design questions

1. ~~Whether the token boundary uses a uprobe on `llama_decode`, or something else.~~ Answered: `llama_decode` is never called by `llama-completion`. The real per-call-boundary symbol, confirmed by attaching a uprobe to each candidate and watching which one fires during a real run, is `llama_context::decode(const llama_batch_ext&)`, mangled name `_ZN13llama_context6decodeERK15llama_batch_ext`, inside `libllama.so`.
2. ~~Which probes give `fault` and `evict` on kernel 7.0.~~ Answered: `mm_filemap_fault` and `mm_filemap_delete_from_page_cache` both exist, but `mm_filemap_fault` is not a major-fault probe (see section 3.2); the real `major_faults` source is a kprobe on `do_sync_mmap_readahead`.
3. ~~The 50 MB limit for keeping `page_reads.csv.gz` in the repo.~~ Answered: the limit is real, not a guess. A 228 MB `page_reads.csv.gz` (TinyLlama, 80% cap, 100 tokens) made `git push` over SSH stall at the same point on every retry; removing the file from the commit fixed it immediately. Over the limit, the file stays local only and `run_card.txt`'s notes should say where to find it until it has a Drive link.

## Change log

| Date | Change |
|---|---|
| 2026-10-20 | Version 1 drafted |
| 2026-10-21 | Added `model_dev` to the run card and noted that inode alone cannot identify the model file. Found while checking the real tracepoint fields for (section 8, open point 2): `mm_filemap_add_to_page_cache`, `mm_filemap_fault` and `mm_filemap_delete_from_page_cache` all exist on kernel 7.0 and give `i_ino` plus `s_dev`, not `i_ino` alone. |
| 2026-10-21 | Answered open point 1: the token boundary uprobe targets `llama_context::decode(const llama_batch_ext&)`, not `llama_decode`. `llama_decode` (the public C wrapper) is never called by `llama-completion`; confirmed empirically with bpftrace on a real run. |
| 2026-10-23 | Answered open point 2. Renamed the `fault` kind to `mmap_fault` (section 3.2): it counts minor and major faults together, not major faults alone, measured about 3.5x too high against `/proc/<pid>/stat`'s majflt. `per_token.csv`'s `major_faults` now comes from a separate kprobe on `do_sync_mmap_readahead`, matched within 1%. Removed the parser check that expected `fault` row counts to equal `major_faults` (section 6, check 5); they are unrelated probes now. See research-log.md 2026-10-23. |
| 2026-10-23 | Found while writing the parser: `per_token.csv` from recorder builds up to commit 9531cbe has the end of the call in `timestamp_ns`, not the start (`recorder/recorder/src/main.rs` writes the token end event time, while the start time is kept but not written). Read as start times, consecutive calls overlap by up to 1.4 s, read as end times they never overlap. The parser (`analysis/tracelib.py`) detects which meaning a file uses and converts. The fix in the recorder is to write the stored start time. No column is renamed. |
| 2026-10-23 | Answered open point 3: the 50 MB limit is real, confirmed by a 228 MB `page_reads.csv.gz` stalling `git push` on every retry. See research-log.md 2026-10-23. |
| 2026-10-23 | Added the `warmup` phase and the `warmup_calls` and `timestamp_ns` run card fields. Found while checking the first recorded runs: row 0, labelled `prefill` by builds up to 9531cbe, is `llama-completion`'s warm-up call. On the TinyLlama run it ends before llama.cpp prints `generate:`, row 1 lasts 448 ms against `prompt eval time = 450.70 ms / 2 tokens`, and every run has one row more than llama.cpp counts calls. The recorder now takes `--warmup-calls` (default 1) and writes the start time. The parser relabels older runs the same way. |
| 2026-11-30 | Added `experts.csv` (section 3.3), the router's expert choice per token and layer from `llama-completion --log-experts`. A new file, no existing file or column changed. |
