# Lock and logits (plan: plans/lock-logits.md)

Control C = stock run again against the saved stock logits: the floor set by the 16-bit storage of the base file.

| Model | Cap MiB | Locked MiB | PPL control | PPL lock | Mean KLD lock | Max KLD lock | Max KLD control | Same top % |
|---|---|---|---|---|---|---|---|---|
| tinyllama | 445 | 333.2 | 51.818904 | 51.818904 | 0.000000 | 0.000060 | 0.000060 | 100.000 |
| qwen3_4b | 1666 | 1252.4 | 47.607389 | 47.607389 | 0.000000 | 0.000061 | 0.000061 | 100.000 |

L1 mean KLD 0: pass
L2 same top 100%: pass
L3 same perplexity (lock vs control, all printed digits): pass
Lock indistinguishable from the control (max KLD and RMS dp equal): yes
