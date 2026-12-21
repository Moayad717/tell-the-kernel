# Run card template

One run card per run, saved as `run_card.txt` inside the run folder. `runner/pilot_cap_sweep.sh` writes most fields automatically. Fill the rest by hand or add them to the runner.

Run folder name: `<date>_<time>_<model file>_cap<cap>_<mode>_r<rep>`

```
run_id:            <same as the run folder name>
tag:               official | dev
machine:           <hostname>
kernel:            <uname -r>
os:                Ubuntu <version>
llama.cpp version: <llama-completion --version, includes the commit>
model:             <path to the .gguf file>
mode:              file | default
cap:               none | <percent of model file size>
cap_mib:           none | <percent * model size / 100 + 68>
policy:            none | pin-K=<MiB> | predictor=<name>
neighbour:         none | stress-ng --cpu 16 | <other>
flags:             <full command line used>
exit_code:         0 | 137 (killed for memory) | <other>
read_mib:          <MiB read from disk during the run, from /proc/pid/io>
notes:             <anything unusual: caches not dropped, other load, retries>
```

Rules:
- Only runs tagged `official` go into results tables.
- Every number in a report must point to at least one run card.
- Do not edit a run card after the run. If something was wrong, write it in `notes` of a new run.
