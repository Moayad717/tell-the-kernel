# phases/phase-5/data

`20261130_security-probe_olmoe_*`: the three memory-pressure comparison runs
behind the 2026-11-30 DECISIONS.md entry on the timing leak. Each folder has
`experts.csv` (ground truth routing, `--log-experts`), `timing.csv`
(`controller/expert_timing_probe.c`'s timed reads) and `model_stderr.txt` (the
model's own tok/s for that run). Score with `controller/score_timing_probe.py`
and `controller/score_timing_probe_topk.py`.

`20261130_012329_*`: an early dev-tagged test of `--log-experts` through
`runner/record_run.sh`, kept for the record, not part of the comparison above.
