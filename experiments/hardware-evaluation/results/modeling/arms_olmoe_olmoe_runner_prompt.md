# Arms, predicted before the runs (simulator/arms_olmoe.py), runner_prompt

Routing: experiments/hardware-evaluation/data/20261130_234015_OLMoE-1B-7B-0125-Q4_K_M.gguf_cap1254mib_file_r5/experts.csv, 1 prompt(s). Static list of arm P from 19 other prompts. Estimated time uses the faults and MiB fit of costbenefit.py and counts the MiB read to pin.

| Arm | Reserve (MiB) | Feedback | Faults per token | Against S | MiB read by the model | MiB read to pin | Pins released per token | Pinned at token end (MiB) | Estimated ms per token | Against S |
|---|---|---|---|---|---|---|---|---|---|---|
| S |  |  | 2,269 | 1.00 | 304 | 0 | 0.0 | 0 | 429 | 1.00 |
| P |  |  | 2,291 | 1.01 | 306 | 0 | 0.0 | 0 | 431 | 1.01 |
| D465 |  |  | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| D930 |  |  | 3,935 | 1.73 | 510 | 91 | 0.0 | 929 | 634 | 1.48 |
| G465 | 128.0 | yes | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| G465 | 128.0 | no | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| G465 | 256.0 | yes | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| G465 | 256.0 | no | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| G465 | 512.0 | yes | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| G465 | 512.0 | no | 3,677 | 1.62 | 483 | 3 | 0.0 | 464 | 580 | 1.35 |
| G930 | 128.0 | yes | 3,935 | 1.73 | 510 | 91 | 0.0 | 929 | 634 | 1.48 |
| G930 | 128.0 | no | 3,935 | 1.73 | 510 | 91 | 0.0 | 929 | 634 | 1.48 |
| G930 | 256.0 | yes | 4,056 | 1.79 | 527 | 91 | 30.3 | 929 | 647 | 1.51 |
| G930 | 256.0 | no | 4,034 | 1.78 | 524 | 86 | 30.4 | 929 | 643 | 1.50 |
| G930 | 512.0 | yes | 4,160 | 1.83 | 541 | 229 | 100.7 | 929 | 704 | 1.64 |
| G930 | 512.0 | no | 4,118 | 1.81 | 535 | 205 | 100.6 | 929 | 692 | 1.61 |
