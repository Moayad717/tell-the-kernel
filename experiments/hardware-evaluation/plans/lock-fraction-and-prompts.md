# Run plan: how much to lock, and other prompts (robustness of the lock rule)

Written 2026-12-07, before any run of it. Status: nothing in it has been run yet. Results go in `experiments/hardware-evaluation/data/`, `experiments/hardware-evaluation/results/` and `docs/research-log.md`, not here. Normal kernel, no module. `./runner/sweep_lock_fraction.sh sweep`, about 70 minutes.

## 1. Why

Two limits of the model study (model-study.md, section 5) are the ones a reviewer will name first: every model was run with one prompt, and the lock was always 75% of the cap, so the study does not say whether 75% is a good choice. This tests both on the two models that run fastest.

## 2. Design

TinyLlama (cap 446 MiB, 120 tokens) and Qwen3-4B (cap 1,666 MiB, 60 tokens), cap 70% of the file as before, the K lock list (the tensors every token reads, in order of use), cold file before every run, 3 reps, reps outer loop, tag official.

**A, lock fraction.** Stock, and K with the lock at 25%, 50%, 75% and 85% of the cap. Prompt p00. The 75% arm is rerun in this session because only comparisons inside one session carry over. 30 runs.

**B, other prompts.** Stock and K at 75%, with three prompts that are not p00:
- q1: "Explain how a hash table works and give a small example in Python."
- q2: "What were the main causes of the French Revolution? Answer in a few paragraphs."
- q3: "Write a short story about a lighthouse keeper who finds a message in a bottle."
36 runs.

## 3. Expected outcomes, written before the runs

The model's own memory (KV cache, compute buffers) is charged to the same cap as the lock, so the lock cannot take all of it. From the 75% shape of the simple-fixes study: the room left for the model's own memory is about 110 MiB for TinyLlama and 350 MiB for Qwen3-4B (rough estimates from the cache sizes, not measured), so 85% is close to or past what fits.
- A1. For both models, 50% is faster than 25% and 75% is faster than 50%, each by the spread rule. (Every token reads all dense weights, so each locked byte saves one read per token.)
- A2. 85% is not faster than 75% by the spread rule, or it fails (the model is killed or the lock is short of its budget). Either outcome means 75% is at or near the best choice and the limit is the room the model needs for its own memory.
- A3. In this session K at 75% against stock is within 0.15 of the model study (TinyLlama 1.82, Qwen3-4B 1.92).
- B1. K is faster than stock for every model and prompt, by the spread rule.
- B2. The K speedup for each prompt is within 0.2 of the p00 speedup of the same session, because dense models read every weight on every token whatever the prompt.

## 4. Decision rules

As in the model study: a difference counts only if the gap between two means is larger than the larger of the two spreads. A run counts only if the exit code is 0, the model file was cold at the start, the lock reached 90% of its budget, and the machine was on AC. At 85% a failed run is recorded and the sweep goes on, because a failure there is an expected outcome (A2). Anywhere else a failed run stops the sweep. `analysis/analyze_lock_fraction.py` applies the rules and prints the verdicts.

## 5. What this cannot show

Two models and three prompts. Dense models only, so nothing about experts (for MoE models the prompt decides the routing, and that is a different question). One cap fraction (70%). Whether the best lock fraction depends on the model's context size (the room for its own memory grows with it) is not tested.
