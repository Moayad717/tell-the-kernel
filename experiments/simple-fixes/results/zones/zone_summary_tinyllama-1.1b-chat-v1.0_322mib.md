Run: 20261025_014500_tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf_cap322mib_file_r2

# tinyllama-1.1b-chat-v1.0 at 322mib: evictions by memory zone

Steady decode tokens 10 on (110 tokens). MiB per token, cache in MiB.

| Zone | Cache | Read | Evicted | Kept | Share of evictions |
|---|---|---|---|---|---|
| DMA | 0.0 | 0.0 | 0.0 | 0.0 | 0.000 |
| DMA32 | 0.0 | 0.0 | 0.0 | 0.0 | 0.000 |
| Normal | 279.4 | 601.3 | 601.4 | 0.5 | 1.000 |

Age groups split at 260 MiB of the order of use (least evictions between the two peaks).

| Zone | Young MiB/token | Old MiB/token | Young share | Mean age young | Mean age old |
|---|---|---|---|---|---|
| Normal | 353.4 | 247.3 | 0.588 | 199 | 398 |
