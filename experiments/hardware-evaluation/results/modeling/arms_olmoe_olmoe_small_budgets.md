# Arms, predicted before the runs (simulator/arms_olmoe.py), small_budgets

Routing: experiments/hardware-evaluation/data/20261130_234015_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r5/experts.csv, 1 prompt(s). Static list of arm P from 19 other prompts. Estimated time uses the faults and MiB fit of costbenefit.py and counts the MiB read to pin.

| Arm | Reserve (MiB) | Feedback | Faults per token | Against S | MiB read by the model | MiB read to pin | Pins released per token | Pinned at token end (MiB) | Estimated ms per token | Against S |
|---|---|---|---|---|---|---|---|---|---|---|
| S |  |  | 2,269 | 1.00 | 304 | 0 | 0.0 | 0 | 429 | 1.00 |
| P |  |  | 2,291 | 1.01 | 306 | 0 | 0.0 | 0 | 431 | 1.01 |
| D58 |  |  | 2,218 | 0.98 | 297 | 0 | 0.0 | 57 | 424 | 0.99 |
| D116 |  |  | 2,193 | 0.97 | 293 | 0 | 0.0 | 115 | 421 | 0.98 |
| D232 |  |  | 2,117 | 0.93 | 283 | 0 | 0.0 | 231 | 413 | 0.96 |
| G58 | 256.0 | yes | 2,218 | 0.98 | 297 | 0 | 0.0 | 57 | 424 | 0.99 |
| G58 | 256.0 | no | 2,218 | 0.98 | 297 | 0 | 0.0 | 57 | 424 | 0.99 |
| G116 | 256.0 | yes | 2,193 | 0.97 | 293 | 0 | 0.0 | 115 | 421 | 0.98 |
| G116 | 256.0 | no | 2,193 | 0.97 | 293 | 0 | 0.0 | 115 | 421 | 0.98 |
| G232 | 256.0 | yes | 2,117 | 0.93 | 283 | 0 | 0.0 | 231 | 413 | 0.96 |
| G232 | 256.0 | no | 2,117 | 0.93 | 283 | 0 | 0.0 | 231 | 413 | 0.96 |
