# Related work found for the MoE study (checked 16 Dec 2026)

Found by web search. Each paper still has to be read before we cite it or quote its numbers.

## The router bonus toward cached experts already exists
- **Cache-Prior**, "Mixture of Cache-Conditional Experts for Efficient Mobile Device Inference" (Qualcomm, arXiv 2412.00099, Dec 2024). It is training-free and adds a bonus to the router logits of experts in DRAM, which is the same idea as our `--moe-bias`. It reports about 2 times throughput on phones and GSM8K/MMLU changes under 0.1% at moderate bonus. https://arxiv.org/abs/2412.00099
- **CECAR**, "Cache & Expert Co-Aware Routing Accelerates On-Device Inference of MoE LLMs" (arXiv 2611.20119, Nov 2026). It biases toward experts in VRAM and prunes uncached low-priority ones. It reports 4.5 times on Qwen3-30B-A3B with 16 GB VRAM, and says binary cache-presence routing can be unstable. https://arxiv.org/abs/2611.20119
- **Cache-Aware Joint Router Adaptation** (arXiv 2609.04895). It trains auxiliary cache routers and keeps native top-k. https://arxiv.org/html/2609.04895v1
- **ReMoE** (arXiv 2605.27081). It fine-tunes the router for expert reuse, reports GSM8K −0.76 points and 44 to 50% lower time per token in llama.cpp on a Jetson. https://arxiv.org/abs/2605.27081
- **"Which Expert Misses Are Worth Waiting For? Substitution and Caching for MoE Inference on a Consumer GPU".** It uses pre-registered hypotheses. Substitution was non-inferior on GSM8K but not on HumanEval, which is the same question our round 2 asks. https://www.researchgate.net/publication/415292564

## Streaming experts from disk in llama.cpp
- Upstream PR #31469 (`--moe-direct-io`, out-of-core expert streaming, tested under `MemoryMax=6G`). Issue #29130 (slow prompt processing from mmap'd experts). Issue #20757 (two-tier expert cache). https://github.com/ggml-org/llama.cpp/pull/31469
- llama.app MoE cache docs: past about 1.2 times available memory, or the container limit, missing experts are read with direct I/O, bypassing the page cache. https://llama.app/docs/moe-cache
- waltgrace/llama-cpp-expert-sniper: `MADV_WILLNEED` on picked experts, the same as our `--moe-hint`, and better than its own LRU cache. routhjim/llama.cpp-lab PR #9 found WILLNEED within 1.5% of doing nothing, on their setup.
- thecodacus/llama.cpp PR #20: a hard mask to cached experts dropped GSM8K to 25/60, while soft settings stayed near baseline.

## What this leaves new in our study
- The bonus itself is not new (Cache-Prior). The hint is not new (expert-sniper). What may still be new:
  - all of it on the stock kernel's page cache under a cgroup memory limit, with residency taken from the page cache, with no private cache and no direct I/O;
  - the lock plus hint result, which is lossless (identical text);
  - the finding that KLD and same-top-token badly underrate the accuracy loss at large bonuses;
  - pre-registered accuracy on two tasks and two models.
- So this reads as a measurement and systems study that reproduces Cache-Prior's idea on stock Linux, not a new mechanism. Paper 1's argument ("tell the kernel the order") extends naturally to it. It may fit better as a section of the full paper or a thesis chapter than as a standalone paper.
