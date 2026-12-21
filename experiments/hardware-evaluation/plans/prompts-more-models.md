# Run plan: other prompts on the other four models (part c)

Written 16 Dec 2026, before any run of it. Status: run 18 Dec 2026, 96 of 96 runs, every expectation held (research log, 2026-12-18). `./runner/sweep_lock_fraction.sh sweep c`, about 3 hours (96 runs). Then `python3 analysis/analyze_prompts.py --csv experiments/hardware-evaluation/results/prompts_more_models.csv`. Results go in `docs/research-log.md` and the results folder, not here.

## 1. Why
A journal reviewer will name this limit first: the lock result rests mostly on one prompt. The 7 Dec sweep (`lock-fraction-and-prompts.md`, part B) tested three more prompts on two models, TinyLlama and Qwen3-4B. K beat stock on all six pairs, at 1.73 to 1.89 times. This repeats that test on the other four models that show the cliff at a 70% cap: Qwen3-1.7B, Qwen3.5-4B, Qwen3-8B and Qwen3.5-9B. After it, all six models in the paper have four prompts each. Gemma-4-E4B is left out because it has no cliff at this cap (12.3 tok/s with and without the lock).

## 2. Design
The same as part B. Cap 70% of the file, K lock list at 75% of the cap, cold file before every run, 3 reps, reps outer loop, tag official, normal kernel, AC power. Tokens as in the model study: 120, 60, 40 and 40. Prompts p00 (rerun in this session, since only ratios inside one session are compared) and q1, q2, q3 from part B (hash table, French Revolution, lighthouse story). That is 4 models × 4 prompts × 2 arms × 3 reps = 96 runs. `record_run.sh` uses sudo to drop the page cache and start the recorder, so the sweep starts in a terminal and asks for the password once. Every run is shorter than sudo's 15-minute timeout, which keeps the password valid.

## 3. Expected outcomes, written before the runs
- C1. K is faster than stock for every model and prompt (16 of 16 pairs), by the spread rule. Dense models read every weight every token, whatever the prompt.
- C2. For at least 10 of the 12 non-p00 pairs, the K speedup is within 0.2 of the same model's p00 speedup in this session. Part B met this for 5 of 6.
- C3. The p00 speedup is within 0.2 of the model study (Qwen3-1.7B 1.61, Qwen3.5-4B 1.88, Qwen3-8B 1.84, Qwen3.5-9B 1.67).

## 4. Decision rules
A run counts only if the exit code is 0, the model file was cold (at most 64 MiB cached), the machine was on AC power, and for K, at least 90% of the lock budget was locked. Any failed run stops the sweep. It is safe to start again, because finished runs are skipped. A difference counts only if the gap between two means is larger than the larger of the two spreads. `analysis/analyze_prompts.py` applies the rules.

## 5. What this cannot show
Four prompts, one cap (70%), one lock share (75%), one machine. Prompt length is similar across the four prompts; long contexts are not tested.
