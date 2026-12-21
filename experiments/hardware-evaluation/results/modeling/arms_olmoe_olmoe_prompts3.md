# Arms, predicted before the runs (simulator/arms_olmoe.py), prompts3

Routing: /home/claude/pw/simulator/../experiments/page-traces/results/maps/routing_olmoe.csv, 3 prompt(s). Static list of arm P from 16 other prompts. Estimated time uses the faults and MiB fit of costbenefit.py and counts the MiB read to pin.

| Arm | Reserve (MiB) | Feedback | Faults per token | Against S | MiB read by the model | MiB read to pin | Pins released per token | Pinned at token end (MiB) | Estimated ms per token | Against S |
|---|---|---|---|---|---|---|---|---|---|---|
| S |  |  | 2,147 | 1.00 | 288 | 0 | 0.0 | 0 | 416 | 1.00 |
| P |  |  | 2,241 | 1.04 | 300 | 0 | 0.0 | 0 | 426 | 1.02 |
| D465 |  |  | 2,988 | 1.39 | 393 | 1 | 0.0 | 464 | 505 | 1.21 |
| D930 |  |  | 3,617 | 1.68 | 468 | 72 | 0.0 | 929 | 594 | 1.43 |
| G465 | 256.0 | yes | 2,988 | 1.39 | 393 | 1 | 0.0 | 464 | 505 | 1.21 |
| G465 | 256.0 | no | 2,988 | 1.39 | 393 | 1 | 0.0 | 464 | 505 | 1.21 |
| G930 | 256.0 | yes | 3,732 | 1.74 | 484 | 82 | 30.3 | 929 | 609 | 1.46 |
| G930 | 256.0 | no | 3,708 | 1.73 | 481 | 79 | 30.3 | 929 | 606 | 1.46 |
