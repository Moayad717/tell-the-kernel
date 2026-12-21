# Where the cliff starts (plan `plans/cliff-edge.md`)

42 runs counted, 0 rejected by the rules. Mean of the repetitions, spread = max - min.

## TinyLlama

Speed at 100%: 61.12 tok/s. Load (median read at 100%): 650 MiB.

| Cap | Cap MiB | Arm | runs | tok/s | spread | % of 100% | read/token MiB | missing MiB | amplification | K / S |
|---|---|---|---|---|---|---|---|---|---|---|
| 100% | 705 | S | 3 | 61.12 | 0.19 | 100.0 | -0 | none |  |  |
| 95% | 673 | S | 3 | 60.39 | 0.46 | 98.8 | 0 | 12 | 0.03 |  |
| 95% | 673 | K | 3 | 60.41 | 0.66 | 98.8 | 0 | 12 | 0.01 | 1.00 |
| 90% | 641 | S | 3 | 18.23 | 2.88 | 29.8 | 8 | 44 | 0.18 |  |
| 90% | 641 | K | 3 | 32.18 | 3.38 | 52.7 | 6 | 44 | 0.14 | 1.77 |
| 85% | 609 | S | 3 | 3.16 | 0.17 | 5.2 | 285 | 76 | 3.74 |  |
| 85% | 609 | K | 3 | 9.31 | 0.42 | 15.2 | 104 | 76 | 1.37 | 2.94 |

## Qwen3-8B

Speed at 100%: 8.62 tok/s. Load (median read at 100%): 4808 MiB.

| Cap | Cap MiB | Arm | runs | tok/s | spread | % of 100% | read/token MiB | missing MiB | amplification | K / S |
|---|---|---|---|---|---|---|---|---|---|---|
| 100% | 5072 | S | 3 | 8.62 | 0.02 | 100.0 | 0 | none |  |  |
| 95% | 4821 | S | 3 | 8.57 | 0.02 | 99.5 | 5 | 183 | 0.03 |  |
| 95% | 4821 | K | 3 | 8.56 | 0.04 | 99.4 | 4 | 183 | 0.02 | 1.00 |
| 90% | 4571 | S | 3 | 0.89 | 0.08 | 10.3 | 1045 | 433 | 2.41 |  |
| 90% | 4571 | K | 3 | 2.03 | 0.13 | 23.5 | 541 | 433 | 1.25 | 2.28 |
| 85% | 4321 | S | 3 | 0.66 | 0.02 | 7.7 | 1806 | 683 | 2.64 |  |
| 85% | 4321 | K | 3 | 1.45 | 0.03 | 16.8 | 866 | 683 | 1.27 | 2.19 |

## Against the expectations (plan section 3)

- E1 TinyLlama: 95% keeps 98.8% of the 100% speed (expected under 50): missed
- E2 TinyLlama: speed falls at each 5-point step by the spread rule: 95>90 yes, 90>85 yes (held)
- E3 TinyLlama: amplification at 90% 0.18 (expected above 3 and above the 80% figure 3.28): missed
- E5 TinyLlama 95%: K 60.41 against S 60.39 tok/s, 1.00 times: missed
- E5 TinyLlama 90%: K 32.18 against S 18.23 tok/s, 1.77 times: held
- E5 TinyLlama 85%: K 9.31 against S 3.16 tok/s, 2.94 times: held
- E1 Qwen3-8B: 95% keeps 99.5% of the 100% speed (expected under 50): missed
- E2 Qwen3-8B: speed falls at each 5-point step by the spread rule: 95>90 yes, 90>85 yes (held)
- E3 Qwen3-8B: amplification at 90% 2.41 (expected above 3 and above the 80% figure 2.68): missed
- E5 Qwen3-8B 95%: K 8.56 against S 8.57 tok/s, 1.00 times: missed
- E5 Qwen3-8B 90%: K 2.03 against S 0.89 tok/s, 2.28 times: held
- E5 Qwen3-8B 85%: K 1.45 against S 0.66 tok/s, 2.19 times: held
