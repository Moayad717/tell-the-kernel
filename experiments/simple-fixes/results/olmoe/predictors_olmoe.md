# OLMoE baseline expert predictors

19 prompts (p13 left out), 2,432 decode tokens, 16 layers, 8 of 64 experts per token. Hit rate: share of the experts a token uses that were in the top k of the predictor, per layer. Tables from other prompts leave the scored prompt out.

| Predictor | k = 8 | k = 16 | k = 24 | k = 32 | k = 48 |
|---|---|---|---|---|---|
| last token | 0.385 | 0.549 | 0.684 | 0.792 | 0.951 |
| next in order | 0.088 | 0.174 | 0.262 | 0.352 | 0.529 |
| most used | 0.199 | 0.353 | 0.498 | 0.628 | 0.847 |
| most used here | 0.352 | 0.541 | 0.689 | 0.804 | 0.949 |
| previous layer | 0.500 | 0.699 | 0.808 | 0.876 | 0.958 |
| random | 0.125 | 0.250 | 0.376 | 0.502 | 0.752 |

Byte weighted hit rates differ by less than 0.005 from these (experts of one layer have the same size).
Range over prompts per predictor and k: `predictors_olmoe.csv` (prompt_min, prompt_max).
