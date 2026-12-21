# OLMoE expert routing (first result)

Date: 2026-10-20

Source: `analysis/olmoe_routing.py`, model `allenai/OLMoE-1B-7B-0125` (Hugging Face), float16 on a Kaggle T4 GPU, greedy, end of text ignored. 20 prompts from `shared/prompts.csv` (p00 is the prompt of the llama.cpp runs), 128 decode tokens each. Files: `routing_olmoe.csv` (46,256 rows, one per token and layer, 5,296 prefill and 40,960 decode), `routing_prompts_olmoe.csv` (prompt lengths, time and generated text), `routing_summary_olmoe.txt`.

The generated text reads normally for 19 prompts. p13 (poem) repeats the prompt over and over, as base models often do. Leaving it out changes reuse by 0.2 points, so the numbers below leave it out.

## Results

Decode tokens only, 19 prompts, 16 layers, 8 of 64 experts per token.

**Experts repeat from one token to the next.** 38.3% of the experts a token uses were also used by the previous token in the same layer. A random pick would give 12.5%. The middle layers repeat most (44 to 47% in layers 4 to 7) and the first two layers least (29 to 31%).

**Every expert is used.** All 64 experts of every layer fire at least once. The 8 most used experts of a layer take only 19 to 29% of the picks. No small set of experts covers most of the work.

**Recent use predicts the next token better than overall use.** Share of a token's experts already in a set kept per layer:

| Set kept per layer | Experts in the set (mean) | Share already in the set |
|---|---|---|
| Experts of the last token | 8.0 | 38.3% |
| Last 2 tokens | 12.9 | 48.5% |
| Last 4 tokens | 20.5 | 62.9% |
| Last 8 tokens | 30.2 | 77.6% |
| Last 16 tokens | 40.1 | 90.8% |
| Last 32 tokens | 47.2 | 96.7% |
| 8 most used (counted on the other prompts) | 8 | 20.0% |
| 16 most used | 16 | 35.7% |
| 32 most used | 32 | 62.1% |

Keeping the experts of the last 4 tokens (about 20 per layer, about 1.2 GB of the 3.7 GB of expert weights) gives the same share as keeping the 32 most used ones. So recency is the stronger signal for these prompts. This is a first look for not its result: scores the predictors properly (per prompt split, bytes instead of experts).

## Limits

- Routing is from the float16 Hugging Face model. The llama.cpp runs use Q4_K_M, and quantization can change the pick where two experts score close. Not measured yet.
- Base model, not instruct, so some outputs are web like text (p00 continues as an essay listing).
- 20 prompts of 128 tokens. Longer outputs could change the reuse numbers.

## Reproduce

Needs about 16 GB of GPU memory or 30 GB of RAM, so it was run on Kaggle.

```
python olmoe_routing.py --device cuda --dtype float16 --prompts prompts.csv --out out
```
