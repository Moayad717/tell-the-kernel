# phase-0/data

One folder per run.

## Folder name

```
<date>_<time>_<model file>_cap<cap>_<mode>_r<rep>
```
Example: `20261010_032423_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap100_file_r1`
= Oct 10, 03:24:23, TinyLlama, 100% cap, file mode, repetition 1.

`mem_breakdown_file/` and `mem_breakdown_default/` are a different kind of
run (from `mem_breakdown.sh`, not the cap sweep) - just one folder per mode.

## Files inside a run folder

- `run_card.txt` - what this run was: machine, kernel, llama.cpp version,
  model, mode, cap, cap in MiB, the exact flags, exit code, read_mib.
- `output.txt` - everything the model printed (the actual generated text
  plus its own timing stats at the end).
- `time.txt` - output of `/usr/bin/time -v`: memory and page fault stats.

`mem_breakdown_<mode>/memory.txt` is simpler: just mode, pid, Rss,
Anonymous, and file-backed (Rss - Anonymous), all in MiB.

## `runs.csv` columns

| Column | Meaning |
|---|---|
| run_id | matches the run's folder name |
| tag | `official` = real result, `dev` = setup/test run |
| mode | `file` (--no-repack, swap off) or `default` (repack on, swap on) |
| cap | `none`, or the percent of the model file size used as the cap |
| cap_mib | the actual cap in MiB (percent * model size / 100 + 68) |
| tok_per_s | tokens per second, from the "eval time" line |
| major_faults | how many times the run had to fetch data from disk |
| exit_code | 0 = finished fine, 137 = killed for using too much memory |
| read_mib | bytes read from disk during the run, in MiB (from `/proc/pid/io`) |

Rows from before `read_mib` existed just have that field empty.
