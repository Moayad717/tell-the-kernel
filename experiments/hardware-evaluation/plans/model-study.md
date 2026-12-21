# Run plan: does "lock what every token uses" hold on other models?

Written 2026-12-06, before any hardware run of this study. Status: nothing in it has been run on the real machine yet. Results go in `experiments/hardware-evaluation/data/` and `docs/research-log.md`, not here.

## 1. The question

The sweep on OLMoE (`docs/research-log.md` 2026-12-06) found that locking the 241 MiB of tensors every token reads is 10% faster than stock Linux, and that nothing cleverer on top of it helped. That is one model, one cap, one prompt. This study asks whether the rule holds on other architectures, and whether it matters to leave out the tables a token reads only a few rows of.

The rule, called K: lock the tensors in the order one decode step uses them, up to a budget, leaving out (a) `token_embd` when the model has a separate `output.weight`, because then a token reads one row of it, and (b) `per_layer_token_embd` (Gemma). When `token_embd` is tied to the output layer it is read whole every token and stays in.

The old list of the simple-fixes study, called L, was in use order with `token_embd` first. For models with a tied table, L and K are the same list. For the others they differ by that table. This means the dense results of the simple-fixes study and the watcher study on TinyLlama and Qwen3-8B locked a table they barely read, and this study measures what that cost.

## 2. The design

Seven models, all Q4_K_M, all in `~/models`, all checked to run on the pinned llama.cpp. Cap = 70% of the model file. Lock budget = 75% of the cap (the shape of the simple-fixes study). One prompt, p00. Three repetitions, reps as the outer loop, cold file before every run. Prompt, flags and recorder as in every earlier run.

| Model | File (MiB) | Cap | Lock | Tokens | Arms | What is different about it |
|---|---|---|---|---|---|---|
| TinyLlama 1.1B | 637 | 445 | 333 | 120 | S L K | separate output layer, 35 MiB embedding |
| Qwen3-1.7B | 1056 | 739 | 554 | 120 | S K | tied |
| Qwen3-4B | 2381 | 1666 | 1249 | 60 | S K | tied |
| Qwen3.5-4B | 2613 | 1829 | 1371 | 60 | S K | tied, hybrid: state-space layers beside attention |
| Qwen3-8B | 4794 | 3355 | 2516 | 40 | S L K | separate output layer, 334 MiB embedding |
| Qwen3.5-9B | 5417 | 3791 | 2843 | 40 | S L K | separate output layer, 546 MiB embedding, hybrid |
| Gemma-4-E4B | 4746 | 3322 | 2491 | 40 | S K | 1848 MiB (39% of the file) of per-layer embeddings read sparsely |

51 runs. Fewer tokens for the slow models so a run stays near two minutes. Needs no custom kernel and no module, only llama.cpp's own `--pin-list`. Run on the normal kernel, the one of the cliff study and the watcher study, so the old numbers are comparable. `runner/sweep_models.sh`.

## 3. Expected outcomes, written before the hardware runs

They come from a rehearsal in a VM on four of the models (`experiments/hardware-evaluation/results/vm-rehearsal/4-dense-*.log`, 60 tokens, 3 reps). In the first study the VM predicted the speed of every arm against stock to within 0.02, so it is a fair basis. Speed against stock in the VM: TinyLlama L 1.59, K 1.75. Qwen3-1.7B K 1.52. Qwen3-4B K 1.87. Qwen3.5-4B K 1.81.

- M1. K is faster than stock on all six models other than Gemma.
- M2. On the three models with a separate output layer, K is faster than L, by up to about 10% (the table is 5% of TinyLlama's file, 7% of Qwen3-8B's, 10% of Qwen3.5-9B's).
- M3. K's speedup over stock is between 1.4 and 2.0 times on those six models.
- M4. For the four models rehearsed, the hardware speedup is within 0.15 of the VM's.
- G1. Gemma, no prediction on size. Its working set (about 2.9 GB without the per-layer table) is smaller than its cap (3.3 GB), so stock Linux may already do well. The question is only whether K helps at all. Whatever happens is reported.

## 4. Decision rules

- A difference counts only if the gap between two means is larger than the larger of their two spreads (max minus min of the three runs).
- A run counts only if the exit code is 0, the model file was cold at the start (64 MiB or less cached), the lock reached at least 90% of its budget, and the machine was on AC power. `analysis/analyze_models.py` applies these and prints the verdicts.
- If an arm shows a defect (not a clean negative), fix it and rerun that arm in full, never cherry-pick runs.

## 5. What this study cannot show

One prompt per model. One cap fraction (70%) and one lock fraction (75%), so it does not say where the gain peaks. No MoE model but OLMoE, so nothing new on experts. Different quantisations may change which tensors dominate. The explanation (a table read in rows costs budget and gives nothing back) is a reading of the numbers, not a test, though for the tied models the result should not depend on it.

## 6. Amendment, 2026-12-07, written before the runs: Gemma at tighter caps

The first sweep found no gain on Gemma-4-E4B at a cap of 70% of the file (1.02 times, inside the spread). The tensors every token reads are 2,883 MiB, the cap was 3,322 MiB, so the working set fitted. That is a reading of the numbers and this tests it.

Two more caps for Gemma, both below the 2,883 MiB: 50% of the file (2,373 MiB, lock 1,779) and 40% (1,898 MiB, lock 1,423). Arms S and K, 40 tokens, 3 reps, cold file, the same rules as section 4. `CAP_PCT=50 MODELS=gemma4_e4b ./runner/sweep_models.sh sweep`, then the same with 40. 12 runs. In both, L and K lock the same tensors.

Expected, from the reading above:
- G2. K is faster than stock at both caps, by the spread rule.
- G3. The gain at 40% is larger than at 50%.

If G2 fails, the reading is wrong and the finding is that Gemma resists the rule for another reason, which would be reported as such. `analysis/analyze_models.py --cap-pct 50` and `--cap-pct 40` print the verdicts for G2. G3 is read from the two tables.
