# hint sweep, OLMoE at a 1,254 MiB cap (simulator/hints.py)

Replay of 19 prompts of the trace study routing, decode tokens from 10 on, page cache 1076 MiB, 256 KiB read-around, 8 experts named per hint, beta 0.9. Speed is estimated as 25.7 ms plus 194 us per fault (provisional, from one dev run) and is given only to rank the policies.

## Policies without hints

| Policy | Faults per token | Read per token (MiB) | Wasted (MiB) | Estimated tok/s |
|---|---|---|---|---|
| lru | 2,268 | 304.2 | 35.6 | 2.15 |
| pin | 4,909 | 653.0 | 72.2 | 1.02 |
| group | 2,317 | 310.3 | 41.2 | 2.10 |
| prob | 2,324 | 311.3 | 41.2 | 2.10 |
| opt |  | 129.7 | 0.0 |  |
| freq | 2,096 | 278.0 | 50.5 | 2.31 |

## Hints from the real predictors of 
Previous layer is known 1 layer ahead, last token and most used here 15 layers ahead. The probability given to a named expert is the hit rate of the predictor at that k.

| Predictor | k | Hit rate | Fetch ahead | Faults per token | Against LRU | Read per token (MiB) | Fetched ahead (MiB) | Estimated tok/s |
|---|---|---|---|---|---|---|---|---|
| most used here | 8 | 0.352 | idle | 2,095 | 0.92 | 281 | 4 | 2.31 |
| most used here | 8 | 0.352 | instant | 2,095 | 0.92 | 282 | 4 | 2.31 |
| most used here | 8 | 0.352 | none | 2,094 | 0.92 | 278 | 0 | 2.32 |
| most used here | 16 | 0.541 | idle | 3,887 | 1.71 | 521 | 18 | 1.28 |
| most used here | 16 | 0.541 | instant | 3,891 | 1.72 | 524 | 20 | 1.28 |
| most used here | 16 | 0.541 | none | 3,906 | 1.72 | 506 | 0 | 1.28 |
| last token | 8 | 0.385 | idle | 1,994 | 0.88 | 264 | 0 | 2.42 |
| last token | 8 | 0.385 | instant | 1,994 | 0.88 | 264 | 0 | 2.42 |
| last token | 8 | 0.385 | none | 1,994 | 0.88 | 264 | 0 | 2.42 |
| last token | 16 | 0.549 | idle | 3,914 | 1.73 | 513 | 6 | 1.27 |
| last token | 16 | 0.549 | instant | 3,914 | 1.73 | 512 | 4 | 1.27 |
| last token | 16 | 0.549 | none | 3,919 | 1.73 | 508 | 0 | 1.27 |
| previous layer | 8 | 0.5 | idle | 2,092 | 0.92 | 303 | 26 | 2.32 |
| previous layer | 8 | 0.5 | instant | 1,228 | 0.54 | 442 | 281 | 3.79 |
| previous layer | 8 | 0.5 | none | 2,095 | 0.92 | 278 | 0 | 2.31 |
| previous layer | 16 | 0.699 | idle | 2,093 | 0.92 | 303 | 26 | 2.32 |
| previous layer | 16 | 0.699 | instant | 866 | 0.38 | 745 | 632 | 5.16 |
| previous layer | 16 | 0.699 | none | 2,095 | 0.92 | 278 | 0 | 2.31 |

## Hints, no fetch ahead (probability and protection only): faults per token

LRU: 2,268. Rows: lead time in layers (16 is one token). Columns: accuracy.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 2,096 | 2,096 | 2,095 | 2,095 | 2,095 | 2,094 |
| 4 | 2,096 | 2,094 | 2,093 | 2,092 | 2,089 | 2,087 |
| 16 | 2,084 | 2,034 | 1,981 | 1,936 | 1,840 | 1,745 |

## Hints, no fetch ahead (probability and protection only): read per token (MiB)

LRU: 304. Rows: lead time in layers (16 is one token). Columns: accuracy.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 278 | 278 | 278 | 278 | 278 | 278 |
| 4 | 278 | 278 | 278 | 277 | 277 | 277 |
| 16 | 276 | 270 | 262 | 256 | 244 | 231 |

## Hints, fetch ahead while the model computes, 1000 MiB/s: faults per token

LRU: 2,268. Rows: lead time in layers (16 is one token). Columns: accuracy.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 2,095 | 2,095 | 2,095 | 2,094 | 2,091 | 1,890 |
| 4 | 2,095 | 2,093 | 2,091 | 2,088 | 2,081 | 1,882 |
| 16 | 2,086 | 2,033 | 1,976 | 1,927 | 1,817 | 1,541 |

## Hints, fetch ahead while the model computes, 1000 MiB/s: read per token (MiB)

LRU: 304. Rows: lead time in layers (16 is one token). Columns: accuracy.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 304 | 304 | 303 | 303 | 303 | 275 |
| 4 | 303 | 303 | 303 | 303 | 302 | 274 |
| 16 | 302 | 295 | 288 | 281 | 266 | 229 |

## Hints, fetch ahead completes at once (upper bound): faults per token

LRU: 2,268. Rows: lead time in layers (16 is one token). Columns: accuracy.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 1,902 | 1,666 | 1,416 | 1,201 | 738 | 283 |
| 4 | 2,002 | 1,749 | 1,482 | 1,254 | 765 | 288 |
| 16 | 2,199 | 1,854 | 1,516 | 1,246 | 724 | 283 |

## Hints, fetch ahead completes at once (upper bound): read per token (MiB)

LRU: 304. Rows: lead time in layers (16 is one token). Columns: accuracy.

| Lead | 0.125 | 0.25 | 0.385 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|---|
| 1 | 622 | 570 | 515 | 468 | 366 | 264 |
| 4 | 643 | 589 | 532 | 483 | 377 | 272 |
| 16 | 655 | 595 | 533 | 478 | 362 | 247 |
