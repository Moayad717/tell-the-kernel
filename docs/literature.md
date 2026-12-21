# Literature review: candidate papers

Date: 2026-10-10. Status: first pass, access links added.

Search scope: 2023 to 2026, plus a few core older papers. Sources: ACM DL, USENIX, IEEE, arXiv, Semantic Scholar. Every DOI below was taken from the publisher page, the arXiv page or a library record. USENIX papers have no DOI, so their USENIX link is given instead. arXiv-only papers use the arXiv DOI (10.48550/arXiv.ID).

Correlation scale: High = same problem or same layer as ours. Medium = useful for one phase or one RQ. Low = background only.

## Proposed top 3 for the official review

1. **mzCache** (paper 1). Shows the problem exists: the OS evicts llama.cpp weights under memory pressure and inference slows down. They fix it in the app, we fix it in the OS.
2. **cache_ext** (paper 2). Same layer as us: a custom page cache eviction policy per application. It is generic and has no idea of inference phase or scheduling.
3. **FlexInfer** (paper 3). Same setting as our locking experiments (`experiments/simple-fixes`): on-device inference under a memory budget, using memory locking and prefetching. Done inside the inference engine.

Alternatives if we want one paper per RQ: NeoMem (paper 21) for RQ3 and ProMoE (paper 10) for the predictor.

## How our work compares with the top 3

Based on the abstracts. To confirm after reading the full papers.

| | mzCache | cache_ext | FlexInfer | Ours |
|---|---|---|---|---|
| DOI | 10.48550/arXiv.2609.01338 | 10.1145/3731569.3764820 | 10.1145/3721146.3721961 | n/a |
| Where the fix lives | In the app (llama.cpp) | In the OS page cache | In the app | In the OS |
| Knows the workload is an LLM | Yes | No, generic | Yes | Yes, through a phase signal |
| Touches the CPU scheduler | No | No | No | Yes, coordinated with reclaim |
| Protects other workloads | No | Isolates policies only | No | Yes, backs off under pressure |
| Kernel guess against hardware report | No | No | No | Yes (RQ3) |
| Works for any engine without code changes | No | Yes, but needs a policy per app | No | Yes |

Are their fixes better? For one app running alone, an app-level fix (mzCache, FlexInfer) can be faster, because the app knows the exact layer order and the OS has to infer it. This is what RQ3 measures. Our case is stronger when the engine cannot be changed, when several workloads share memory, and when scheduling and reclaim have to work together.

Overlap to handle:
1. The simple-fixes study pinning rule is close to FlexInfer's balanced memory locking. It is a baseline, not a contribution, and FlexInfer is cited for it.
2. A new eviction policy alone would read as one more cache_ext policy. The contribution is the phase signal, the scheduler link and the RQ3 comparison. cache_ext is a candidate mechanism for building the controller.
3. When reading cache_ext, check whether it was tested on a cyclic access pattern like decode.
4. Drop behind and fetch ahead is the known optimal policy for a loop (EELRU, paper 25, FlexInfer). It is a baseline, not a contribution. Our part is measuring that Linux does the opposite and getting the gap back through OS hints.

## Access (free full text for every paper)

No paper needs to be bought. ACM Digital Library has been fully open access since 1 January 2026, USENIX and ACL papers are always free, and every other paper has a free arXiv or author copy.

| # | Paper | DOI | Free full text |
|---|---|---|---|
| 1 | mzCache | 10.48550/arXiv.2609.01338 | https://arxiv.org/abs/2609.01338 |
| 2 | cache_ext | 10.1145/3731569.3764820 | https://doi.org/10.1145/3731569.3764820 (ACM, open access) |
| 3 | FlexInfer | 10.1145/3721146.3721961 | https://euromlsys.eu/pdf/euromlsys25-38.pdf |
| 4 | LLM in a flash | 10.18653/v1/2024.acl-long.678 | https://aclanthology.org/2024.acl-long.678.pdf |
| 5 | prima.cpp | 10.48550/arXiv.2504.08791 | https://arxiv.org/abs/2504.08791 |
| 6 | CHEOPS I/O study | 10.1145/3719330.3721230 | https://atlarge-research.com/pdfs/2025-cheops-llm.pdf |
| 7 | PageFlex | none (USENIX) | https://cseweb.ucsd.edu/~snoeren/papers/pageflex-atc25.pdf |
| 8 | FetchBPF | none (USENIX) | https://usenix.org/system/files/atc24-cao.pdf |
| 9 | TMO | 10.1145/3503222.3507731 | https://www.pdl.cmu.edu/PDL-FTP/NVM/tmo_asplos22.pdf |
| 10 | ProMoE | 10.48550/arXiv.2410.22134 | https://arxiv.org/abs/2410.22134 |
| 11 | MoE-Infinity | 10.48550/arXiv.2401.14361 | https://arxiv.org/abs/2401.14361 |
| 12 | Pre-gated MoE | 10.1109/ISCA59077.2024.00078 (arXiv 2308.12066) | https://www.microsoft.com/en-us/research/uploads/prodnew/2024/05/isca24_pregated_moe_camera_ready.pdf |
| 13 | EdgeMoE | 10.48550/arXiv.2308.14352 | https://arxiv.org/abs/2308.14352 |
| 14 | MoE-Lightning | 10.48550/arXiv.2411.11217 | https://arxiv.org/abs/2411.11217 |
| 15 | PreScope | 10.48550/arXiv.2509.23638 | https://arxiv.org/abs/2509.23638 |
| 16 | PowerInfer | 10.1145/3694715.3695964 | https://ipads.se.sjtu.edu.cn/_media/publications/song-sosp24.pdf |
| 17 | Neuralink | 10.1145/3676642.3736114 | https://arxiv.org/abs/2410.19274 |
| 18 | FlexGen | 10.48550/arXiv.2303.06865 | https://proceedings.mlr.press/v202/sheng23a.html |
| 19 | LLM as a System Service | 10.48550/arXiv.2403.11805 | https://arxiv.org/abs/2403.11805 |
| 20 | SERENO | none (USENIX) | https://www.usenix.org/system/files/osdi26-xin.pdf |
| 21 | NeoMem | 10.1109/MICRO61859.2024.00111 (arXiv 2403.18702) | https://arxiv.org/abs/2403.18702 |
| 22 | AutoUVM | 10.48550/arXiv.2609.06172 | https://arxiv.org/abs/2609.06172 |
| 23 | Towards Agentic OS | 10.48550/arXiv.2509.01245 | https://arxiv.org/abs/2509.01245 |
| 24 | PhaseGate | 10.48550/arXiv.2610.04537 | https://arxiv.org/abs/2610.04537 |
| 25 | NeuroPrefetcher | 10.48550/arXiv.2608.22643 | https://arxiv.org/abs/2608.22643 |
| Old | Token-ordered LRU | 10.1016/j.peva.2004.10.002 | https://u.cs.biu.ac.il/~wisemay/2os/thrashing/jiang3.pdf |
| Old | LIRS | 10.1145/511334.511340 | https://u.cs.biu.ac.il/~wisemay/2os/lru/lirs.pdf |
| Old | EELRU | 10.1145/301453.301486 | https://www3.amherst.edu/~sfkaplan/papers/EELRU-SIGMETRICS-1999.pdf |
| Old | TPP | 10.1145/3582016.3582063 | https://arxiv.org/abs/2206.02878 |

DOI check (doi.org resolver, 2026-10-10): resolved for papers 1, 2, 3, 4, 9, 16, 17, 24 and for Denning and vLLM. Paper 6 (CHEOPS) is taken from its ACM page but the resolver check was rate limited. The other arXiv DOIs follow the standard arXiv format and still need a click to confirm. mzCache is a MobiCom 2026 paper. Its ACM DOI 10.1145/3795866.3844495 is printed on the paper but did not resolve on doi.org on 2026-10-15, so the arXiv DOI is used until the ACM one is live. Update 2026-10-25: CHEOPS (10.1145/3719330.3721230) confirmed on Crossref, and the mzCache ACM DOI is now live (MobiCom '26, pp. 1494-1508), so the thesis uses it.

If an arXiv version differs from the published one, cite the published version (DOI) in the thesis and use arXiv only for reading.

## A. Closest to our problem

### 1. mzCache: On-Device LLM Memory Management under Multitasking (ACM MobiCom 2026)
Yu, Kim, Park, Lee. DOI (arXiv, the ACM DOI is not registered yet): 10.48550/arXiv.2609.01338
- What it does: on phones, when other apps run, the OS evicts LLM weights and KV cache and inference has to reload from storage. mzCache takes over eviction itself, splits LLM memory into small buffers that can be evicted and restored in parts, and restores memory on the CPU while the GPU keeps running. Built on llama.cpp. 2.1 to 5.5 times faster time to first token than offloading to storage.
- Link to us: High. Same root problem (OS evicts model weights under pressure) on the same engine. Strong evidence for our problem statement.
- Difference: fix is inside the app, on mobile, and does not touch OS reclaim or scheduling. Our work changes the OS side and works for any engine.

### 2. cache_ext: Customizing the Page Cache with eBPF (SOSP 2025)
Zussman, Zarkadas, Carin, Cheng, Franke, Pfefferle, Cidon. DOI: 10.1145/3731569.3764820
- What it does: lets each application load its own page cache eviction policy into Linux without changing the kernel, while keeping applications isolated. Eight policies implemented. Up to 70 percent higher throughput and 58 percent lower tail latency.
- Link to us: High. It confirms that one default eviction policy fails for some access patterns, which is our LRU finding. It is also a possible way to build our controller.
- Difference: no LLM workload, no notion of inference phase, no link to the CPU scheduler.

### 3. FlexInfer: Breaking Memory Constraint via Flexible and Efficient Offloading for On-Device LLM Inference (EuroMLSys 2025)
Du, Wu, Kharlamova, Guan, Xue. DOI: 10.1145/3721146.3721961
- What it does: runs LLMs on devices with less memory than the model, using asynchronous prefetching, balanced memory locking and keeping selected tensors resident. Up to 12.5 times faster than existing methods under tight memory.
- Link to us: High. Very close to our simple fix (locking in order of use, `experiments/simple-fixes`) (pin part of the weights, stream the rest). A natural baseline to compare against.
- Difference: works inside the inference engine. Does not deal with other workloads, reclaim or scheduling. To check: which engine it uses as baseline.

### 4. LLM in a flash: Efficient LLM Inference with Limited Memory (ACL 2024)
Alizadeh et al. (Apple). DOI: 10.18653/v1/2024.acl-long.678
- What it does: runs models up to twice the DRAM size from flash. Loads only needed weights, reads larger contiguous chunks and reuses recently loaded ones.
- Link to us: High for motivation. Same situation (model bigger than memory).
- Difference: app-level and model-specific (relies on sparsity). The OS is not involved.

### 5. prima.cpp: Fast 30 to 70B LLM Inference on Low-Resource Home Clusters (arXiv 2025)
Li et al. DOI: 10.48550/arXiv.2504.08791
- What it does: runs 70B models across home devices built on llama.cpp. Mentions a prefetch and release conflict in mmap-based offloading and fixes it.
- Link to us: Medium to High. Direct evidence that mmap-based weight loading in llama.cpp has OS-level problems.
- Difference: distributed setup, the fix is in the engine.

### 6. An I/O Characterizing Study of Offloading LLM Models and KV Caches to NVMe SSD (CHEOPS 2025)
Ren, Doekemeijer, De Matteis, Pinto, Stoica, Trivedi. DOI: 10.1145/3719330.3721230
- What it does: measures block-level I/O when DeepSpeed and FlexGen offload weights and KV cache to SSD. Weight offloading is mostly 128 KiB reads and does not saturate the SSD.
- Link to us: Medium. A characterization paper, like our pilot sweep and cliff study. Useful for method and for comparing I/O numbers.
- Difference: explicit offloading by the framework, not OS paging. No page cache or mmap.

## B. OS memory policy (controller side)

### 7. PageFlex: User-space Delegation of Linux Paging Policies with eBPF (USENIX ATC 2025)
Yelam et al. (Google, UCSD, UW). No DOI. https://www.usenix.org/conference/atc25/presentation/yelam
- What it does: moves paging decisions to user space with low overhead, with different policies per memory region and per application phase. Under 1 percent slowdown.
- Link to us: High for design. Per-phase paging policy is close to our phase-aware controller.
- Difference: targets cloud memory tiering, not LLM inference, no scheduler link.

### 8. FetchBPF: Customizable Prefetching Policies in Linux with eBPF (USENIX ATC 2024)
Cao, Patel, Lim, Han, Pasquier. No DOI. https://www.usenix.org/conference/atc24/presentation/cao
- What it does: adds hooks so custom prefetching policies can run in the kernel on page faults. Matches native kernel policies with negligible overhead.
- Link to us: Medium. A way to prefetch the next layer before it faults.
- Difference: generic workloads, no prediction of layer order.

### 9. TMO: Transparent Memory Offloading in Datacenters (ASPLOS 2022)
Weiner et al. (Meta). DOI: 10.1145/3503222.3507731
- What it does: uses PSI (pressure stall information) to decide how much memory to offload without hurting applications. Deployed at Meta.
- Link to us: Medium. Our back-off controller (`experiments/hardware-evaluation`) uses PSI the same way.
- Difference: offloads cold memory, not protecting a hot cyclic working set.

## C. Prediction

### 10. ProMoE: Fast MoE-based LLM Serving using Proactive Caching (arXiv 2024)
Song, Zhong, Chen, Chen. DOI: 10.48550/arXiv.2410.22134
- What it does: predicts which experts the next layers need from intermediate results and fetches them early. About 2.2 times faster prefill and 2.1 times faster decode than existing offloading.
- Link to us: High for the predictor. Same goal as the watcher study (predict the next needed data).
- Difference: GPU and host memory managed by the app. We feed predictions to the OS.

### 11. MoE-Infinity: Efficient MoE Inference on Personal Machines with Sparsity-Aware Expert Cache (arXiv 2024)
Xue, Fu, Lu, Mai, Marina. DOI: 10.48550/arXiv.2401.14361
- What it does: records expert activation traces and uses them to guide cache replacement and prefetching at batch size 1. 3.1 to 16.7 times lower per-token latency.
- Link to us: High for the predictor. Trace-driven replacement is close to our baseline predictors (`experiments/simple-fixes`).
- Difference: app-level cache on GPU memory.

### 12. Pre-gated MoE: An Algorithm-System Co-Design for Fast and Scalable MoE Inference (ISCA 2024)
Hwang et al. DOI: 10.1109/ISCA59077.2024.00078 (arXiv 2308.12066)
- What it does: changes the gate so the experts for the next layer are chosen one layer early, which hides the time to fetch them.
- Link to us: Medium. Shows how much earlier knowledge of the next experts helps. Related to RQ3 (how early a message must arrive).
- Difference: needs model changes. We do not change the model.

### 13. EdgeMoE: Empowering Sparse LLMs on Mobile Devices (arXiv 2023, updated 2025)
Yi, Guo, Wei, Zhou, Wang, Xu. DOI: 10.48550/arXiv.2308.14352
- What it does: keeps non-expert weights in memory, loads experts from storage when needed, and preloads likely experts.
- Link to us: Medium. Same split of hot and cold weights on a device.
- Difference: app-level, uses quantization per expert.

### 14. MoE-Lightning: High-Throughput MoE Inference on Memory-constrained GPUs (arXiv 2024)
Cao et al. DOI: 10.48550/arXiv.2411.11217
- What it does: pipelines CPU, GPU and I/O with paged weights and uses a roofline model to pick configurations. Up to 10.3 times higher throughput.
- Link to us: Low to Medium. Batch throughput focus, not single-user decode.

### 15. PreScope: Prefetching for Resource-Constrained MoE Inference (arXiv 2025)
DOI: 10.48550/arXiv.2509.23638
- Link to us: Medium. Expert prefetching under limited memory. Abstract not read yet.

## D. Offloading and on-device systems (background)

### 16. PowerInfer: Fast LLM Serving with a Consumer-grade GPU (SOSP 2024)
Song, Mi, Xie, Chen. DOI: 10.1145/3694715.3695964
- Splits neurons into hot (kept on GPU) and cold (on CPU) based on activation statistics.
- Link to us: Medium. Same hot and cold idea, but at neuron level and inside the engine.

### 17. Neuralink: Fast LLM Inference on Smartphones with Neuron Co-Activation Linking (ASPLOS 2025)
Wang et al. DOI: 10.1145/3676642.3736114
- Places neurons that fire together next to each other in flash so reads are contiguous. 1.49 times lower latency.
- Link to us: Medium. File layout matters for how many pages are read, related to amplification.

### 18. FlexGen: High-Throughput Generative Inference of LLMs with a Single GPU (ICML 2023)
Sheng et al. DOI: 10.48550/arXiv.2303.06865
- Offloads weights and KV cache across GPU, CPU and disk with a planned schedule.
- Link to us: Low to Medium. Classic offloading baseline, throughput oriented.

### 19. LLM as a System Service on Mobile Devices (arXiv 2024)
Yin, Xu, Li, Liu. DOI: 10.48550/arXiv.2403.11805
- Runs the LLM as a system service and compresses and swaps KV cache in chunks. Up to 100 times lower context switch latency.
- Link to us: Medium. Treats LLM memory as an OS service, but manages KV cache, not weights.

### 20. SERENO: Taming Memory Bandwidth Contention in Mobile LLM Inference (USENIX OSDI 2026)
Xin, Shi, Dong, Mi. No DOI. https://www.usenix.org/system/files/osdi26-xin.pdf
- Background LLM inference makes foreground apps janky through memory bandwidth contention. A controller throttles the LLM. Jank down by up to 92.6 percent.
- Link to us: Medium. Matches our bandwidth control experiment (slowdown without faults) and our fairness evaluation (RQ2).

## E. Hardware-reported information (RQ3)

### 21. NeoMem: Hardware/Software Co-Design for CXL-Native Memory Tiering (MICRO 2024)
Zhou et al. DOI: 10.1109/MICRO61859.2024.00111 (arXiv 2403.18702)
- A unit on the CXL device controller tracks memory accesses and reports page hotness to the OS, which then promotes hot pages. 32 to 67 percent speedup.
- Link to us: High for RQ3. The device tells the OS what is hot, instead of the OS guessing. Closest example of hardware-reported information.
- Difference: reports hotness (frequency), not phase or next data.

### 22. AutoUVM: Automated Prefetching for LLMs under UVM Oversubscription (arXiv 2026)
Lin et al. DOI: 10.48550/arXiv.2609.06172
- Exposes tensor-level access information to drive prefetching when the model is larger than GPU memory. 3.1 times faster than baseline UVM, fewer page faults.
- Link to us: Medium to High. Same pattern as RQ3 (information from the workload drives paging), on GPU unified memory.

## F. Scheduling

### 23. Towards Agentic OS: An LLM Agent Framework for Linux Schedulers (arXiv 2025)
Zheng et al. DOI: 10.48550/arXiv.2509.01245
- Uses LLM agents to pick and tune sched_ext schedulers.
- Link to us: Low. Already in the proposal. CPU only, no memory.

### 24. PhaseGate: Phase-Aware CPU Retrieval Scheduling for On-Device LLMs on Unified Memory (arXiv 2026)
DOI: 10.48550/arXiv.2610.04537
- Title suggests phase-aware CPU scheduling on device. Abstract not read yet (page was rate limited). To check, could be close to RQ2.

## G. Drop behind and fetch ahead (the simple-fixes study)

Added 2026-10-24. The trace study replay (`simulator/dropbehind.py`) shows that dropping the pages just used and fetching the next ones early reaches the optimal reads on the decode loop. The idea is known, these papers are cited for it.

### 25. NeuroPrefetcher: Storage-Aware Sparse LLM Inference via Delta Prefetching (arXiv 2026)
Dhar et al. DOI: 10.48550/arXiv.2608.22643
- Predicts the active neurons of every later layer after layer 0, then reads only the missing rows from NVMe with io_uring while the dense part computes. Rows that leave the active set are released and their slots reused.
- 7.9 to 12.0 times faster than llama.cpp when the model exceeds memory, 1.1 to 1.2 times near the point where it fits.
- Link to us: Medium to High. Same fetch ahead and explicit release, and llama.cpp is their baseline.
- Difference: done in the app with its own buffers, needs a GPU and a sparsity predictor. Ours keeps llama.cpp and mmap and gives the OS hints.

### Older and already listed papers in this group
- EELRU (Smaragdakis, Kaplan and Wilson, SIGMETRICS 1999): detects loops larger than memory and evicts early instead of the least recently used page, so only a few pages fault per loop. The classic version of our drop behind rule.
- LIRS (core older papers): also built to resist loop patterns.
- FlexInfer (3), LLM in a flash (4), FlexGen (18), AutoUVM (22): prefetch the next weights while computing, inside the engine.

## Core older papers (from the proposal)

| Paper | DOI |
|---|---|
| Denning, The working set model for program behavior (CACM 1968) | 10.1145/363095.363141 |
| Jiang and Zhang, Token-ordered LRU (Performance Evaluation 2005) | 10.1016/j.peva.2004.10.002 |
| Jiang and Zhang, LIRS (SIGMETRICS 2002) | 10.1145/511334.511340 |
| Smaragdakis, Kaplan and Wilson, EELRU (SIGMETRICS 1999) | 10.1145/301453.301486 |
| Maruf et al., TPP (ASPLOS 2023) | 10.1145/3582016.3582063 |
| Kwon et al., vLLM PagedAttention (SOSP 2023) | 10.1145/3600006.3613165 |
| Zhong et al., DistServe (OSDI 2024) | USENIX, no DOI |

## Open items
- DOIs marked "to confirm" checked on 2026-10-25 (Crossref and publisher pages): Token-ordered LRU, LIRS, EELRU, TPP, Pre-gated MoE, NeoMem, CHEOPS and mzCache all match. Done.
- Read abstracts of PreScope (15) and PhaseGate (24).
- Read paper 25 (NeuroPrefetcher) in full.
- Pick the final 3 together.
- Top 3 and xTier read in full on 2026-10-15, notes in `experiments/cliff-and-amplification/related-work-notes.md`. S-Tiering still to read (IEEE paywall).
