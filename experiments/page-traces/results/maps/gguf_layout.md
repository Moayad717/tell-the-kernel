# GGUF layout of the three models (first result)

Date: 2026-10-20

Source: `analysis/gguf_map.py`, header only, read from the Hugging Face files over HTTP range requests. File sizes match the files used in the runs (Qwen3-8B 5,027,783,488 bytes, TinyLlama 637.8 MiB). Tables: `tensor_map_<model>.csv`, `expert_map_olmoe.csv`, `gguf_summary_<model>.txt`.

## OLMoE-1B-7B-0125 Q4_K_M

| Item | Value |
|---|---|
| File | 4,018.3 MiB, 195 tensors |
| Layers, experts, used per token | 16, 64, 8 |
| Expert weights | 3,720.0 MiB, 92.6% of the tensor data |
| One expert (gate, up and down) | 3.375 MiB, or 3.891 MiB in the 8 layers where `down` is Q6_K (0, 1, 4, 7, 10, 13, 14, 15) |
| Read per token if no expert repeats | 465.0 MiB experts + 241.4 MiB the rest (embedding left out, one row is read) = 706.4 MiB, 17.6% of the file |

**Each expert is contiguous inside each of the three expert tensors.** llama.cpp keeps all 64 experts of a layer in `ffn_gate_exps`, `ffn_up_exps` and `ffn_down_exps`, with the expert as the outer dimension. So one expert is three slices per layer (1,179,648 bytes for gate and up, 1,179,648 or 1,720,320 for down), not one slab. Expert 0 to 63 sit side by side in each tensor. The check that slices add up to each tensor found no problem.

None of the 3,072 slices starts on a 4 KiB page. Tensors are aligned to 32 bytes only, so neighbouring experts share one page at each edge.

## Order in the file is not the order of use

The converter writes tensors sorted by name, not in the order the model runs.

- **Inside a layer** the order is alphabetical on all three models. For example in Qwen3 and OLMoE: `attn_k`, `attn_k_norm`, `attn_norm`, `attn_output`, `attn_q`, `attn_q_norm`, `attn_v`, then `ffn_down`, `ffn_gate`, (`ffn_gate_inp`), `ffn_norm`, `ffn_up`. The model uses `attn_norm` first and `ffn_down` last.
- **Layers in TinyLlama** are sorted as text: 0, 1, 10, 11, ..., 19, 2, 20, 21, 3, ..., 9. Qwen3 and OLMoE have layers in number order.
- **`output.weight`** (the last matrix used each token) is the first tensor in the file on all three models.

So the decode loop is a fixed permutation of the file, not a sweep from the start to the end. The staircase of offsets per token will have steps out of order, more so on TinyLlama. Pure LRU does not care about the order (any fixed loop gives the same result), so the cliff study simulator results still hold.

**Lead to check with the traces, not shown yet.** Readahead reads ahead in file order. At every place where file order and use order differ, readahead brings in pages of a tensor that is needed at a different time in the token, and those pages may be evicted again before use. This could be part of the extra third of the model that Linux reads per token (the cliff study and the cliff study.M4). `kind = fault` and `kind = add` rows in `page_reads.csv` (docs/data-format.md) are enough to measure it: readahead pages that are evicted without a fault in between.

## Qwen3-8B and TinyLlama

| Model | File | Tensors | Layers | Data starts at byte |
|---|---|---|---|---|
| Qwen3-8B Q4_K_M | 4,794.9 MiB | 399 | 36 | 5,956,416 |
| TinyLlama 1.1B Q4_K_M | 637.8 MiB | 201 | 22 | 1,709,440 |

Q4_K_M mixes types on both: `attn_v` and `ffn_down` are Q6_K in some layers and Q4_K in the others, so layers are not all the same size.

## Reproduce

```
python analysis/test_gguf_map.py && python analysis/gguf_map.py --name olmoe --url https://huggingface.co/allenai/OLMoE-1B-7B-0125-GGUF/resolve/main/OLMoE-1B-7B-0125-Q4_K_M.gguf
```
