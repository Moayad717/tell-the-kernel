# Run plan: where the cliff starts (caps between 100% and 80%)

Written 19 Dec 2026, before any run of it. Status: run 19 Dec 2026, 42 of 42 runs counted. E2 held on both models, E5 held at 90 and 85% and missed at 95%, E1 and E3 missed (the cliff starts between 95 and 90%, later than expected). `./runner/sweep_cliff_edge.sh sweep`, then `python3 analysis/analyze_cliff_edge.py`. Results go in `docs/research-log.md` and `results/cliff_edge.md`, not here.

## 1. Why
The cliff figure (report section 2, paper Figure 1) has no point between a 100% cap and an 80% cap. TinyLlama goes from 60.3 tok/s to 2.90, Qwen3-8B from 8.42 to 0.51, and nothing in between was measured. So we can say that 20% short is a cliff, but not where it starts. A reviewer can fairly ask whether 5 or 10% short already costs most of the speed. Scope decided before any run (19 Dec): only the new caps. The old 80, 60 and 40% points are not rerun.

## 2. Design
- Models and caps as in the original cliff runs. The cap is a percentage of the model's measured peak memory plus 68 MiB (`runner/pilot_cap_sweep.sh`): TinyLlama base 637 MiB, Qwen3-8B base 5,004 MiB.

| Cap | 100 | 95 | 90 | 85 |
|---|---|---|---|---|
| TinyLlama (MiB) | 705 | 673 | 641 | 609 |
| Qwen3-8B (MiB) | 5,072 | 4,821 | 4,571 | 4,321 |

- Arms: stock (S) at every cap; the 100% runs are only the same-session reference for the speed share. Lock K at 95, 90 and 85, with 75% of the cap locked from `controller/pin_list_<model>_K.csv`, as in the model study.
- The prompt, tokens and flags of the original runs: the printing-press prompt (p00), TinyLlama 200 tokens, Qwen3-8B 100 tokens, `--no-repack`, `-c 1024`, 6 threads on cores 0, 2, 4, 6, 8 and 10, greedy, seed 1. The runs go through `runner/record_run.sh`, which uses the same command as `pilot_cap_sweep.sh` and adds the recorder (no effect on speed, research log 2026-10-23).
- 3 reps, reps the outer loop, normal kernel, AC power, page cache dropped before every run. 7 settings per model (4 S, 3 K), so 14 settings × 3 reps = 42 runs.
- Same-session normalisation: speed at each cap is divided by the same session's speed at 100%.

## 3. Expected outcomes, written before the runs
- E1. The cliff starts early. At 95%, both models keep less than half of their 100% speed. Reason: a repeated scan larger than the cache is the worst case for LRU, and the 80% runs already showed Linux rereading a third of the model beyond what is missing.
- E2. Speed falls with the cap: 95 > 90 > 85 for stock on both models, each step larger than the spreads (spread rule below).
- E3. Amplification (read per token divided by missing MiB, missing = peak − cap with the peaks of Table 1 and `cliff-and-amplification/results/amplification.csv`: TinyLlama 685 MiB, Qwen3-8B 5,004 MiB) is above 3 at 90% on both models (at 95% TinyLlama misses only 12 MiB, so its ratio is not predicted), higher than at 80% (2.7 to 3.3).
- E4. Dropped before any run with the old points (see section 1). In the figure the new points sit with the October points, each normalised to its own session's 100% speed.
- E5. The lock helps near the edge too: K faster than stock at 95, 90 and 85% on both models, by the spread rule.

## 4. Decision rules
A run counts only if the exit code is 0, the model file was cold (at most 64 MiB cached), the machine was on AC power, and for K at least 90% of the lock budget was locked. A failed run stops the sweep. It is safe to start again: finished runs are skipped. A difference counts only if the gap between two means is larger than the larger of the two spreads (max − min). `analysis/analyze_cliff_edge.py` applies the rules.

## 5. What this cannot show
One prompt, two models, one machine. The new points and the old 80 to 40% points come from different sessions and kernels, joined only through each session's own 100% speed. The cap is set from peak memory measured in October; the page cache share of the cap is not measured per run. Steps of 5 points: the cliff could start between 100 and 95%.
