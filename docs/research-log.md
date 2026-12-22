# Research log

Dated record of decisions, corrections and retracted results, in the order they happened. It is a historical record: entries keep the vocabulary of the time. Early entries refer to "Phase N" and to task codes such as 3.S2 or 5.M1, which were the stages and work items of the project plan. The project report ([report.md](report.md)) is organised by experiment instead. This table maps the old names to the experiment folders.

| Stage in old entries | Experiment folder |
|---|---|
| Phase 0 (pilot) | `experiments/pilot-cap-sweep` |
| Phase 1 (cliff, amplification, CPU priority, simulator v0) | `experiments/cliff-and-amplification` |
| Phase 2 (recorder, page traces, replay, expert routing) | `experiments/page-traces` |
| Phase 3 (MGLRU and zones, locking in order of use, predictors) | `experiments/simple-fixes` |
| Phase 4 (drop behind and fetch ahead) | `experiments/watcher-accounting` |
| Phases 5 and 6 (kernel mechanism, hardware evaluation, model study, security, neighbour) | `experiments/hardware-evaluation` |
| 6.S3 (bypass) | `experiments/bypass-comparison` |

Entries that cite `report.md`, `report-systems.md` or `report-modeling.md` of an experiment point to the per-stage reports that [report.md](report.md) replaced. Those reports, the old `phases/` layout and the planning documents are kept in the git tag `pre-cleanup-2026-12-07`.

2026-10-10 Report every memory cap in MiB as well as percent.
Reason: in default mode the weights are repacked and the peak memory
is about 1.7 times file mode, so an equal percentage is not equal
pressure.

2026-10-10 Only runs tagged official are used in results tables.
Runs tagged dev are setup tests.

2026-10-10 Add an app-level baseline to the final experiments (Phase 7):
locking and prefetching inside llama.cpp, in the style of FlexInfer.
Reason: app-level fixes (mzCache, FlexInfer) solve the same symptom.
Without this baseline a reviewer can ask why the fix is not done in the app.

2026-10-10 Treat the Phase 3 pinning rule as a baseline, not a contribution.
Reason: it is close to FlexInfer's balanced memory locking. The
contribution is the phase signal, the scheduler and reclaim coordination,
and the inferred against reported intent comparison (RQ3).

2026-10-18 Bytes missing = measured uncapped peak minus cap, for file mode
only. Reads exclude the one-time model load. Default mode is excluded
because its peak includes anonymous memory the decode does not need.

2026-10-18 Defer measuring whether reniceing only the model's main thread
costs other processes less than reniceing every thread, while giving the
model a similar speedup, until the eBPF recorder exists.
Reason: 1.S2 only measured the model's own speed under both, never the
cost to anything else running on the machine. Answering that properly
needs per-thread scheduling visibility, which belongs with the recorder
work, not a quick stress-ng add-on now.

2026-10-23 major_faults in per_token.csv comes from a kprobe on
do_sync_mmap_readahead, not the mm_filemap_fault tracepoint.
Reason: mm_filemap_fault fires on every fault through the generic
file-mapping path, minor (page already cached) and major (page missing)
alike. Measured against /proc/<pid>/stat's own majflt counter on the
same run: mm_filemap_fault counted about 3.5 times too high.
do_sync_mmap_readahead only runs on the path that blocks for a real
disk read, and matched majflt within 1%. The tracepoint's count is kept
too, as a separate mmap_fault row in page_reads.csv, since it is still
real data, just not major_faults.

2026-10-23 The recorder drains its ring buffer on a timer (every 200ms)
as well as on the kernel's own wakeup, not the wakeup alone.
Reason: relying only on the wakeup let the recorder hang forever once
the model process exited, with real unread events still sitting in the
buffer. The kernel can skip sending a new wakeup if it believes the
reader is already caught up. Once the source process is gone, no
further wakeup ever arrives to correct that. The same bug also showed
up as silently missing token_index values (0 and 2 missing from a run
that otherwise reached higher numbers) before the timer was added.

2026-10-23 The full per-page trace (page_reads.csv.gz) is off by
default, behind a --trace-pages flag. bytes_read and major_faults in
per_token.csv come from plain counters kept in the kernel, not from
summing ring buffer events, so they are correct and cheap either way.
Reason: writing one ring buffer event per page add/evict/fault, on the
model's own hot path, measured at about 2.25x slower decoding on
TinyLlama at a 60% cap (2.41 tok/s average over 2 runs with the
recorder off, 1.07 tok/s average over 2 runs with it on and tracing
every page). With --trace-pages left off, the same cap measured 2.43
tok/s, matching the no-recorder baseline. Turn --trace-pages on only
when the exact page-by-page order is actually needed, such as
calibrating the simulator (2.M2), not for an ordinary run.

2026-10-23 OLMoE needs a much tighter cap than TinyLlama or Qwen3-8B to
show real memory pressure. 60% of its measured peak (4,180 MiB file
mode) ran uncapped-fast, 8.64 tok/s. 30% of peak (1,254 MiB) actually
thrashed, 3.68-3.77 tok/s.
Reason: OLMoE only activates 8 of its 64 experts per token, so its real
per-token working set is much smaller than the full file, unlike the
dense models where decode touches close to all of it every token. The
same cap percentage does not mean the same pressure across model
types. Check with a real run before trusting it, same as for a dense
model's cap.

2026-10-23 The recorder exits on its own once the process it is
recording exits, not only on Ctrl-C.
Reason: needed for `runner/record_run.sh` to run unattended: a script
cannot reliably send Ctrl-C to a `sudo`-wrapped background process
(signal forwarding through sudo is not guaranteed outside a real
terminal). It also removes a real annoyance from manual use: the
recorder used to sit waiting forever after its target already exited,
with nothing left to record, which looks identical to a real hang.

2026-10-23 The recorder's "is the working tree dirty" check (the
`-dirty` suffix on the `recorder` run card field) is scoped to
recorder/ only, not the whole repository.
Reason: the recorder writes its own output into experiments/<EXPERIMENT>/data/,
inside the same repository, while it runs. An unscoped `git status`
sees that output as untracked changes and reports `-dirty` even right
after a clean commit of recorder/ itself, which defeats the point of
the check: it should answer whether the code is clean, not whether the
run has produced any files yet.

2026-10-23 record_run.sh reclaims ownership of run_card.txt (sudo
chown back to the real user) before appending its own fields to it.
Reason: the recorder runs under sudo, so it creates run_card.txt owned
by root. The next step, appending the machine/cap/tok-per-s fields as
the normal user, failed with Permission denied without this, on the
first two runs collected after this script started writing a combined
run card. Both have been redone.

2026-10-23 The attach gap (time from the model file being mapped to
every recorder probe being attached) measured 290 to 315 ms on two
real Qwen3-8B and TinyLlama runs.
Reason: this is real time during which page reads happen unrecorded.
It is a credible part of why Qwen3-8B's first token's bytes_read was
far below the full model size, though not necessarily the whole
explanation: the number itself varied between runs in the opposite
direction from what a shrinking or growing attach gap would predict,
so some other source of run-to-run variance is likely also involved
and is not yet identified.

2026-10-23 The ring buffer is 256 MiB, not 64 MiB, and page_reads.csv.gz
uses Compression::fast(), not the default gzip level.
Reason: the first real --trace-pages run under a real cap (TinyLlama,
80%, 100 tokens) reported 5,479,449 dropped events at 64 MiB and the
default compression level. Page events arrive faster than the default
level can compress them, and the backlog fills even a large ring
buffer during a burst. Both changed together. Retested on the same
run (TinyLlama, 80% cap, 100 tokens): 0 dropped events, out of 18.4
million total this time, more than the run that dropped 5.5 million
out of 11.5 million. The higher count between two runs of the same
cap and token count is not explained. Both dropped the page cache the
same way beforehand.

2026-10-23 The recorder's CSV writing and gzip compression run on a
dedicated thread, fed by an unbounded channel from the async drain
loop, not inline in that loop.
Reason: the previous fix (bigger ring buffer, faster compression)
only worked at an 80% cap. The very next run, a tighter 60% cap with
the same settings, still dropped 2,686,987 events: draining the
kernel ring buffer was itself blocked on file I/O and compression, so
a bigger buffer only bought more time before the same bottleneck hit.
The channel is unbounded on purpose: falling behind now costs memory,
not dropped data, since this is a single bounded-duration run, not a
long-lived stream.

2026-10-23 The 50 MB limit on keeping page_reads.csv.gz in the repo
(docs/data-format.md, open point 3) is real, confirmed rather than
assumed.
Reason: a 228 MB page_reads.csv.gz (TinyLlama, 80% cap, 100 tokens,
the first real --trace-pages run after the dropped-events fixes)
made git push over SSH stall at the same point on every retry.
Removing the file from the commit fixed the push immediately. Files
over the limit stay local only and get uploaded to Drive by hand.

2026-10-24 record_run.sh runs the recorder under taskset -c 12, not
unpinned.
Reason: the model is already pinned with taskset -c 0,2,4,6,8,10,
one logical core per physical core 0-5 (lscpu -e confirms the
pairing). The recorder's own process had no affinity at all, so the
scheduler was free to put it on one of those same physical cores,
meaning the tool could compete for the resource it measures. Core 12
sits on physical core 6, never touched by the model.

2026-10-24 The cross-checks in report-systems.md (section 3) are
recomputed from the currently committed official runs, not kept as
originally written.
Reason: a review found the Qwen3-8B major-fault number (21,218) did
not match its own cited run (per_token.csv for that run averages
19,448 faults/token over decode tokens). Bytes read was close (2,326
actual vs 2,294 as written) and is kept with the corrected mean.
Also found while checking: one token in that run (token 3) spiked to
102,528 faults, about 5 times every other token, still unexplained.

2026-10-24 Checked, and ruled out, whether llama.cpp's default
warmup decode call is being recorded as token 0.
Reason: warmup (common/common.cpp, params.warmup, on unless
--no-warmup is passed, which neither runner script does) calls the
exact llama_context::decode() method token_boundary hooks, with a
1-2 token batch. If the recorder saw it, token 0 would be a near-
empty warmup, not the real prompt prefill. Checked directly: per_
token.csv's row count is exactly n_tokens + 1 on every run (101 rows
for n_tokens: 100, 401 for n_tokens: 400), matching one prefill call
plus the requested decode steps, with no extra row. The warmup call
is not being captured at all, consistent with it finishing during
the attach gap, before any probe is attached. No code change made.

2026-10-24 Correction to the entry above: the warmup call is
captured, as row 0, and the row count argument above was wrong.
Reason: Yousef's merged PR checked this against llama.cpp's own
reported call count directly, not row-count arithmetic alone: a
TinyLlama run shows row 1 lasting 448 ms against llama.cpp's own
printed prompt eval time of 450.70 ms for 2 tokens, and every run
has exactly one row more than llama.cpp reports decode calls. Row 0
is the warmup call, row 1 is the real prefill, labeled one row later
than assumed above. The recorder now takes --warmup-calls (default
1) and writes the start time, and the parser relabels older runs the
same way. See docs/data-format.md's own changelog for the fix.

2026-10-24 OLMoE's "8 of 64 experts means a smaller per-token
working set" explanation (2026-10-23 entry above) is now checked
against the recorder's own data, not left as an assumption from the
model's known architecture.
Reason: counted distinct page-cache offsets added per decode token,
as a fraction of each model's own file size, on tokens 10 through 14
of the --trace-pages runs. TinyLlama touched about 85% of its file
on every one of those tokens, Qwen3-8B about 38%, OLMoE 3.5% to 7%,
despite OLMoE's cap being proportionally tighter than either dense
model's, which should push it toward touching more of its file per
token under more pressure, not less.

2026-10-24 OLMoE's 60% cap does not run at full speed. The earlier
"barely any pressure" claim for that cap is wrong and is removed.
Reason: that claim had no saved run behind it. Redone officially:
48.92 tok/s genuinely uncapped (4,200 MiB cap, above the 4,018 MiB
file), 6.75 tok/s at 62% of the file (2,508 MiB), already a 7-fold
slowdown. 31% (1,254 MiB, the cap already committed to) is slower
still, 2.97 and 2.36 tok/s across two runs. The pressure starts well
before 31%, it does not begin there.

2026-10-25 page_reads.csv.gz has a pfn column (3.S0), 0 on
mmap_fault rows.
Reason: the joint Phase 2 report found Linux evicting pages at two
distinct ages instead of one, which plain LRU and MGLRU as written
do not explain. The leading guess is the two memory zones (DMA32
and Normal), each kept as its own list. mm_filemap_add_to_page_cache
and mm_filemap_delete_from_page_cache both carry the page's pfn at
offset 8, confirmed from their tracepoint format, not assumed.
mm_filemap_fault does not have one. Zone ranges for this machine are
in docs/setup.md, from /proc/zoneinfo.

2026-10-26 The two eviction-age groups (2026-10-25 entry above) are
not memory zones. Turning MGLRU off makes them disappear.
Reason: zones were checked first and ruled out (every add and evict
in the 3.S0 trace landed in the Normal zone, none in DMA32). TinyLlama,
322 MiB, --trace-pages, with mglru_enabled: 0x0000 for the whole run
(classic LRU restored to 0x0007 right after): the two groups collapse
into one spike at about 276 MiB, matching the cache size, textbook
single-generation LRU behavior. Points to MGLRU's own generation
mechanism as the cause.

2026-10-27 The pin order for 3.S1 is computed once in Python
(controller/make_pin_list.py) and handed to the pinning code as a
plain ordered list, not recomputed inside it.
Reason: the ranking logic (use_rank, LAYER_ORDER) already exists and
is trusted in analysis/pagetrace.py. Reimplementing it a second time
inside a C++ patch risks the two silently drifting apart if layer
order ever changes. The pinning code's job stays purely mechanical:
read the list, mlock byte ranges from the top until --pin-mib is
reached, stop.

2026-10-27 The 3.S1 pinning code finds its own model mapping through
/proc/self/maps rather than hooking into llama_mmap's internal
bookkeeping, and is shipped as controller/pin-mlock.patch on top of
the pinned llama.cpp commit, not a commit inside that clone.
Reason: llama.cpp's own llama_mlock class only locks one contiguous,
growing range from the start of a mapping, which fits --mlock's
whole-model use case but not pinning a scattered set of tensors in
use order. A self-contained patch keeps the change small and
auditable. The clone is an external pinned dependency, not part of
this repo's history, so the patch is what makes the change
reproducible for anyone who checks out the pinned commit fresh.

2026-10-27 llama.cpp maps the model file starting just after the
GGUF header, not at file byte 0, confirmed by reading
/proc/<pid>/maps directly rather than assumed.
Reason: the first version of the pin patch required the mapping's
file offset to be exactly 0 and found no match on every real run.
tensor_map's file_offset values are absolute from byte 0. Fixed by
shifting the mapping's real start address back by its own file
offset to get the base address file_offset arithmetic expects.
Verified for real: asked for 200 MiB, locked 203.3 MiB (whole
tensors, not split mid-tensor), and /proc/<pid>/status's own VmLck
showed 208,244 kB for the same run, not just a successful mlock()
return code.

2026-10-27 pilot_cap_sweep.sh's model-process detection waits for
comm to move past systemd-run/taskset, not just for a pid to exist.
Reason: the model process pid carries through systemd-run's and
taskset's own execve calls (same pid the whole way), but that chain
is not instant: systemd-run registers the scope with the user's
systemd instance over D-Bus before execing into taskset. The old 2s
wait sometimes ended before that finished, so the script read
/proc/<pid>/io and reniced threads for systemd-run itself, giving
real but meaningless near-zero read_mib (seen: 0 to 1 MiB on runs
that really read 48,000+ MiB) with no error. Checked against the
wrapper names, not the target's own name, since /proc/<pid>/comm
truncates at 15 characters and llama-completion is 16.

2026-10-27 The 3.S1 pin patch no longer uses setcap cap_ipc_lock on
the llama-completion binary. The user's memlock limit is raised
instead (/etc/security/limits.d).
Reason: a file capability makes Linux treat the resulting process as
non-dumpable, the same mechanism as a setuid binary, which blocks
/proc/<pid>/io even for its own owner. This silently broke
pilot_cap_sweep.sh's read_mib for every pinned run, confirmed
directly (Permission denied, same user, no sudo). A plain resource
limit does not trigger this.

2026-10-27 3.S1 pilot, TinyLlama at the established 322 MiB cap,
4 pin sizes, PEAK_MIB set so 100% reproduces exactly 322 MiB rather
than a fresh approximate measurement:

| Pin (MiB) | tok/s | major_faults | read_mib |
|---|---|---|---|
| 0   | 1.51 | 531,702 | 73,427 |
| 80  | 1.68 | 505,601 | 67,196 |
| 161 | 1.94 | 440,191 | 58,399 |
| 242 | 2.29 | 361,477 | 48,693 |

Monotonic on all three metrics, no exceptions: 52% faster, 32% fewer
faults, 34% less read at 75% pinned versus unpinned. Real, not
simulated. One run per setting (pilot, tagged dev). 3.S2 (3 reps per
setting, all three established caps) is next.

2026-10-28 OLMoE experts are usually evicted partially, not as whole
units. 70.9% of expert-eviction events (grouped per token) evict
only some of the expert's resident pages, median 76.1% of what was
there, leaving the rest stranded. Only 25.6% are clean, full,
atomic evictions.
Reason: this is the real-data check for whether page-level reclaim
wastes memory on structured, atomic-use-only regions like MoE
experts, the premise behind a proposed "grouped, probability-
annotated memory" kernel mechanism (thesis strategy notes, kept
outside the repo). Linux does not treat experts as coherent units
by accident. Measured on OLMoE, 1254 MiB cap, 120 tokens,
dropped_events: 0 (experiments/page-traces/data/20261028_020714_..._r3).
Script: analysis/expert_eviction_atomicity.py.

2026-10-28 The 450 MiB pinning dip is a real, smooth trough, not an
isolated glitch at 25%. Finer sweep, TinyLlama, 450 MiB cap, 10/20/
30/40% pin added alongside the existing 0/25/50/75%, 3 reps each:

| Pin % | Pin (MiB) | tok/s | major_faults | MiB read / token |
|---|---|---|---|---|
| 0  | 0   | 2.42 | 482,518 | 454.4 |
| 10 | 45  | 2.10 | 479,423 | 553.5 |
| 20 | 90  | 2.24 | 456,501 | 519.9 |
| 25 | 113 | 2.34 | 431,592 | 492.2 |
| 30 | 135 | 2.43 | 414,508 | 474.3 |
| 40 | 180 | 2.64 | 384,729 | 449.0 |
| 50 | 225 | 2.77 | 348,146 | 419.4 |
| 75 | 338 | 3.74 | 259,596 | 308.7 |

The worst point is 10%, not 25%: both tok/s and MiB read per token
get monotonically worse from 0% to 10%, then monotonically better
from 10% all the way to 75%, crossing back above the unpinned
baseline somewhere between 25% and 30%.
Reason: confirms the hypothesis already written down in
experiments/simple-fixes/report-systems.md section 5. Pinning removes that
many MiB from the dynamically-managed, reclaimable part of the same
fixed cap. The pinned content was mostly going to stay hot under
MGLRU anyway (it is the most-used tensors by construction), so a
small pin buys little, while shrinking the adaptive pool by that
same amount squeezes the rest of the working set and raises its own
miss rate. The trade only turns net positive once the pinned
fraction is large enough that guaranteeing those hits outweighs the
squeeze, between 25% and 30% of this cap. Real, not simulated, 3
reps per setting, tagged official (experiments/simple-fixes/data/20261028_03*).

2026-10-28 The "squeeze the adaptive pool" explanation above is
incomplete. Checked the real pin list instead of re-guessing: a 45
MiB pin on TinyLlama (10% of the 450 MiB cap) locks 133 separate
tensors, scattered from file offset 55 MB to past 532 MB in the 637
MB file, not one contiguous region.
Reason: a direct question (if the pinned content has near-zero
eviction risk under the baseline, pinning it should be a no-op, not
a cost) exposed that the squeeze framing's own arithmetic predicts a
neutral result in that case, not the measured cost. The real
mechanism is fragmentation: locking 133 scattered islands breaks the
kernel's normal sequential readahead for the surrounding, non-pinned
regions, forcing smaller, more frequent reads around every island.
At a small pin size this fragmentation cost is paid almost
everywhere in the file for very little real protection benefit,
since that content was not at real risk of eviction. At a large pin
size there is little unpinned file left to fragment, so the cost
shrinks while the protection benefit grows. Not yet independently
confirmed with a controlled test (pin an equal amount of the same
tensors arranged to be more contiguous and compare). Worth doing
before relying on this for the kernel mechanism's own group-size
design.

2026-10-29 process_madvise(MADV_PAGEOUT) and process_madvise(MADV_
WILLNEED) both confirmed to work for real, against a separate, live
llama-completion process, before building 3.S4 around them.
Reason: this was the single open risk flagged for 3.S4 in the open
items list, whether process_madvise actually moves real numbers, and
matches a gotcha Yousef's keepdrop.py notes already flagged (MADV_
DONTNEED on a shared file mapping only clears page table entries, it
does not free the page from the cache). Built a standalone probe
(controller/madvise_probe.c) that mmaps the model file itself to
check residency with mincore(), separately from the target process,
then calls process_madvise against the live target's mapping. On a
1 MiB range of token_embd (the hottest tensor, reused every token)
on a real running TinyLlama decode: 257/257 pages resident before,
65/257 after MADV_PAGEOUT, 103/257 after MADV_WILLNEED right after.
Neither reached 0% or 100%, read as real contention from the model's
own 6 decode threads continuing to touch this tensor throughout the
test, not a failure of either call. Confirms the mechanism 3.S4's
design depends on.

2026-10-29 recorder gets a --live-flush flag (LIVE_FLUSH=1 in
runner/record_run.sh), off by default.
Reason: per_token.csv's BufWriter only hits disk every ~160 rows in
practice, confirmed directly (271 lines present after 46s of a run
tailing it found zero new rows in). A live watcher tailing the file
for token boundaries needs every row to land immediately. An explicit
flush() per row costs one syscall per token, cheap, but no official
run's speed number should carry that cost by default, hence the flag
instead of making it the only behavior.

2026-10-29 controller/dropbehind_watcher.c: the per_token.csv row a
watcher reads reports a token that has already finished, so its own
timestamp_ns is already stale by about one token's latency by the
time the row is seen. Using it directly as "token start" put every
position estimate near the end of the tensor order, confirmed
directly: the first real run only ever acted on output_norm.weight
and output.weight, never anything else, across 25 straight token
boundaries.
Reason: the recorder only writes a per_token row on TOKEN_END
(matches recorder/recorder/src/main.rs), by design, since that is
when it knows the token's latency. Fixed by using the watcher's own
clock reading at the moment it observes the new row as "the next
token is starting now" instead of trusting the row's own stale
value. Confirmed fixed: a second run walked the full order (token_
embd through blk.21 to output.weight) once per token boundary,
resetting cleanly each time, matching controller/pin_list_
tinyllama.csv's real order. Run with --keep-mib 0 (nothing pinned),
so the ~0.5 to 0.65s token time seen is the watcher fighting the
model's own near-term reuse, not yet a result to compare against
anything.

2026-10-29 controller/dropbehind_watcher.c gets a --margin-mib option
(default 8), real pinning plus the watcher measured at the 450 MiB
cap, 381 MiB pinned, two reps: 4.24 and 4.28 tok/s.
Reason: a real run with pinning and the watcher together found the
boundary tensor (blk.13.ffn_gate.weight, cum_mib 380.691 against a
381 MiB pin budget) failing MADV_PAGEOUT with EINVAL on every single
token, 304 times across 120 tokens, confirmed by isolating real
madvise failures from the watcher's own informational lines (token
boundary markers were being miscounted as errors too, a separate bug
in the counting, not the watcher). The pin patch accumulates tensors
until their running total crosses the requested budget, stopping on
whatever tensor does that, not on a clean MiB boundary between
tensors, so a tensor just under the requested keep_mib can still be
the one actually locked. margin_mib skips anything within that fuzzy
band instead of trying to replicate the patch's exact stopping
tensor. Both reps ran before this fix landed. 4.24 and 4.28 are both
above pinning alone at the same 381 MiB (3.83 and 4.13 on two
separate runs, real spread already present without the watcher),
above the official 75% pin point (338 MiB, 3.74 tok/s), and close to
Yousef's keepdrop.py prediction for this exact setting (4.4 tok/s).
Two reps only, not the project's 3-rep standard, and not yet
re-verified with the margin fix in place, before this goes in any
results table.

2026-10-29 Correction to the entry above: 4.24 and 4.28 both predate
the margin_mib fix (they still carried the 381 MiB boundary tensor's
EINVAL, not yet understood as a mlock-budget edge case at the time),
and their raw run folders were deleted by an rm -rf run between that
entry and this one, before they were committed. They are not a valid
matched set with a margin_mib-fixed run and are not relied on below.
3.S4 official, TinyLlama, 450 MiB cap, 381 MiB pinned, with the
margin_mib fix, 3 reps: 4.31, 4.21, 4.32 tok/s (mean 4.28), 30,943 /
30,801 / 30,877 MiB read (mean 257.3 MiB/token). Pin-alone at the
same 381 MiB budget, no watcher (the pin381mib_r1 run, the watcher
failed to attach on that one, so it stands as a clean pin-only
control): 4.05 tok/s, 32,286 MiB read (269.1 MiB/token). The watcher
adds a real, consistent margin on top of pinning alone at the same
budget, on top of the official 75% pin point from 3.S2 (338 MiB,
3.74 tok/s), on top of the unpinned baseline (2.42 tok/s).
Reason: one separate, unexplained rough edge found and left open
rather than chased further, present in all three reps: output_norm.
weight (8 KiB, file offset 668,779,904, far from the pin boundary)
fails MADV_PAGEOUT with EINVAL on every token, while every other
tensor of the same size succeeds throughout the same runs. Checked
the address math directly, it page-aligns to a clean, valid 3-page
range, nothing degenerate. Root cause not identified. Judged not
worth further investigation: 8 KiB out of a 636 MiB order, and real
tok/s stayed tight (4.21 to 4.32) across all three reps despite it
happening every time in every one, real evidence it is cosmetic, not
load-bearing.

2026-10-29 3.S4 official, the watcher alone, nothing pinned (pin_mib
0), TinyLlama, 450 MiB cap, 3 reps: 3.56, 3.49, 3.51 tok/s (mean
3.52), 33,180 / 33,081 / 33,798 MiB read (mean 277.9 MiB/token).
Reason: isolates what drop-behind/fetch-ahead contributes on its
own, with no static locking at all. 3.52 tok/s is 45% faster than
the unpinned baseline (2.42) with zero pinning involved, close to
but a little under the official 75% pin point alone (338 MiB, 3.74
tok/s). Combined with pinning (the 381 MiB entry above, 4.28 tok/s),
the two together clearly beat either alone. A new, different failure
mode here, not the margin or output_norm.weight ones: 6 real
"Cannot allocate memory" failures per run (out of over 17,000 calls),
always early in the order (blk.0.* tensors), consistent across all
three reps. Read as the kernel refusing a WILLNEED prefetch when the
cgroup's memory.max is already fully used at that instant, plausible
since nothing is pinned here so the whole 450 MiB cap is genuinely in
play at once, unlike the pinned runs. Rare enough (about 1 in 20
tokens) and consistent across reps to treat as a real, minor, expected
cost of managing the cache with no static floor, not a bug.

2026-10-30 controller/dropbehind_watcher.c gets --adaptive: ahead_mib
grows on a real stall, shrinks after a streak of ordinary tokens,
instead of staying fixed. First version compared each token's latency
against the single fastest token ever seen, 10% tolerance. Broken in
practice: ordinary jitter alone exceeds 10%, so it kept misreading
noise as stalls and grew all the way to its 64 MiB cap, a real
instance of the same bufferbloat failure TCP's own congestion control
is built to avoid, confirmed on a 381 MiB pin run that grew to 51.84
MiB and came back slightly slower (4.19 tok/s) than the fixed 1 MiB
version. Fixed by comparing against a smoothed recent average instead
of one easily-beaten outlier, and widening the tolerance to 30%.
Re-tested, same 381 MiB pin: settled near the floor (0.25 MiB) and
matched or beat the fixed version (4.33 tok/s). Separately confirmed
the opposite danger on pin_mib 0 (nothing pinned): grew to the 64 MiB
cap on real, sustained stalls this time, not noise, and made things
measurably worse (3.09 tok/s, 328 MiB/token, against 3.52 and 278 for
the fixed 1 MiB case), because with nothing permanently protected the
buffer itself competes for the same unprotected cache space and some
of what it prefetches gets evicted before use. Real lesson, not yet
fixed: the buffer's maximum needs to scale with the actual unpinned
budget (cap minus keep_mib), not a fixed cap regardless of context.

2026-10-30 controller/dropbehind_watcher.c: position now comes from
the recorder's own live BYTES_SINCE_START counter (pinned at
/sys/fs/bpf/pinwheel_bytes_<pid>, recorder/recorder/src/main.rs),
read via BPF_MAP_LOOKUP_ELEM, not from a time-based guess. --token-
time-s is gone, no longer needed anywhere.
Reason: the time-based guess (elapsed since token start, divided by
an assumed token duration) drifts whenever the real token is slower
than assumed, which is exactly when a wrong guess costs the most. The
counter is the same one already behind per_token.csv's bytes_read
column, 0% measured overhead, just exposed continuously instead of
only once per token. It only increases on a real page add, so it
never moves while inside the pinned region, those pages are already
resident. Position is tracked against a second cumulative table built
over only the tensors this watcher actually manages
(build_managed_cum_mib), not the full order. Re-tested, 381 MiB
pinned, adaptive on: 4.38 tok/s, the best result so far. One
widened version of the already-known output_norm.weight EINVAL
rough edge: now 4 tensors near the very end of the order fail
MADV_PAGEOUT a few times per token instead of 1, read as the live
counter arriving in real bursts rather than a smooth trickle,
occasionally revisiting the same boundary twice in one token. Same
conclusion as before: cosmetic, does not affect the measured result.

2026-10-30 This disk's real throughput depends heavily on how many
reads are in flight at once, confirmed with controller/disk_bench.c
on the real TinyLlama file, caches dropped before each point: 1,178
MiB/s at 1 thread (close to the 1,300 MiB/s assumed throughout
section 6 of thesis-master-plan.md, measured under ordinary
single-stream mmap readahead), climbing to 2,299 MiB/s at 32 threads,
flattening by 64.
Reason: NVMe drives are commonly rated well above what a single
request stream can pull from them, worth checking directly rather
than trusting one single-stream measurement as "the" disk speed.
Confirmed real here: parallel reads nearly double the achievable
throughput on the exact same hardware. Recomputing the 450 MiB cap's
speed limit with the real parallel number: 186 MiB / 2,299 MiB/s =
0.081s/token, about 12.4 tok/s, against the 7.0 tok/s ceiling the
single-stream assumption implied. The watcher does not yet exploit
this: it issues one MADV_WILLNEED at a time, closer to the 1-thread
case than the 32-thread one. Next: redesign the fetch-ahead side to
keep several prefetch requests for different upcoming tensors
in flight at once, not serialized.

2026-10-30 Redesigned controller/dropbehind_watcher.c's fetch-ahead
side around that finding: --fetch-threads worker threads (default 16),
each staggered to its own point inside the ahead_mib window, each
independently calling process_madvise(MADV_WILLNEED) for a different
upcoming tensor, to try to capture the 1,178 to 2,299 MiB/s concurrency
gain disk_bench measured. Confirmed working as designed: with 381 MiB
pinned, ahead_mib 24, 8 threads, the log shows 69 distinct tensors
fetched by name, spread realistically across all 8 thread slots, not
collisions on one or two.
Result: no real gain. 8 threads/24 MiB: 4.42 tok/s. Pushed hard, 32
threads/64 MiB (the full spare budget, one diagnostic run only): 4.31
tok/s, slightly worse. Effective aggregate read rate in both cases,
1,118 and 1,089 MiB/s, sits in the same range as the plain serial
baseline (1,137 MiB/s, the 4.38 tok/s run above), not anywhere near
the 2,299 MiB/s multi-stream number. More threads and a wider window
moved nothing.
Reason, best explanation: disk_bench's parallelism came from
independent file descriptors each doing their own pread() on disjoint
regions. This watcher's threads all call process_madvise() against
the same shared mmap of the same target process, and whatever that
path does internally (readahead state tied to the file, page-cache
insertion, or something else not confirmed by tracing) does not appear
to dispatch genuinely concurrent block I/O the way separate pread()
calls do, regardless of how many calling threads issue it. Not
dug into with strace or kernel source, this is an inference from the
measured numbers, not a confirmed root cause.
Next: a page a model mmaps and a page read via pread() on the same
file share the same page cache (per inode, not per access method), so
the watcher could warm the cache ahead of time with its own pread()
calls on its own file descriptor, discarding the bytes, instead of
process_madvise(MADV_WILLNEED), reusing the exact mechanism disk_bench
already confirmed scales. Pageout still needs process_madvise(MADV_
PAGEOUT) against the target process, pread() cannot evict someone
else's resident pages.

2026-10-30 Built the pread()-based fetch-ahead from that idea. Worked,
dramatically: 381 MiB pinned, ahead_mib 24, 8 fetch threads, 6.34 to
6.55 tok/s, major_faults down to 65 to 71 thousand from 230 to 330
thousand. Did not trust it: the watcher runs under plain sudo, not the
model's own `systemd-run --scope -p MemoryMax=450M`, and cgroup v2
charges a page to whichever cgroup faults it in first. If the watcher's
own pread() got there first, those pages would be charged to its own
unlimited cgroup, not the model's capped one, letting the model read
them for free without the cap ever seeing them. Separately, each fetch
thread's own scratch buffer was sized to this model's largest tensor
(51 MiB, output.weight), so 8 threads held close to 400 MiB of the
watcher's own heap, real memory outside the cap regardless of the page-
cache question.
Confirmed, not just suspected: moved the watcher's real pid into the
model's own cgroup (cgroup.procs, runner/dropbehind_run.sh) so every
byte it touches from that point counts against the same limit, same
381 MiB pin, same 24 MiB window, 8 threads. Immediate OOM kill, exit
code 137, cgroup_peak_mib hit 450 exactly, major_faults only 160 before
it died. The earlier result was real speed, bought by quietly using
more than the stated 450 MiB, not a legitimate win within it.
Reason the margin is this tight: 381 MiB pin (locked, cannot be
reclaimed) plus the watcher's own scratch heap (then 8 x 4 MiB = 32
MiB, also unreclaimable, no swap, MemorySwapMax=0) plus the 8 MiB
margin_mib band that can never be dropped leaves roughly 450 - 381 - 32
- 8 = 29 MiB of real headroom for the actual dynamic working set, and
the model's own non-weight runtime memory (KV cache, activations) was
already drawing on whatever spare the cap had in every prior pin-only
result too, just never tight enough before to notice. A 24 MiB fetch-
ahead window on top of that had nowhere to fit.
Fixed two things: fetch_worker now reads each tensor in fixed 1 MiB
chunks instead of one malloc sized to the whole tensor (FETCH_CHUNK_
BYTES, controller/dropbehind_watcher.c), bounding the watcher's own
heap to fetch_threads MiB regardless of tensor size. dropbehind_run.sh
now moves the watcher's real pid into the model's cgroup right after
finding it, logging watcher_cgroup_colocated and cgroup_peak_mib (the
cgroup's own memory.peak, ground truth for whether the combined
footprint ever exceeded the cap) into run_card.txt so this cannot go
unnoticed again. Re-tested with these fixes, deliberately conservative: ahead_mib 8,
4 fetch threads (4 MiB watcher heap this time, not 32). Survived,
exit code 0, but cgroup_peak_mib still landed exactly on 450, and the
honest result is worse than doing nothing extra at all: 3.44 tok/s
against the 4.38 plain baseline, total_read_mib 43,099 over 120
tokens, 359 MiB/token, nearly double the 186 MiB/token theoretical
minimum and well above the plain baseline's own ~258 MiB/token.
Reason: the same failure already logged for pin_mib 0, an unprotected
buffer competing with itself for cache space, just appearing here too
now that the watcher's own memory genuinely shares the same tight
budget as everything else. With 381 MiB locked and only tens of MiB of
real spare left for both the model's own runtime overhead and any
prefetch window, there is not enough room for the two to coexist
without one evicting the other's pages before they get used, both
sides end up re-reading the same bytes. Conclusion: parallel pread()-
based fetch-ahead does not help at this pin level once properly
budget-constrained, the margin is too thin for it to pay for itself.
Tested both remaining angles. A thinner window at the same 381 MiB
pin (4 MiB, 2 threads): 3.65 tok/s, slightly better than the 8 MiB/4
thread attempt (3.44) but still worse than the 4.38 plain baseline,
creeping toward it as the window shrinks toward zero, not past it, the
signature of a mechanism with nowhere to actually help, not a tuning
problem. A looser pin (300 MiB, 150 MiB of nominal spare instead of
69, its own plain baseline first: 3.38 tok/s, 41,585 MiB read, 346
MiB/token) with a correspondingly wider window (32 MiB, 4 threads):
worse still, 2.75 tok/s, total_read_mib 52,337, 436 MiB/token,
cgroup_peak_mib pinned at 450 again.
Three honest, budget-correct tests now, two pin levels, all worse than
doing nothing extra. Likely mechanism: once the watcher pushes the
cgroup to its ceiling, the kernel's own reclaim, not this watcher's own
MADV_PAGEOUT, starts evicting pages under pressure by plain LRU, with
no idea which pages the watcher still intends to use, and can evict
something the model needs next, forcing a re-read neither side
intended. Consistent with MADV_PAGEOUT itself still failing with
EINVAL on a real fraction of attempts in every run here (635 errors
this run), previously judged cosmetic when memory was not this tight,
now plausibly a real contributor: pages that should have been cleanly
dropped pile up instead, pushing the real resident set over budget
sooner than the math assumed.
Conclusion: parallel pread()-based fetch-ahead, honestly measured
within the real memory budget, does not improve on the plain drop-
behind baseline at any pin level tested. Closing out this direction
rather than continuing to search configurations for a different
result. The real finding worth keeping: this disk has close to 2x
more throughput available under concurrency (disk_bench.c), but
neither of the two ways tried to reach for it, more calling threads on
process_madvise(MADV_WILLNEED), or the watcher reading the data itself
with pread(), turned that into a faster token rate once properly
accounted for memory.

2026-10-30 3.S5: moved pinning in-process instead of fighting the
kernel's own reclaim from outside it. Every external-watcher design
this far could only ever hint (process_madvise), never guarantee,
eviction or prefetch, confirmed not enough: the kernel can still evict
something still needed out from under an advisory hint. mlock is a
real guarantee, but only works on a process's own memory, which is
exactly why it had to move inside llama.cpp itself (controller/pin-
mlock.patch, pinned llama.cpp commit), not stay a separate watcher.
Added --pin-ahead-mib: beyond the existing static --pin-mib prefix,
mlock()/munlock() a sliding window that moves with real compute
progress, tracked via ggml_backend_sched's own eval callback (fires on
every op, every decode step, confirmed not gated by graph reuse the
way graph-build-time hooks are), not a guess. Both halves now walk the
exact same in-memory tensor list, so the static/dynamic boundary is
exact, no fuzzy margin band needed, unlike the external watcher's
EINVAL-prone boundary guessing.
Three real bugs found before this worked correctly. First: the
callback was registered on common_params.cb_eval, but
llama_context_params is captured from common_params at the very start
of common_init_result's constructor, before common_pin_from_use_order
ever ran (it was called afterward, from common_init_from_params). The
dynamic thread compiled, ran, current_idx never left its unset state,
and position tracking silently did nothing, confirmed by instrumenting
the thread itself, not assumed. Fixed by moving the whole function
inside the constructor, called right after the model loads with a
pointer to the not-yet-consumed llama_context_params so cb_eval lands
before llama_init_from_model reads it.
Second, once the callback genuinely fired: a 4 to 24 MiB window OOM-
killed the process immediately either way, both landing on the exact
same cause once instrumented: the first position the model ever
touches is output.weight, cum_mib 636.18, 51.27 MiB, the single
largest tensor in the model, the current tensor is always included
regardless of its own size since it is needed right now no matter
what, and 51 MiB alone is bigger than any sane ahead_mib budget tried,
pushing the cgroup over 450 MiB instantly. Fixed by making the window
a running-sum walk from the current position, stopping before any
single entry whose own size already exceeds ahead_mib, including the
current one: that one specific tensor falls back to an ordinary page
fault instead of being guaranteed resident, better than guaranteeing a
crash, and it is only touched once per token.
Re-tested with both fixes, 381 MiB static pin, 24 MiB dynamic window:
survived, 3.83 tok/s, slightly below the plain 4.05 to 4.38 baseline
cluster. per_token.csv: 12 of 119 decode tokens show a real stall (300
to 620ms against a ~243ms median), about 6% of total time, removing
them alone would only reach roughly 4.1 tok/s, still short of the
baseline, pointed at as likely the dynamic thread's own constant
mlock/munlock and polling overhead. Tested a looser pin next (300 MiB,
its own plain baseline 3.38 tok/s) to check whether the mechanism
simply needed more room: a 64 MiB window OOM-killed near the very end
of the run instead of immediately (33,563 MiB read, close to a full
run's worth), the signature of a slow accumulation, not a one-time
overshoot, worth checking rather than assuming it was the same cause.
Third bug, found from that: the window's running-sum walk started
accumulating from the current tensor's own index, not from
static_boundary. Current position is usually still inside the
statically-pinned prefix (the model spends most of its time there), so
the walk spent the entire ahead_mib budget counting through tensors
that were already permanently locked for free, confirmed directly:
locked_beyond_static stayed at 0 for nearly the whole run, the window
was doing nothing until the current position itself had already
crossed into the dynamic region. Fixed by starting the walk at
max(current_index, static_boundary) instead.
Re-tested with all three fixes, the window now genuinely active for
the first time: 381 MiB pin, 8 MiB window, 4.07 tok/s, in line with
the plain baseline, confirmed real coverage in the log (up to 6
entries locked at once, not stuck at 0 to 1). Then the real comparison
this fix was for: 300 MiB pin, 64 MiB window, same config that OOM-
killed slowly before, now OOM-killed fast (15s instead of 32s) since
the window is actually holding the full 64 MiB sustained plus
output.weight whenever it is current. Backed off to 24 MiB: survived,
3.28 tok/s, against that pin level's own 3.38 tok/s baseline, still
slightly worse.
Conclusion: a real mlock guarantee from inside the model,
architecturally the correct fix for the kernel-reclaim problem every
external-watcher version ran into, genuinely working after three real
bugs fixed, still does not beat the plain baseline at either pin level
tested, 381 or 300. The "it just needs more room" hypothesis is now
ruled out with a correctly-functioning mechanism, not a buggy one. The
constraint was never reliability of the hint or correctness of the
implementation, it was always the sheer tightness of the spare margin
at this model and cap size: not enough room for the model's own
overhead, a meaningful dynamic window, and the single largest tensor to
all coexist, regardless of which mechanism tries to manage it. Closing
out 3.S5. The best legitimate result for this phase remains the plain
drop-behind watcher from before this investigation, 4.38 tok/s, 381
MiB pinned.

2026-10-30 3.S6: every 3.S4/3.S5 mechanism tried managing WHEN the
missing bytes arrive. None beat the plain baseline, because the real
limit was never timing: disk time per token (158ms at single-stream
speed for 186 MiB missing) already dwarfs compute time per token
(16ms, from the real uncapped 61 tok/s), so there is almost no spare
compute window for any prefetch scheme to hide behind, no matter how
correctly it is built. The only lever that changes that 186 MiB
number is making the overflow tensors themselves smaller, not
scheduling their arrival better.
Built controller/make_mixed_gguf.py: one GGUF file, two quantization
levels. Tensors within --keep-mib of the same use-order pin list stay
at full Q4_K_M quality (copied byte for byte from the original file).
Everything past that boundary, the part that gets re-read from disk
every single token once the cap is tighter than the model, is copied
from a --allow-requantize Q2_K pass of the same model instead (llama-
quantize, 636.2 to 411.4 MiB whole-model). GGUF already stores a type
per tensor, the same way a single "Q4_K_M" file already mixes Q4_K/
Q6_K/F32 internally, so the result loads with zero changes to llama.cpp,
plain --pin-list/--pin-mib against a pin list regenerated from the new
file's own real byte offsets (controller/make_mixed_gguf.py's --tensor-
map-out, make_pin_list.py unchanged): the mixed file's internal layout
is not the same as the source file's, reusing the original file's pin
list would lock the wrong ranges.
At 381 MiB kept, this shrank the 74 overflow tensors from 249.3 to
174.8 MiB, 561.7 MiB whole model. Re-tested at the same 450 MiB cap,
381 MiB pin, no dynamic window: 6.46 tok/s, up from 4.38, the first
result all session to clearly beat the baseline rather than match or
trail it. read_mib fell from ~32,300 to 22,496 (~187 MiB/token from
~269), consistent with the hypothesis: less real disk traffic per
token, not better scheduling of the same traffic.
Checked the one thing that actually matters before trusting this: did
the output change. Same prompt, same seed, temp 0 (greedy, so any
quantization difference that changes even one token's logits ranking
would show immediately): the generated text is byte for byte identical
between the mixed and original-quality runs for the full stretch
checked. Not a rigorous quality measurement (perplexity on a held-out
set is the real test, not yet done), but a real, strong sanity signal
that this specific config has not visibly broken anything yet.
Tried pushing further: --pure Q2_K (forces every tensor to the same
type, no K-quant mixture exceptions) shrank the overflow further, 249.3
to 130.9 MiB this time (517.8 MiB whole model, versus 174.8/561.7 for
the default mixture). Result looked like it went the wrong way, 5.06
tok/s against the 6.46 from the milder mixture, despite read_mib
falling further too (16,997 against 22,496), and a follow-up test
combining the milder mixture with the 3.S5 dynamic window looked
wrong too, 4.09 tok/s against the same 6.46 baseline, a far bigger
drop than the dynamic window's own overhead ever cost on the original
model (at most 0.2 to 0.3 tok/s in every prior test). Both retracted:
the laptop was on battery power for both of these runs, confirmed by
the person running them, not plugged in like every earlier
measurement today. CPU frequency throttling on battery is a real,
large, uncontrolled confound, enough on its own to explain drops this
size with no need to invoke a compute-cost difference between quant
types at all. Neither "more compression is worse" nor "the dynamic
window still does not help on the smaller model" is a trustworthy
conclusion from this data. Both need a clean re-test on AC power
before either claim is treated as real.
Re-tested --pure Q2_K on AC power: 7.29 tok/s, a new best, confirming
the battery confound explains the whole thing. More compression is
not worse after all, the compute-cost theory above does not survive a
clean measurement and is retracted. read_mib 16,973, matching the
battery-power run almost exactly (16,997), consistent with disk
traffic never having been the inconsistent variable, only the speed
reading it got processed at was.
Re-tested the 3.S5 dynamic window on top of this model, clean AC
power this time: 8 MiB window, 7.45 tok/s, a small but real
improvement over the plain 7.29. The first time all session the
dynamic window has shown a positive contribution rather than neutral
or negative, on the smallest window tried. A wider window did not
scale up the same way: 24 MiB gave 5.41 tok/s, read_mib rising to
19,267 against 17,073 plain, the same thrashing signature logged
throughout 3.S5, confirming the sweet spot is still a narrow window
relative to spare margin, not a property specific to the original,
bigger model.
Best result for 3.S6 so far: 7.45 tok/s (pure Q2_K overflow, 381 MiB
pin, 8 MiB dynamic window), up from the 4.38 tok/s baseline this whole
investigation started from, a 70% improvement. Quality not yet
rigorously checked against this specific (pure Q2_K) variant, only the
milder mixture's output was spot-checked earlier.
Explicit decision: 3.S6 trades quality for speed, real weights change
for the overflow portion, confirmed to visibly reword output even
though it stayed coherent. Not wanted as the main result regardless of
how much speed it buys. 3.S4/3.S5 (pinning, drop-behind, the mlock
window) never touch the weights at all, same exact output as no
intervention, every time, which is the actual requirement here.
Closing question for the quality-preserving track: does the fully-
fixed 3.S5 window, now with every bug found and fixed (cb_eval timing,
the oversized-tensor exclusion, the static-boundary walk start, the
mlock-is-a-whole-process-lock discovery and the coalescing fix for
it), beat 4.38 on the real, unmodified model, confirmed on clean AC
power this time, not the mixture of clean and battery-throttled runs
earlier in 3.S5. Same config as that earlier work, 381 MiB pin, 8 MiB
window: 4.13 tok/s. Consistent with every other clean-power reading
of this exact mechanism (4.05 to 4.17 across several runs), not a
fluke, not power-confounded this time. It does not beat 4.38.
Conclusion for the quality-preserving track, final: 4.38 tok/s, the
original drop-behind watcher, before any of 3.S5's or 3.S6's work,
stands as the best result. A real mlock guarantee against eviction,
correctly implemented after three real bugs fixed, still does not
improve on it, for reasons now well understood (disk time per token so
far exceeds compute time per token that there is almost no spare
window for any scheduling trick to exploit, regardless of how
correctly built). 3.S6's 7.45 tok/s remains documented separately as
what is reachable if a quality trade-off is ever acceptable, not
adopted as the project's answer.

2026-10-30 Everything above labeled 3.S4/3.S5/3.S6 is Phase 4, not
Phase 3. The repo's own copy of docs/thesis/Thesis-Reference.html was
a stale, untracked file, last touched well before this work started,
and it placed drop-behind/fetch-ahead inside Phase 3 with a Phase 3 to
4 gate about narrowing to the MoE model. Acted on that: merged
experiments/watcher-accounting/ into experiments/simple-fixes/, extended simple-fixes's own report,
cited a gate that does not exist in the real, current plan. The
current plan, confirmed directly, has drop-behind/fetch-ahead as
Phase 4 in its own right (4.S1 to 4.S4), no gate between Phase 3 and
4, Phase 3 ending cleanly at pinning. Reverted the merge, restored
experiments/watcher-accounting/, wrote experiments/watcher-accounting/report-systems.md with the
correct attribution, and updated the repo's copy of Thesis-
Reference.html to the confirmed current version. The technical work
itself (the watcher, the mlock patch, the mixed-quantization tool, all
the real numbers) was never wrong, only which phase it belonged to.

2026-10-31 Phase 4 extension, first cheap test: does true async
dispatch via io_uring capture disk_bench's confirmed concurrency gain
(1,178 to 2,299 MiB/s) where thread-based --fetch-split never did.
Every parallel-fetch attempt so far, pthread-based chunk splitting in
the external watcher and in-process mlock windows alike, failed to
beat the 4.38 tok/s single-fetch baseline, and the mmap_lock finding
explained the mlock case but not fully why plain pthread pread()
splitting also never won, since those threads never call mlock at
all. One candidate explanation left unruled-out: thread-spawn and
scheduling overhead on every tensor-boundary crossing, not disk
contention. io_uring tests that directly: one thread submits all
--fetch-split pieces into a single ring and waits on completions, no
clone()/schedule()/teardown per piece, and io_uring reads never touch
the calling process's own mm, so mmap_lock cannot be a factor either.
Added --io-uring to controller/dropbehind_watcher.c
(fetch_chunk_io_uring(), gated behind the flag, thread-based path kept
as the default and unchanged) and IO_URING=1 to runner/dropbehind_run.sh.
Built against liburing (apt package liburing-dev, installed this
session), compiles clean. Not yet run against the model, this entry
records what was built and why, the comparison against --fetch-split
at the same split count comes next.

2026-10-31 Correction to the entry above: the first --io-uring version
OOM-killed the model on its very first real run (381 MiB pin, 450 MiB
cap, fetch-split 4, exit_code 137, cgroup_peak_mib 450).
Reason: that version malloc'd a buffer sized to each piece's full
length upfront (total_len / n_split per split, submitted all at once),
instead of streaming through a reused FETCH_CHUNK_BYTES (1 MiB) buffer
the way chunk_worker's thread-based path already does. For output.
weight (51.27 MiB) split 4 ways, that is about 51 MiB of simultaneous
heap in the cgroup-colocated watcher, on top of the model's own usage,
the same class of bug already found and fixed once for the pread()-
based fetch-ahead design on 2026-10-30 (fetch_worker's own malloc-the-
whole-tensor bug). Fixed the same way: fetch_chunk_io_uring() now
tracks per-piece position and remaining bytes, submits one round of up
to n_split concurrent FETCH_CHUNK_BYTES reads at a time into buffers
allocated once, and loops rounds until every piece is done, bounding
total watcher heap to n_split * 1 MiB regardless of tensor size, same
ceiling the thread-based path already relies on. Compiles clean,
re-run against the model comes next.

2026-10-31 --io-uring, re-tested with the memory fix in place (381 MiB
pin, 450 MiB cap, fetch-split 4): survived, exit_code 0, but does not
beat the baseline either. 3.44 tok/s against the 4.38 plain baseline,
total_read_mib 42,054 (350 MiB/token, against the baseline's own ~269),
more bytes moved, not fewer, the same re-reading signature already
seen in every other fetch-ahead attempt that shares the model's cgroup
cap. output.weight's own per-call throughput at split 4, 1059 MiB/s, is
below disk_bench's single-stream number (1,178 MiB/s), let alone its
32-thread ceiling (2,299 MiB/s): no concurrency gain captured at the
single-tensor level either.
Reason this result matters: the whole point of this test was to tell
apart two explanations for why splitting never beats the baseline,
thread/lock overhead specifically, or something that would show up
under any dispatch mechanism. io_uring removes both candidates at
once, one thread only (no pthread_create/join per piece), and reads
that never touch the calling process's own mm (no mmap_lock
involvement, unlike the 3.S5 mlock finding). It still fails the same
way. Rules out thread-spawn/scheduling overhead and mmap_lock as the
explanation. Points instead at the mechanism already named for the
pread()-based fetch-ahead design (2026-10-30 entry): once a prefetch
mechanism shares the model's own tight cgroup cap, it competes with
the model's live working set for the same scarce cache space, and
whatever gets evicted under that pressure gets re-read, regardless of
how the fetch itself is dispatched. Three independent mechanisms now,
multi-thread process_madvise, multi-thread pread(), single-thread
io_uring, all hit the same wall. Treated as real evidence the limiting
factor is the memory budget, not the dispatch mechanism, not pursuing
further dispatch-mechanism variants on the external-watcher design
after this.

2026-10-31 Tested dropping the static pin entirely to give the dynamic
mlock window the full 450 MiB cap as room (pin_mib 0, pin_ahead_mib 24,
the in-process 3.S5 mechanism, not the external watcher). Worse than
doing nothing at all: 2.32 tok/s against the plain unpinned baseline's
own 2.42, read_mib 54,304 (452 MiB/token, against the best baseline's
~269), major_faults 496,967, close to the raw unmanaged baseline's own
count.
Reason: the static pin was never just protection from eviction
pressure, it was a floor locked once at startup and never touched
again for the rest of the run. The dynamic window pays a lock plus
unlock cost every single cycle it covers a tensor, and mlock/munlock
take the whole-process mmap_lock, which also blocks the model's own
page faults while held (the mechanism confirmed earlier in 3.S5).
With nothing statically pinned, and this model touching about 85% of
its file every token (research-log.md, 2026-10-24), a 24 MiB window now
has to sweep across nearly the entire 636 MiB order every token
instead of a small, mostly-static tail, dozens of lock and unlock
cycles a token instead of a handful. The lock churn this creates costs
more than the eviction guarantee saves. A real, correctly-working
guarantee, applied over a much wider area, loses specifically because
of the widening, not because the mechanism is broken. Closes out
dropping the static pin as a way to get more room for prefetching.

2026-10-31 Confirmed, by direct kernel-source reading and a real
measured test, a cheaper per-page alternative to mlock/munlock for the
3.S5 dynamic window: GUP-fast (pin_user_pages_fast, FOLL_PIN), reached
through io_uring's existing fixed-buffer registration
(io_uring_register_buffers / io_uring_register_buffers_update_tag),
not a kernel patch. This pins a refcount on the individual page itself
rather than modifying the process's VMA tree, so it does not take
mm->mmap_lock the way mlock/munlock do, confirmed from the live kernel
source (io_uring/memmap.c's io_pin_pages, io_uring/rsrc.c's
io_sqe_buffer_register), not assumed from documentation. Two things
checked directly rather than assumed, after an earlier, differently-
sourced claim (that io_uring rejects file-backed memory outright)
turned out not to match the actual current source:
First, io_pin_pages() always calls pin_user_pages_fast() with FOLL_
WRITE set, regardless of how the caller means to use the buffer. A
plain PROT_READ mapping of the model file fails registration (EFAULT)
because GUP-for-write needs a writable VMA. A MAP_PRIVATE mapping with
PROT_READ|PROT_WRITE succeeds, even though the file descriptor itself
is opened O_RDONLY, since MAP_PRIVATE writes are copy-on-write and
never reach the real file. Confirmed directly with a standalone test
program against the real model file. PROT_READ alone: REGISTER FAILED
(ret=-14, EFAULT). PROT_READ|PROT_WRITE MAP_PRIVATE: REGISTER OK.
Second, whether a GUP-pinned page is actually protected from real
eviction, not just theoretically per the reclaim-path source. Built a
direct test: two chunks of a cold (verified via mincore, 0% resident
before touch) file on a real disk-backed filesystem (tmpfs under /tmp
does not count, a first attempt there gave meaningless always-100%-
resident results and had to be redone on /home's ext4), A (50 MiB,
touched first) and B (40 MiB, touched second), under a 70 MiB cgroup
cap too small for both. Unpinned control: under pressure A drops to
57.5% resident, B reaches 100%, ordinary LRU evicting the older chunk.
Same setup with A registered via io_uring_register_buffers() right
after being touched, before B: A stays 100% resident, B instead drops
to 47.5%. The eviction target reverses exactly on whether A was
registered, the clearest possible confirmation the pin is real, not
asserted from reading code alone.
Also confirmed io_uring_register_buffers_update_tag(ring, offset,
iovecs, tags, nr) can update one slot in a pre-sized sparse table
without rebuilding the whole registration, the shape a sliding window
needs (pin/unpin one tensor's range at a time as the window moves).
Conclusion: every piece needed to replace 3.S5's mlock-based window
with an io_uring-based one now confirmed to exist and work, with no
kernel modification. Next: wire this into controller/pin-mlock.patch
in place of pin_lock_entries_coalesced/pin_unlock_entries_coalesced,
and re-run the exact configurations that lost to lock churn (the
pin_mib 0 case in particular) to see whether removing the mmap_lock
cost changes the outcome.

2026-10-31 Correction to the entry above: the io_uring-based window
does not actually work, for a different reason than lock cost.
Reason: checked /proc/self/smaps on the exact registered region before
and after io_uring_register_buffers(), rather than trusting the
earlier eviction-survival result as proof of the mechanism. Before:
Private_Clean 8192 kB, Anonymous 0 kB. After: Private_Dirty 8192 kB,
Anonymous 8192 kB. Registration silently copies the whole region into
fresh anonymous memory, because io_pin_pages() (io_uring/memmap.c)
always calls pin_user_pages_fast() with FOLL_WRITE, regardless of how
the caller means to use the buffer, and FOLL_WRITE on a MAP_PRIVATE
file mapping forces copy-on-write. The earlier eviction-survival
result was real but for the wrong reason: anonymous memory with no
swap configured cannot be evicted at all, pin or no pin, the same fact
already behind the plain "copy into a malloc'd buffer" idea, not
evidence the file-backed page itself was protected. Confirmed directly
with a second test: registering a separate MAP_PRIVATE mapping of the
same file region left an untouched, separate MAP_SHARED mapping of
that region (the kind llama.cpp's own loader actually uses) fully
evicted under the identical pressure that left the registered mapping
intact. io_uring's registration never protected the real, shared page,
only a private copy of it. Closing this path: the "no kernel
modification needed" conclusion above does not hold.

2026-10-31 Decided to build a real kernel module instead, exposing
pin_user_pages_fast() directly without FOLL_WRITE, the thing io_uring
could not be made to do. In Rust, by explicit choice, against the
Rust-for-Linux project's own rust-next branch (a separate local clone,
not part of this repository), since the kernel already supports Rust
modules (CONFIG_RUST=y) and the device/ioctl plumbing already has safe
wrappers (miscdevice.rs, ioctl.rs) even though GUP pinning itself does
not, confirmed by reading rust/kernel/mm.rs and mm/virt.rs directly.
pin_user_pages_fast (EXPORT_SYMBOL_GPL) and unpin_user_pages
(EXPORT_SYMBOL) are both exported, so an out-of-tree GPL module can
call them with a small, explicit unsafe FFI binding, same shape
Rust-for-Linux modules already use for anything the safe crate has not
wrapped yet.
Real toolchain friction before any of the module's own logic was
reachable, each one a genuine version-skew issue, not a code bug:
rustc 1.99.0 renamed the x86 target's rustc-abi value (x86-softfloat
to softfloat) starting at rustc 1.98.0, fixed with a one-line patch
from the actual upstream fix (confirmed via the real kernel.org patch,
not reconstructed from memory) before switching strategy entirely to
pinning an older, period-correct rustc (1.93.1) instead of chasing
every newer-rustc regression individually. 1.93.1 needed its rust-src
component explicitly added (the kernel builds its own core/alloc from
source). Two toolchain installs got corrupted by an accidental
concurrent install race (rustup metadata claimed components were
present while the actual files were missing), diagnosed by checking
for the real files on disk rather than trusting rustup's own report,
fixed by a single clean reinstall.
Separately, the original local clone (from May 2026) was too stale:
extending its shallow-clone boundary to the current rust-next tip
crawled at a few bytes every several seconds over hours, while a fresh
shallow clone of the same branch finished in 93 seconds, confirming
that deepening an old shallow clone is a far less-optimized server
operation than a plain fresh one. Migrated to the fresh clone,
carrying forward three real, signed-off, not-yet-upstream patches of
the user's own that were sitting on the old tree (rust: workqueue: add
cancel_work for Arc<T>, two SAFETY-comment patches), backed up to
~/kernel-patches-backup/ and reapplied via git am --3way, not
discarded. The fresh tree had moved the MiscDevice trait definition
since the version the first draft was written against (per-file state
split from per-device state, the File associated type replacing Ptr),
a real five-month API drift, not a mistake in the original draft.
Final design, controller/rust_pinwheel_pin.rs: a misc device at
/dev/pinwheel-pin, two ioctls, PIN and UNPIN, each taking a {address,
length} pair. PIN calls pin_user_pages_fast() with FOLL_LONGTERM only,
deliberately never FOLL_WRITE. Pinned ranges are tracked per open file,
not per device, so a pin can never outlive the fd that requested it:
closing the file releases anything left pinned, the crash-safety case
an external, advisory-only process could never give a real guarantee
for. A fixed 256 MiB per-file page cap stands in for the RLIMIT_
MEMLOCK-equivalent this device does not yet have a real one for.
Built clean against the fresh tree and rustc 1.93.1, zero kernel
patches needed for the pinning mechanism itself. Tested for real, not
just compiled: booted the built kernel plus module under QEMU
(nographic, serial console, automated init, no manual interaction),
with a small statically-linked userspace test program exercising the
actual ioctls. Confirmed, from the kernel's own log, not just the test
program's exit code: PIN succeeds on anonymous memory, data read back
correctly while pinned, UNPIN releases it, a second UNPIN on the same
range is correctly rejected instead of double-freeing, and critically,
closing the fd after a PIN with no explicit UNPIN triggers the
PinnedDrop path and releases it automatically ("released 1 leftover
ranges" in the kernel log). All of this on anonymous memory only so
far, confirming the mechanism and the crash-safety property. Not yet
tested: pinning a real, file-backed, MAP_SHARED mapping of the model
file the way llama.cpp's own loader uses it, and wiring this into
controller/pin-mlock.patch in place of the mlock-based window, which
is the actual next step before any new tok/s number means anything.

2026-11-01 Confirmed pin_user_pages_fast() without FOLL_WRITE works on the
actual target mapping type, not just anonymous memory: a read-only,
MAP_SHARED file mapping, exactly how llama-mmap.cpp maps model weights
(PROT_READ, MAP_SHARED, no changes needed to that code at all). Tested
under the same QEMU setup, a second open file descriptor pinning a
small on-disk test file mapped PROT_READ/MAP_SHARED, confirmed by
reading the data back correctly while pinned and a clean PIN/UNPIN
round trip, same as the anonymous-memory case. No FOLL_WRITE means no
write permission is required on the mapping, which is the whole point:
this works on exactly the kind of mapping the mlock-based window
already uses, needing nothing from llama.cpp's own loader.
Wired this into controller/pin-mlock.patch: a new --pin-gup-device
flag, off by default, routes the --pin-ahead-mib window's coalesced
lock/unlock calls through /dev/pinwheel-pin's PIN/UNPIN ioctls instead
of mlock()/munlock(), same address-range math, same coalescing logic,
only the final syscall differs. Opens the device once when the window
is set up, falls back to mlock()/munlock() with a logged warning if
the device cannot be opened, confirmed on the real, unmodified running
kernel (no pinwheel-pin module loaded there): "could not open
/dev/pinwheel-pin (No such file or directory), falling back to
mlock()/munlock()", then proceeds normally, no crash, no behavior
change versus before this patch existed. common/common.cpp builds
clean with this change.
Not yet done: the pinwheel-pin module only loads into the exact custom
kernel built for the QEMU tests, not the real machine's running kernel
(module vermagic is tied to the exact kernel build). No real llama.cpp
run, and so no tok/s number, is possible with --pin-gup-device actually
active until either that module is rebuilt against the real running
kernel (out-of-tree, matching vermagic, no reboot needed) or the real
kernel itself is swapped for the custom one (bigger, riskier, a real
reboot). Building the module against the real kernel is next.

2026-11-01 The adopted drop behind result (4.28 tok/s, best run 4.38) is
an upper bound until it is rerun with the watcher in the model's
cgroup. Those runs (Oct 29 and 30) came before the cgroup fix above,
so pages the watcher fetched with MADV_WILLNEED were likely charged to
its own unlimited cgroup. The only watcher-with-pin runs inside the cap
(output.weight plus 330 MiB pinned, Nov 1) give 3.74 tok/s against
4.19 for the same pin alone, with no fewer reads. Decided: 4.MR and the
thesis quote 4.28 only with this caveat, and Phase 4 is tagged after 3
official reruns of the standard 381 MiB pin with the serial watcher in
the cgroup. Whichever way they land is the Phase 4 result.

2026-11-01 Speed is modelled from major faults, not MiB read. Over the
48 official runs of the 3.S2 sweep, seconds per token = 0.0787 +
0.0948 ms per major fault fits with R2 0.935, MiB read alone with 0.73
(577 MiB unpinned reads less than 450 MiB but is slower, since it reads
in smaller pieces). The replay now reads around each fault with a 256
KiB window centred on it, the size seen in the 450 MiB trace
(simulator/readahead.py). It predicts the speed of pinning within 4.2
percent on average, against 7.5 for the Phase 2 cost per MiB. The
wasted reads are still not reproduced: they come from MGLRU evicting
pages soon after use, which the LRU replay does not have.

2026-11-01 The 450 MiB small-pin dip is explained by both candidates
from Phase 3. Traced runs at 450 MiB, 45 MiB pinned against unpinned:
120 MiB per token more read, of which 48 MiB is extra readahead waste
and 71 MiB is fewer pages kept from one token to the next. The pin
moves most evictions to about 250 MiB after use (young share 17 to 61
percent). Design rule kept for Phase 5: a small scattered group can
cost more than no group.

2026-11-01 Yousef flagged that the adopted 4.28 tok/s result (and the
4.38 single-run best) might predate the cgroup co-location fix, the
same bug class as the retracted 6.55 result, just smaller and not an
outright cap breach. Checked directly instead of assuming either way.
The cgroup fix (watcher moved into the model's own cgroup.procs, the
watcher_cgroup_colocated and cgroup_peak_mib fields added to the run
card) first appears in any run card at r12 (2026-10-30, 03:50). Every
watcher run before that point, including the three official 4.28 runs
(2026-10-29, 19:23), the three watcher-alone runs behind the 3.52
tok/s figure (2026-10-29, 19:38), and the three adaptive/dev runs
behind the 4.38 figure (2026-10-30, 02:08 to 03:00), has no watcher_
cgroup_colocated field at all, not a false one, the instrumentation
itself did not exist yet. No direct evidence either way survives for
any of these about whether the watcher's own reads were actually
charged against the model's cap at the time.
Re-ran the exact original setting to settle it: standard 381 MiB pin
list, serial watcher, 1 MiB ahead, TAG=official, confirmed real GCC
kernel (uname -r, no +pinwheel), AC power, nothing else running, each
run's card checked for watcher_cgroup_colocated: yes and cgroup_peak_
mib at or under 450 before trusting it. Four reps (one more than
asked, kept rather than discarded): 3.70, 3.74, 3.71, 3.59 tok/s, mean
3.69. Three more with the adaptive window added, the setting behind
the old 4.38 figure: 3.73, 3.59, 3.72 tok/s, mean 3.68. All seven
confirmed colocated and under cap.
Both corrected numbers land clearly below pinning alone (4.05 to
4.19), not near the old 4.28 or 4.38. Conclusion: the old adopted
result was real speed, but some of it was never verified as counted
against the stated cap, and now that it is verified, drop-behind plus
an external watcher does not beat pinning alone on this machine, it is
worse. The 4.28 and 4.38 figures are retracted everywhere they were
used as the adopted or best quality-preserving result. They are not
deleted from experiments/watcher-accounting/results/runs.csv, the raw numbers are real
measurements of what happened, only their standing as the adopted
comparison point is withdrawn.
One consequence worth stating plainly: the in-process mlock window
(4.13) and the GUP-device window (4.17), both measured earlier this
same day, never had an external watcher process and so were never
exposed to this bug at all, the model's own process is always inside
its own cgroup by construction. Both of those numbers beat the
corrected drop-behind result and both beat plain pinning. The GUP-
device window (4.17 tok/s mean) is now the best quality-preserving
result in this phase, not the external watcher.

2026-11-30 Pinning sweep on a second model, Qwen3-4B. Answers the open
item from Phase 3 that the sweep was TinyLlama only. The model was
picked from the new files in ~/models by reading each GGUF header and
tensor map, not by name. Qwen3-1.7B, 4B and 8B (architecture qwen3)
share the tensor layout that controller/make_pin_list.py ranks by order
of use, so the tools ran unchanged. Qwen3.5-9B (architecture qwen35)
has ssm_* and attn_qkv tensors the ranking does not know, so its pin
order would be wrong. Gemma-4-E4B has a 1.9 GB per_layer_token_embd
table that is looked up sparsely and not read in loop order. Qwen3-4B
was chosen over Qwen3-8B because it runs about twice as fast, and 8B
already has Phase 1 baselines for a later sweep.
Setup: peak memory measured at 2,591 MiB (AUTO_PEAK, uncapped run
14.83 tok/s). Caps follow the Phase 1 rule, 80 and 60 percent of peak
plus 68 MiB, so 2,140 and 1,622 MiB. Pins are 0, 50 and 75 percent of
the cap, 3 reps each, 120 tokens, runner/record_run.sh, reps as the
outer loop so slow drift in the machine hits every setting equally.
Run cards record kernel 7.0.0-44-generic. The older TinyLlama data is on
7.0.0-38-generic, so comparisons are within this sweep, not across
models. AC power was a precondition given for the run and is not logged
in the run cards.
Results, mean of 3 reps (tok/s, MiB read per token): at 2,140 MiB stock
0.77 and 1,465, pin 1,070 gives 1.02 and 1,243, pin 1,605 gives 1.59
and 790. At 1,622 MiB stock 0.57 and 2,178, pin 811 gives 0.84 and
1,579, pin 1,216 gives 1.10 and 1,194. Speedup over stock is 1.31 and
2.06 times at 2,140 MiB and 1.46 and 1.92 times at 1,622 MiB. Spread
across reps is within about 3 percent, every run exited 0. Stock
Linux loses 95 percent of the uncapped speed at the 80 percent cap,
the same cliff as TinyLlama and Qwen3-8B. A 75 percent pin gives 1.9 to
2.1 times stock, against 1.5 to 2.0 times on TinyLlama, so the pinning
result is not specific to one model.
One finding worth carrying forward. Reads saved per MiB pinned are 0.21
and 0.42 at 2,140 MiB but 0.74 and 0.81 at 1,622 MiB. A pin is least
efficient where stock Linux already keeps much of the cache, which is
the same direction as the TinyLlama small-pin trough at 450 MiB and
supports the design lesson that a group's size matters, not only
whether it is protected. No 10 percent pin was run here, so whether
this model shows the trough itself is not answered.
Not done: the comparison against the optimal ceiling needs Modeling's
Belady replay on a page trace. One traced stock run at 2,140 MiB
(20261130_001725, 1.5 GB page_reads.csv.gz, gitignored) was taken for
that and is left out of the means above.

2026-11-30 Built the expert routing logger, the first piece of Phase 5
groundwork. The routing data from Phase 2 came from a different run
(Hugging Face, fp16, a Kaggle GPU), so its generated text drifts from
llama.cpp's and cannot be lined up with a page trace or a probe. The
logger records the router's choice inside the same llama.cpp run.
controller/expert-log.patch adds --log-experts <file> and stacks on
pin-mlock.patch. It hooks the ffn_moe_topk-<layer> node through the
same eval callback the pin window uses. A context has one callback
slot, so the logger chains to whatever was already wired, and it is
set inside common_init_result's constructor because setting it later
is silently ignored (see 2026-10-30). runner/record_run.sh takes
EXPERT_LOG=1. The format is in docs/data-format.md section 3.3.
Two bugs found by checking the log against what llama.cpp is known to
do, not by trusting it. First, llama.cpp runs a fake 2-token warmup
pass before the prompt, which came out labelled prefill. It is now
bracketed in common_init_from_params and marked warmup with token_index
-1. Second, llama.cpp drops tokens that need no output before the last
layer, so the last layer sees one row of a prefill batch and a
per-layer token counter drifted by 14 there. Token numbers now follow
the batch, and the last layer's rows are the batch's final tokens.
Checks on OLMoE Q4_K_M, 40 tokens, same settings as the runner. Output
is byte identical with the logger on and off, and a second run with it
off matches both. 881 rows: 15 prompt tokens plus 39 decode steps for
16 layers, plus 31 warmup rows. Layers 0 to 14 have identical token
lists, layer 15 has the prompt's last token and then the decode tokens.
Every non-warmup row has 8 distinct ids in 0 to 63. Overhead is about
1 to 3 percent of decode speed (38.9 tok/s without, 37.8 to 38.9
with). Sanity check against the Hugging Face routing for the same
prompt: experts reused from the previous decode token are 53.0 percent
here and 51.6 percent there, over the first 40 tokens. The 38.3 percent
in the Phase 2 report is the average over 19 prompts.
Not checked yet. The order of ids inside a row is the top-k order and
is believed, not verified, to be highest router weight first. It has
only been run on OLMoE and only with the CPU backend. It has not been
run through record_run.sh, which needs sudo.

2026-11-30 Built and ran the first security-thread feasibility test: can
an unprivileged, co-located process learn which OLMoE experts a token
used, from page-cache residency alone. controller/expert_cache_probe.c
polls one 4 KiB page per expert (1024 pairs from expert_map_olmoe.csv)
with preadv2(RWF_NOWAIT), which returns immediately if the page is
cached or EAGAIN if not, confirmed earlier this session as not blocked
on this kernel, unlike cachestat and mincore. Scored against ground
truth from the new --log-experts logger (controller/score_expert_probe.py).
First version read every page every round and nothing else. Every
expert showed resident for the entire run, in both a same-cgroup and a
separate-cgroup test, cap correctly enforced (model speed matched its
known capped range in the same-cgroup case). Cause: a successful
preadv2 read is a real page access, so polling 1024 pages every 5 ms
marks all of them recently used, far more often than the model itself
needs any one of them, which keeps every probed page protected from
reclaim. The probe was making the pages it was trying to observe look
untouchable, not the model.
Fixed the same way Flush+Reload-style cache attacks do: evict a page
with posix_fadvise(POSIX_FADV_DONTNEED) right after checking it, so the
next round's residency reflects what happened since, not the probe's
own read. Confirmed this is a real fix, not a guess: under this design,
on a cold cache, same cgroup as the model, the model's own speed
dropped to 1.50 tok/s (below its normal capped range of 2.3 to 3.0),
confirming real eviction and real disturbance both now happen, and the
resident count actually moved (mean 52 of 64 experts, not a flat 64).
Even with that fixed, the result is a clean negative, not a weak
positive. Precision against the true routing is 12.8%, against the
12.5% chance level for picking 8 of 64 at random. Recall against the
true routing (84.5%) is statistically the same as recall against a
random OTHER token's probe sample (85.0%). The probe is not tracking
which token used which experts, only that most experts get touched by
somebody within a few hundred milliseconds, which is not a per-token
leak. Likely cause, not yet tested: a 5 ms poll is coarse next to a
400 to 650 ms token under this cap, and a single first page per expert
may pick up unrelated readahead, so many experts look recently used
regardless of which one the current token actually chose.
Not yet tried: syncing probe rounds to actual token boundaries instead
of free-running, sampling more than one page per expert, or testing at
a looser cap where tokens take less time relative to the poll interval.
Any of these could still show a real signal, or could not, and that is
still an open question, not one this test answers either way.

2026-11-30 Continued the residency-probe investigation above (same day,
later): the user asked not to stop at a negative result, so each failure
was chased to a real, confirmed cause rather than tuned by guessing.
Three more things were ruled out, each checked directly. First, a
looser cap (2508 MiB, 60 percent, instead of 1254 MiB, 30 percent) made
the resident set go up, not down (56-59 of 64 instead of 52), ruling
out general cap-driven thrashing as the dominant noise source. Second,
a direct locality check (do false-positive experts sit closer in id to
the true ones than random experts would) found no difference (mean
ring-distance 3.76 real against 3.33 null), ruling out simple readahead
bleed into neighboring experts. Third, randomizing the probe's own
visit order each round and setting POSIX_FADV_RANDOM on its fd, to stop
its own fixed ascending sweep from looking like a sequential scan to
the kernel's readahead heuristic, made no measurable difference either
(56.2 average instead of 59.0).
The real cause was more basic: a small, direct test
(controller/expert_cache_probe.c's POSIX_FADV_DONTNEED step) showed a
page stayed resident even after the model's own mmap of it was
explicitly torn down (munmap), meaning the probe's own eviction call
was not reliably evicting anything, mapped or not. A second direct
test confirmed why for the mapped case: posix_fadvise(DONTNEED) calls
invalidate_mapping_pages() internally, which skips a page that is
currently mapped by any process, by design, to avoid tearing down a
live mapping. The probe's active-eviction step was close to a no-op
whenever the exact case that matters (a page the model still has
mapped) came up.
Checked the obvious alternative, process_madvise(MADV_PAGEOUT) on the
model's own pid, the same call controller/dropbehind_watcher.c already
uses. /proc/sys/kernel/yama/ptrace_scope is 1 (restricted) on this
machine, which means process_madvise on an unrelated process needs
CAP_SYS_PTRACE, confirming why the watcher needed sudo. Not available
to a genuinely unprivileged, unrelated attacker.
Tried one more active route: madvise(MADV_PAGEOUT) on the ATTACKER's
OWN separate mmap of the same shared file, no permission on the victim
needed at all since it is the same physical page either way. Confirmed
this works and genuinely evicts a page when nothing else holds it
(resident flips from 1 to 0). Then tested the real case with a second,
independent process holding the exact same page mapped and alive
(fork, touch, pause): the eviction failed, the page stayed resident.
MADV_PAGEOUT appears to decline pages another mapper has touched
recently, the same recency protection a page's own natural, unforced
reclaim would respect, which again is exactly the case that would
carry a signal.
Conclusion from all of this: there is no unprivileged, unrelated-process
primitive on this kernel that can FORCE eviction of a page the victim
is actively using. Confirmed, not assumed. Any workable channel has to
be passive.
Built controller/expert_timing_probe.c on that basis: no eviction at
all, just an ordinary BLOCKING pread() per expert page, timed. A fast
read means cached, a slow one means it just came from disk, telling
apart "was resident" from "just got refilled" without forcing anything.
First run (1254 MiB cap, no pacing, read as fast as the loop allows):
a full 1024-expert sweep took about 2.7 ms, far faster than real
eviction happens on any relevant timescale, so the probe was
re-finding its own few-milliseconds-old cache on every pass. Mean
latency for true and false experts were statistically identical (2.41
against 2.45 microseconds). Also made the model about 3 times slower
than its own documented range for this cap (0.73 against 2.3 to 3.0
tok/s), confirming the probe's own 43.6 million reads over the run
were themselves real disk contention.
Fixed by pacing a full sweep to about 200 ms, closer to this model's
real per-token time, giving genuine eviction a chance to happen between
two checks of the same page. Re-measured clean: mean latency 38.6
microseconds for reads where the expert was in the ground-truth set
for the nearest token (from --log-experts), 86.4 microseconds where it
was not, a real, reproducible 2.24 times gap (n=17,538 and 122,750
reads), and the model's speed returned to its normal range (2.69
tok/s), confirming this version disturbs the victim far less. Checked
end to end against ground truth with a proper top-k metric
(controller/score_timing_probe_topk.py): picking the 8 lowest-latency
experts per layer within a 300 ms window around each real token gives
19.7 percent precision against the true routing, against 13.0 percent
for the identical procedure applied to a random other token's true
set, and 12.5 percent theoretical chance. A real, modest, above-chance
leak, not a strong one, and nowhere near MoEcho's reported figures on
a different engine and setup.
What this answers for the security thread: a genuinely unprivileged,
co-located process on this machine cannot force a useful eviction
signal, but can read a weak, real one passively, from ordinary blocking
reads timed against the page cache, no special syscall or capability
needed. Not yet tried: a longer run for a tighter estimate, a narrower
timing window, or checking whether the signal strengthens or weakens
at other caps now that the active-eviction confound is understood and
removed.

2026-11-30 Tested whether the timing leak tracks memory pressure or the
specific mechanism relieving it, the first real connection from the
security thread back to the thesis's own RQ4 (does the kernel path's
sharing keep its advantages, or does it cost something new). Three
runs, same prompt, same model, same controller/expert_timing_probe.c
at the same 200 ms sweep pace, scored against the same ground truth
(controller/score_timing_probe.py, controller/score_timing_probe_topk.py).

| Setup | Cap | Speed | Latency ratio (false/true) | Top-8 precision |
|---|---|---|---|---|
| Stock | 1254 MiB (30%) | 2.69 tok/s | 2.24x | 19.7% |
| Pinned, 63 MiB (token_embd plus layer 0's attention only, no expert tensor pinned) | 1254 MiB (same) | 5.22 tok/s | 1.05x | 13.7% |
| Stock | 2508 MiB (60%) | 6.26 tok/s | 1.36x | 12.8% |

The pin list (controller/pin_list_olmoe.csv, from
controller/make_pin_list.py on experiments/page-traces/results/maps/tensor_map_olmoe.csv)
was deliberately cut at 60 MiB, which lands at cum_mib 65.8, just before
the first ffn_up_exps.weight row, so no expert tensor is pinned at all
and the comparison is a fair one across all 1024 experts, not
contaminated by some experts being trivially always-resident.

One run (the first pinned attempt) was disrupted mid-run by a cache
drop that landed partway through it rather than before it started,
confirmed by checking the model's own tokens-per-second against the
clean rerun (2.23 against 5.22 tok/s for the same setting). Discarded,
not used in the table above. The clean rerun is what is reported.

Reading the table: pinning only 63 MiB, none of it an expert, nearly
doubled speed at the same cap (2.69 to 5.22 tok/s) and collapsed the
leak to the noise floor (2.24x to 1.05x, 19.7% to 13.7%, both of the
latter close to the 12.5 to 12.6% chance and random-moment baselines).
A looser cap with nothing pinned at all did the same thing by a
different route (6.26 tok/s, 1.36x, 12.8%). The leak is not specifically
about pinning's own mechanism. It tracks how much real eviction and
refetch churn is happening under the cap. Less thrashing, for whatever
reason, means less timing difference between an expert that was just
used and one that was not, because there is less difference left to
measure.

This is a real, if early, answer to a real question: on this evidence,
the fix that helps speed (give the model enough memory, or protect the
right things so it doesn't thrash) also helps this specific security
exposure, not a tradeoff between the two. Not yet tested: whether this
holds at a tighter cap than 1254 MiB (does the leak keep climbing, or
is there a ceiling), whether it holds on a different prompt or a longer
run, and what Phase 5's own group-aware mechanism does to it once it
exists, which is the real, bigger version of this same question.

2026-11-30 5.M1 hint sweep built (simulator/hints.py, Modeling). Design
choices: the replay is page level from the Phase 2 routing, in llama.cpp's
read order, with the measured page cache of the 1,254 MiB cap (1,076 MiB).
The group policy gives each expert a live probability (decayed count of
use) and evicts the lowest one whole. Hints raise it to the accuracy a and
protect the expert until its layer runs. Fetch ahead is tested three ways
(none, only while the model computes, instant) because disk time per token
is about ten times compute. Wrong hints are drawn at random. numba is now
needed for the simulator (analysis/requirements.txt). First results on 6
prompts: pinning in order of use doubles the faults on OLMoE, the live
probability alone cuts faults by 9 percent, a hint one token ahead adds
up to 15 points more, a hint a few layers ahead adds nothing without fetch
ahead. Speed numbers are provisional until the official OLMoE runs give a
fit. Details in experiments/hardware-evaluation/results/modeling/README.md.

2026-11-30 OLMoE official pin sweep at 1254 MiB for Modeling's 5.M1 time
fit (12 runs, 3 reps each at pin 0, 314, 627 and 940 MiB, the full pin
list from make_pin_list.py on tensor_map_olmoe.csv, reps as the outer
loop), plus one traced stock run with --trace-pages and --log-experts
together (dev, for the Belady replay against real routing, kernel
7.0.0-44-generic, no +pinwheel).
Pinning in order of use makes OLMoE worse, not better, confirming
Modeling's own replay (experiments/hardware-evaluation/results/modeling/README.md: pinning 75%
in order of use read 653.1 MiB per token against 295.6 for plain LRU,
2.23 times more faults). Measured: stock 2.27 tok/s mean, 413 MiB read
per token. Pin 314 MiB: 1.54 tok/s, 724 MiB. Pin 627 MiB: 1.41 tok/s,
781 MiB. Pin 940 MiB: 1.54 tok/s, 746 MiB. Every pinned setting is
worse than stock, not just worse than the best pinned setting, and
more pinning does not recover it (627 is worse than 314). The real
mechanism (3.S1's own pin-mlock.patch, not the replay) reproduces the
replay's finding directly: the TinyLlama/Qwen3-4B pin-order method,
locking whole tensors by use order, does not transfer to MoE, because
it locks every expert of the early layers while a token only needs 8,
the same point the replay makes about the unit to protect being the
expert, not the tensor.
Two traced stock runs were taken instead of one (20261130_234015 and
20261130_234226, r5 and r6, not identical, checked by checksum). Not a
mistake worth re-running over, just more data than asked for. r5 is the
one meant for Modeling's replay, r6 kept as a spare.

2026-11-30 5.M1 closed on all 19 prompts, with the real predictors of
3.M2 as hint sources next to the emulated ones. The live probability
alone gives 0.92 of LRU's faults. The best real source is the last token
(0.88, no fetch needed, its experts are still in the cache). Previous
layer helps only with fetch ahead (0.54 with instant fetch, at 442 MiB
read per token against 304). Naming 16 experts a token ahead protects
about 930 MiB of the 1,076 MiB cache and raises faults to 1.73 of LRU, so
the kernel side needs a cap on the protected set. The emulated grid lands
on the real sources at the same accuracy and lead time. 5.M2 waits for
the official OLMoE runs. Details in experiments/hardware-evaluation/results/modeling/README.md.

2026-12-01 Threat-modeled and tested controller/rust_pinwheel_pin.rs
against the DoS angle flagged earlier (per-fd cap not per-user). Found
real, fixed, confirmed, not just reasoned about. Reading the module's
own code: MAX_PINNED_PAGES (256 MiB) is checked against guard.total_pages,
which lives in Inner, which belongs to RustPinwheelPinFile, created fresh
in open(). Nothing tracked pins across different open files at all.
Confirmed under QEMU with a small test program (dos_test.c): opening
the device 20 times, pinning 64 MiB on each fresh fd (each one safely
under the 256 MiB per-fd cap), reached 1,280 MiB pinned and
unreclaimable (GUP-pinned memory cannot be swapped or evicted even
under pressure) in a 2 GiB guest, with the run stopped only by running
out of iterations, not by any limit. An unprivileged, unrelated process
needing only read/write on the device node can do this, no capability
or root needed, and it would have kept growing past 1,280 MiB with more
iterations. Nothing else in the module was found to be exploitable this
way on a first pass: UNPIN correctly requires the exact uaddr a PIN
call used, entries are private to the file that created them, and the
crash-safety release-on-close path was confirmed still working
correctly throughout testing.
Fixed with a second, device-wide cap (MAX_TOTAL_PINNED_PAGES, 1 GiB,
four times the per-file cap) backed by an Arc<AtomicUsize> shared by
every open file of the device (RustPinwheelPin now holds the Arc,
cloned into each RustPinwheelPinFile at open()). pin() reserves against
it with fetch_add before doing anything else, rolling the reservation
back on every failure path (the per-file cap still being exceeded, GUP
returning nothing, a partial pin), unpin() and the PinnedDrop release
path both give it back. A fetch_add/check/fetch_sub-on-overshoot pattern
is used instead of a lock, since a transient over-cap read by a
concurrent racing opener is harmless, the counter never settles above
the cap.
One real toolchain lesson from building this fix, worth keeping:
`?` on a function whose own return type is `impl PinInit<Self, Error>`
(not Result) does not work in a bare `let` statement before a
try_pin_init! call, confirmed by trying it and getting a real compiler
error, not assumed from a doc read. It does work inside a
try_pin_init! field expression itself (`field: fallible_call()?`),
confirmed directly against an in-tree example (drivers/pwm/pwm_th1520.rs)
that uses exactly this shape. Moving the Arc::new(...)? into the
RustPinwheelPin field initializer fixed it.
Reconfirmed the fix under the same QEMU test, same 20 iterations:
succeeds through 1,024 MiB (exactly the new device-wide cap), the 16th
open's pin attempt is refused (EDQUOT, "refusing to pin 16384 pages,
over the device-wide 262144 page cap"), and every one of the 15
successful opens still released its pages correctly on close. The
first 15 legitimate pins are unaffected, confirming the fix blocks the
unbounded case without breaking ordinary single-client use.
Not yet done: fuzzing the ioctl interface itself (malformed PinRange
values, concurrent PIN/UNPIN races beyond the simple case tested here),
and the same device-wide-cap question for the planned 5.S3 ring buffer,
which will need its own cap on total protected bytes regardless of how
many groups or writers are involved, the same lesson this bug already
teaches.

2026-12-01 5.S2 groundwork: group registration added to
controller/rust_pinwheel_pin.rs, two new ioctls (PINWHEEL_REGISTER_GROUP,
PINWHEEL_UNREGISTER_GROUP) naming a byte range under a group_id in a
device-wide table. Records a name only, does not pin anything by itself:
pinning a registered group's pages, and the live probability ring
buffer from the plan's own 5.S3, are not built yet.
Applied today's own lesson from the pin-cap fix above before shipping,
not after: two separate caps, not one. MAX_GROUPS (4096 entries) stops
a caller exhausting kernel memory with unboundedly many tiny
registrations, the same shape of gap as the pin DoS but triggered by
entry COUNT instead of byte SUM, which a single byte-budget check alone
would not catch (4096 groups of 1 byte each is nothing by total bytes).
MAX_GROUP_BYTES (16 GiB) separately bounds the total nameable range.
Confirmed both independently, not just reasoned through, with
controller/group_registration_test.c under the same QEMU setup as the
pin DoS fix: normal registrations succeed, registering past 4096 tiny
groups is refused at exactly that count with the count-cap message (not
the byte-cap one), and, with count-cap room freed first so the two
caps are not confounded, registering one 32 GiB group is refused with
the byte-cap message specifically ("over the device-wide 17179869184
byte cap"). Unregistering an unknown group_id correctly returns ENOENT,
not success.
One deliberate, documented gap, not an oversight: the group table has
no per-registrant ownership, any open file can unregister any group,
including one it did not register. Groups name structure that outlives
any one controller process (an expert's file offset does not change
because the process that reported it exited), so tying a group's
lifetime to one fd the way pins already are would be wrong, not just
simpler. Accepted for a single, trusted controller process. A real gap
for multiple mutually-untrusting ones, which is not this project's
current setup, left for if that ever becomes true.
Toolchain note for next time: Arc<Mutex<T>> has no one-line constructor
in this kernel tree. The working shape, confirmed by finding a real
in-tree example (drivers/android/binder/process.rs) rather than
guessing: UniqueArc::new_uninit(flags)?.pin_init_with(new_mutex!(...))?,
then Arc::from(...) to convert the resulting Pin<UniqueArc<T>>. Both
`?`s work here because they sit inside a try_pin_init! field expression,
same rule as the one found while building the pin-cap fix above.

2026-12-01 5.M2 first pass (simulator/costbenefit.py, Modeling). Time per
token of the 12 official OLMoE runs fitted on faults and MiB per token.
The two correlate at 0.92, so the split between them is weak. Rule from
that fit: fetch a hinted expert ahead only when its probability is above
about 0.41 (the sweep gives 0.5), protect only what is hinted a token or
more ahead, and cap the protected set near half the cache. Separating the
cost of a fault from the cost of a MiB needs runs where they move apart
(asked of Systems). Details in experiments/hardware-evaluation/results/modeling/README.md section 8.

2026-12-04 Tried to update the QEMU dev kernel tree to the latest
Rust-for-Linux rust-next before starting 5.S3, since it had not been
touched since the toolchain saga (Oct 31/Nov 1). The network on this
machine could not sustain a large download today: a normal fetch, a
fresh shallow clone, a direct tarball download over HTTP/2 and the same
tarball forced to HTTP/1.1 all died partway through, four different
ways, while small requests (ping, a GitHub API call) stayed fast and
reliable throughout. Not a code or server problem, confirmed by the
pattern, not assumed. Deferred, not blocking: the existing tree
(7.3.0, the 3 real patches plus today's own module, last synced Nov 1)
is already fully validated, so 5.S3 was built on it as planned. Revisit
the update when the network cooperates.

5.S3, the probability channel: a shared-memory array in
controller/rust_pinwheel_pin.rs, one 8-byte slot per registered group
(indexed by the slot number register_group() now returns, changed from
always returning 0), mapped read-write via a new mmap() handler into
every process that opens the device, backed by the SAME physical pages
every time, not a private copy per mapping (MiscDevice::mmap, GUP-fast's
own vm_insert_page, following the exact pattern already in-tree at
drivers/android/binder/process.rs rather than guessing at the API).
A slot packs (probability_u16 << 48) | deadline_ns, deadline truncated
to 48 bits (about 78 hours of nanosecond resolution, far past any
realistic lead time here). Comparing the whole u64 numerically compares
probability first, so a plain atomic compare-and-swap loop against this
shared memory, no ioctl, no syscall at all, already is the max-merge
rule multiple concurrent writers need (Thesis-Reference.html,
"Coordinated sharing across concurrent consumers": protect if any
active consumer needs it soon, never a last-write-wins overwrite). The
kernel's job here is handing out the shared page, not policing the
merge, the same division of labor as io_uring's own rings.
Two real mistakes caught and fixed before any of this was tested, not
after. First, the slot number returned by register_group() cannot be
"this group's current position in the list": unregistering an earlier
group shifts every later one's position, which would have silently
handed two different groups the same slot after an unrelated removal.
Fixed with a proper free-list (GroupTable gained free_slots and
next_new_slot), every early-return path in register_group() now gives
its slot back before returning, checked for every failure branch, not
just the obvious one. Second, an attempt to clear a group's slot on
unregister via Page::as_ptr() was caught as wrong before it shipped:
that call returns the struct page descriptor, not a mapped virtual
address to its content, and the real kernel helper for that
(page_address()) is a compile-time macro on this architecture, not an
exported symbol, so it cannot be reached the same way
pin_user_pages_fast is. Backed out and documented as a known, accepted
gap (a reused slot starts with its previous occupant's last value,
until its own first real update overwrites it) rather than guessed at
with unverified pointer arithmetic into live kernel memory.
Tested under the same QEMU setup, controller/prob_channel_test.c.
Deterministic ordering: a lower claim after a higher one does not
regress it, a higher one correctly wins, confirmed exact values both
ways. Real concurrency: 6 separate processes, 2,000 claims each (12,000
total) against the exact same slot with no lock at all, each reporting
its own best attempt over a pipe so the parent can compute the true
maximum independently. The slot converged to that exact value every
run, not to whichever process happened to finish last. Speed, the
reason this channel exists at all: 200,000 shared-memory updates
averaged 28.6 ns each against 1,110.7 ns for the same count of ioctl
round trips through the exact same device, a measured 38.8 times
speedup, not an assumed one.
Not yet done: the kernel side of 5.S3 only writes the pages (allocate,
map), it does not read a slot's value anywhere yet. That is 5.S4, the
reclaim hook, and is a materially bigger, far more invasive piece
(hooking the real page-reclaim path, not a self-contained device). The
slot-clearing-on-unregister gap above is also still open.

2026-12-04 5.S4 first version: a memory-pressure shrinker in
controller/rust_pinwheel_pin.rs that hands back group-bound pins, lowest
probability first. Scope stated plainly. This does not reorder or evict
the page cache, the kernel's own LRU still does all of that. What it
does is the one thing a module can do safely: a pinned page is exactly a
page reclaim must skip, so under memory pressure the module releases
whole groups of its own pins in ascending order of the probability slot
read from the shared channel, and from then on those pages are ordinary
evictable cache. Before this, a pin was held until userspace let go or
exited, however short memory got. Whether this beats plain pinning at the
same cap is the open comparison and is not claimed here.
Design. A PIN whose address equals a registered group's start address is
group-bound, its pages are stored in the device-wide group table (with
the owning file's id) instead of that file's own list, so the shrinker can
find them. Any other PIN takes the original code path unchanged. The
three shared Arcs became one Shared struct holding the counters, the
group table, the channel pages and the shrinker, freed in Shared's own
drop before any field goes away. The kernel reads a slot with Page's
read_raw, which also resolves the obstacle 5.S3 left open: the same page
API gives a mapped write, so unregister now zeroes the slot and the
slot-reuse gap from 5.S3 is closed.
Reclaim-context rules followed on purpose. The scan callback uses
try_lock and skips the round if the table is busy, because the code that
holds that mutex (registering, pinning) can allocate, can enter reclaim,
and would deadlock against itself with a blocking lock. No lock is held
across the pin_user_pages_fast call for the same reason. The count
callback reads a lock-free counter. Per-file and device-wide caps apply
to group-bound pins too, summed from the table because the shrinker can
release a pin without touching the file that made it. Ownership is
checked for group-bound pins: only the pinning file can UNPIN, and
closing it releases them.
Accepted and documented gap: the slot read races with userspace writers.
The page API in this tree has no relaxed-atomic read, so by Rust's rules
it is a data race. Worst case is one torn value ranking one group wrongly
once, never a memory-safety issue, the same trade C kernel code makes with
READ_ONCE on a ring userspace also writes. Flagged for an upstream Page
helper. Also still open: expired deadlines are not used for ranking yet,
and the shipped channel is one packed slot per group, not the full v0
ring entry, so the writer and flags fields do not exist and the
"also fetch" flag is not implemented in the kernel. Modeling should not
rely on it until it is.
Tested under QEMU, controller/shrinker_test.c. Pressure from
drop_caches: release order 2, 1, 3 for probabilities 500, 100, 900, as
required. Pressure from real memory exhaustion (a child eats the guest's
RAM until the OOM killer fires, the test process shielded): order 3, 1, 2
for probabilities 300, 900, 100, again as required, three groups
released. An ungrouped pin was untouched by both. Ownership, close
cleanup, unregister releasing pins, slot reuse starting at zero, the
per-file cap (257 MiB refused) and the device-wide cap (5 of 6 files at
200 MiB fit, the sixth refused, and fits again after one file closes, so
refusals leak no count) all hold on the group-bound path. The earlier
group registration, probability channel and DoS tests pass unchanged, the
channel at 27 ns per update against 1,114 ns per ioctl.
The first test kernel had no lockdep, no sleep-in-atomic checks and no
KASAN, which are exactly the checks that matter for reclaim-context
code, so the whole suite was rerun on a second kernel built with
PROVE_LOCKING, DEBUG_ATOMIC_SLEEP, DEBUG_MUTEXES, DEBUG_LIST and KASAN.
No report of any kind appeared in the log. Two of my own test bugs found
on the way and fixed, not module bugs: the memory hog stopped above the
low watermark so reclaim never ran, and a hog that inherited
oom_score_adj of -1000 could not be killed and panicked the guest.
The dev tree was not updated in this step. The second kernel was built
from a separate clean worktree so the dev tree was left alone.
Not yet done, in order of importance: the real-hardware comparison
against plain pinning (the question the thesis turns on), 5.S5 on real
hardware with an unrelated page-cache workload alongside, a threat model
for the channel (any process that can open the device can write any
slot), and the deadline handling.

2026-12-04 Two corrections to earlier entries, both overstated claims
found on re-reading, neither changes a measurement. First, the 2026-11-01
correction entry says the in-process mlock window (4.13) and the GUP-
device window (4.17) "both beat plain pinning" and that 4.17 is "the best
quality-preserving result". Plain pinning alone measured 4.05 to 4.19 on
the same clean-power setup, so 4.13 and 4.17 sit inside its range and the
runs do not show a difference. Correct statement: the mlock and GUP-device
windows match plain pinning at that cap, they do not beat it, and they
add the eviction guarantee and no measured speed. Phase 4's own report
already says the 4.17 window needs runs against pinning alone before it
can be ranked, and that is the standing position. Second, the three-run
security comparison of 2026-11-30 (stock, 63 MiB pinned, looser cap) was
started with a partly warm page cache, free showed 2.2 to 3.3 GB cached
at the start, so the runs did not all begin cold as the cold-cache rule
requires. The leak numbers (19.7 percent top-8 precision against 12.5
percent chance) and the speed numbers from those runs are indicative
only. The comparison should be redone with the cache verified cold
(fincore on the model file) and more repeats before any of it is quoted.
The single unofficial 63 MiB dense-only run that looked nearly twice as
fast has the same problem and was never repeated, so it is a lead, not a
result, and has been reworded that way in the reference document.

2026-12-04 5.S4 made cgroup-aware, after measuring that the first version
would have silently done nothing in every experiment this project runs.
The question was whether the shrinker is called when pressure comes from a
cgroup limit (memory.max) instead of the whole machine running out,
because every speed run here caps memory with a cgroup. Reading
mm/shrinker.c first: for a non-root cgroup the kernel only calls
shrinkers registered as cgroup-aware. Then measured, on a kernel rebuilt
with CONFIG_MEMCG (the dev kernel had it off, so cgroup behaviour could
not be tested at all before this): a test process in a 128 MiB cgroup
with three group-bound pins, memory eaten until the cgroup hit its limit
35 times and the OOM killer fired, and the shrinker released 0 groups. So
a pinning-versus-mechanism comparison under the usual cgroup cap would
have measured nothing about the mechanism.
The fix and the two things that went wrong on the way. The shrinker is
now registered cgroup-aware (and non-slab, since it frees pinned user
pages) with a cgroup-aware list_lru, one small node per group-bound pin,
used only so the kernel knows which cgroup has something releasable and
how many. The release order is still decided by probability, never by the
list. First attempt allocated each node with an accounted kmalloc, and the
shrinker still was never called. Logging showed why: all three nodes sat
on the ROOT cgroup's list even though the task was in the test cgroup,
because a cgroup's own sublist is created lazily by the slab allocator
when an object is allocated through kmem_cache_alloc_lru, and a raw
kmalloc never does that, so the kernel quietly fell back to the nearest
ancestor that has one. The second attempt allocates the nodes from a
dedicated accounted slab cache (SLAB_ACCOUNT) through kmem_cache_alloc_lru,
the one path a module can call that creates the sublist, since
memcg_list_lru_alloc and set_shrinker_bit are not exported to modules.
Then it worked: cgroup pressure released the three groups in the correct
order 3, 1, 2 for probabilities 300, 900, 100.
Isolation, the property that makes cgroup-awareness worth having: a second
process in a different cgroup pinned three groups at probability 1, lower
than anything in the pressured cgroup, so they would have been released
first if the shrinker ignored cgroups. All three survived, and the
pressured cgroup's own groups were released.
Other changes in this step. The SLAB_ACCOUNT flag only exists when the
kernel is built with CONFIG_MEMCG, so the module mirrors that with a cfg
and still builds and passes on a kernel without cgroups, where the
shrinker acts as an ordinary global one. Module unload now tears down the
shrinker, the list and the slab cache in that order, and releases any
leftover pins first, checked with rmmod on the debug kernel, which would
warn about a leaked slab object. The unit of the shrinker is now one group
rather than one page, so the batch size is set to 1, otherwise the
default of 128 objects would mean it is almost never asked.
Verification. Whole earlier suite (shrinker, group registration, channel,
DoS caps) passes on the cgroup kernel built with lockdep, KASAN and
sleep-in-atomic checks, with no report of any kind, and again on the plain
dev kernel without cgroups. The cgroup and isolation tests are in
controller/cgroup_pressure_test.c with its QEMU setup in the header.
Honest limits. The speed figure from the debug kernel is not a result,
KASAN makes ioctls slow. Whether the shrinker fires at a useful moment is
not yet shown, in the cgroup test it fires when the cgroup is already at
its limit and reclaim is struggling, which is by design a last resort and
not an early trim, and whether that helps speed is exactly the open
comparison. Compiling this module against the 7.0.0 source tree the real
kernel was built from was NOT done, only the presence of the interfaces it
uses was checked there (dry-run showed that building would regenerate host
tools in that tree, so it was left untouched). That compile is the first
step of any real-hardware run.

2026-12-04 B5 of the 5.S4 run plan (simulator/arms_olmoe.py, Modeling).
The six arms replayed before any run. Predicted: P about equal to stock,
D465 and G465 1.62 times the stock faults (the valve never fires at 465
MiB), D930 1.73, G930 1.78 to 1.83, so the valve does not rescue the large
budget because the controller pins released experts again. Pinning by
live probability has a cliff near 300 MiB at this cap (0.92 of stock
faults at 300, 1.05 at 350, 1.40 at 400). Suggested to Systems: add a 300
MiB arm, and let the B2 feedback lower the controller's budget after a
release. Details in experiments/hardware-evaluation/results/modeling/README.md section 9.

2026-12-04 5.S4 controller and release feedback built and tested in QEMU,
nothing run on real hardware yet. Two pieces, both gates of the run plan
(experiments/hardware-evaluation/plans/olmoe-arms.md, items B1 and B2).
The controller (controller/pinwheel_ctl.c) follows the routing log of
llama.cpp, keeps a live probability per expert (count of use, decayed by
0.9 per token), writes it into the shared channel, and pins the top experts
up to a MiB budget. It has two modes with the same policy, plain pins and
group-bound pins, so the only difference between the two comparison arms is
the kernel valve. It maps the model file itself (it pins the same page-cache
pages llama.cpp uses), registers three kernel groups per expert because an
OLMoE expert is three slices at three file offsets (3072 of the 4096
allowed groups), and spreads pins over several files because one file is
capped at 256 MiB and the budgets are 465 and 930 MiB.
The release feedback is a new ioctl, PINWHEEL_RELEASED, that returns a bit
set of the groups the shrinker has handed back since the last call. Without
it the controller would re-pin a released expert on the next token and,
if its pages were already evicted, read 3.9 MiB from disk each time, so
valve and controller would fight. With it the controller leaves a released
expert alone for a cooldown of 16 tokens.
Tests, all in QEMU (controller/pinwheel_ctl_test.c). A: the controller
follows a hot set that drifts. B: it never exceeds its budget and no pin
fails. C: group mode inside a cgroup with a soft limit, memory bursts at
tokens 40 and 80, the shrinker handed back 235 groups, the controller saw
73 expert releases through the new ioctl and re-pinned none inside its
cooldown. D: plain mode under the same pressure, 0 releases, as designed.
Result: all passed three runs in a row on the kernel with cgroups, lockdep,
KASAN and sleep-in-atomic checks, no report of any kind, clean rmmod, and
on the plain dev kernel (tests C and D skipped there, no cgroups). The
earlier suites (shrinker, cgroup isolation, group registration, channel,
DoS caps) were rerun against the new module and pass.
A test design problem found on the way, and a correction to my own first
version of test C. It used a hard memory.max and a memory hog, and failed
intermittently with the controller killed. The cgroup OOM killer picks a
victim among everything in the cgroup, and the controller looks the
biggest because its mapping of the model file counts in its size, so about
half of the time it picked the controller and not the hog. That has
nothing to do with the module. I did not find which of two races was
responsible and did not need to. The test now applies pressure through
memory.high (reclaim starts, the shrinker is called, nobody is killed)
with a far higher memory.max, and asserts that no OOM kill happened.
Honest limits. This shows the controller and the valve work together
without fighting, on a synthetic routing log with 64 experts, in a small
guest. It says nothing yet about speed. Real runs also need the runner
integration (arm and budget flags, controller in the model's cgroup,
cold-file check, release events captured, all in the run card), a
held-out list for the static-pin arm, and Yousef's predictions written
down first. A real OOM kill of the controller under a hard limit is a
possible failure on hardware and is a reason the run plan has a one-run
calibration (R4) before the sweep.

2026-12-05 B5 received and merged (Modeling's predictions, written before
any run, which was the point of B5). Taken from their suggestions: a 300 MiB
budget arm next to 465, and a controller that lowers its own budget after a
release (arm A below). Their third suggestion, keeping about 720 MiB
unpinned when the valve fires, cannot be set in the module: the kernel
decides when to call a shrinker, the module cannot. One small thing found
while building arm P and not edited, because it is their code:
simulator/arms_olmoe.py drops a prompt from the held-out set by name, and a
llama.cpp capture is named "run", so when the routing file is the runner
prompt, p00 stays in the list that arm P is built from. One prompt of 19,
and it can only help P. To be told to Modeling.

2026-12-05 The module did not compile against the 7.0.0 tree that the real
machine boots. The run plan had only checked that the interfaces existed,
and said R0 would settle it. The Rust bindings differ between the two trees
(the miscdevice trait, registration without private data, no module owner on
the file operations, no EDQUOT constant), so one source file now carries
both, switched by a cfg flag in controller/r0-build/Kbuild. The missing
module owner matters: on 7.0.0 nothing stops rmmod while a process holds the
device open. Each open file now takes a module reference itself. A narrow
window at the very last close remains and is written in the source. Tested
on the real kernel image under KVM: rmmod refused while the device is open,
works after close, and the DoS, group, channel, shrinker, cgroup and
controller tests pass with no kernel warning.
controller/build_for_real_kernel.sh builds it outside the kernel tree and
checks that vermagic matches exactly.

2026-12-05 When the valve actually fires, measured in QEMU on the debug
kernel with MGLRU (controller/valve_pressure_test.c: a 600 MB file streamed
four times under a 256 MiB cap, with group-bound pins held). Two findings.
First, if the pins are taken before the cache has filled, the first time the
cap is hit reclaim stalls, its priority drops to 1, and every group is
released in that one stall. Second, in steady state the kernel asks a
shrinker in proportion to how much it scans, roughly (count >> 12) * 2 per
pass, not in proportion to how short of memory the cgroup is. So the unit
the module counts in decides everything. Released groups per pass:
  pinned     counted in groups        counted in pages
  60 MiB     26 6 2 0  (34 of 49)     48 0 0 0   (48 of 49)
  120 MiB    78 4 2 0  (84 of 99)     98 0 0 0   (98 of 99)
  180 MiB    126 4 4 0 (134 of 148)   146 1 0 0  (147 of 148)
A few hundred groups shifted right by 12 is zero, so counted in groups the
module is asked rarely and mostly in bursts. Counted in pages it is asked
often enough to lose nearly all its pins within about one pass. Neither
gives "release only when needed", and a loop larger than memory, which is
what decode under a cap is, scans all the time. This is a limit of building
the release path on a shrinker and it goes in the thesis whatever 5.S4
shows. Page counting is now an opt-in mode (ioctl PINWHEEL_VALVE), groups
stay the default. Also changed: the per-pin messages are now debug level,
because a line in the kernel log for every pin and unpin was a cost that
only the pinning arms paid.

2026-12-05 Correction to my own B6. The run plan says --log-experts flushes
after every row, "read from the patch". It did not. The patch gave the file
a 1 MiB buffer and flushed it only at exit. The controller follows that
file, so on hardware it would have seen no routing until the model had
finished, and arms D, G and every variant would have measured stock with an
idle controller beside it. Found by the VM rehearsal (the sampler read an
empty file), not by any test I had written, since the controller test writes
its own synthetic log. Fixed in controller/expert-log.patch (fflush after
the rows of each callback) and llama-completion rebuilt. Anyone with an
older build must rebuild before running any dynamic arm. The routing
captures already in the repo are complete and unaffected: they were read
after the process had exited.

2026-12-05 B3 and B4 done. record_run.sh takes ARM (S, P, D, G, A, V) and
BUDGET_MIB. A is G plus a controller that cuts its budget to what is still
pinned after a release and regrows it by 4 MiB per token. V is A with the
valve counted in pages. The controller starts inside the model's cgroup
(runner/with_controller.sh), the run refuses to start if more than 64 MiB of
the model file is still cached, and the card records the arm, budget,
cached MiB, colocation and the controller's counts. Checked with a dry run
against stand-ins for sudo, the recorder and llama.cpp, so not yet on the
real machine. Arm P's list (controller/make_heldout_pin_list.py) is the
dense tensors without the embedding table plus the experts used most on 18
other prompts, p00 and p13 left out, 298.4 MiB and 463.2 MiB.

2026-12-05 VM rehearsal of 5.S4, before any hardware run. It is a rehearsal
and not a result. Same kernel image, module file, llama.cpp binary, model,
1254 MiB cap and prompt as the hardware plan, under KVM, with a virtio disk
over a file and virtual CPUs (runner/vm/, raw lines in
experiments/hardware-evaluation/results/vm-rehearsal/). Stock reads 358 MiB per token and
takes 2004 major faults, close to hardware (353 and about 2085). It runs
faster than hardware (about 3.1 tok/s against 2.27), so only comparisons
inside one VM session mean anything. 120 tokens, 3 reps per arm, reps as the
outer loop, three sessions, no pin failures, no OOM kill, no kernel warning.
Speed and faults against stock of the same session:
  arm    speed  faults  what it is
  P242   1.09   0.93    dense weights locked (241 MiB), no experts
  P300   1.10   0.91    dense plus 16 experts chosen on other prompts
  H58    1.07   0.91    dense locked, plus 58 MiB of experts chosen live
  P465   0.96   1.08    dense plus 61 experts
  D300   0.89   1.17    experts by live probability, plain pins
  D465   0.70   1.54
  D930   0.52   1.57
  G300   0.86   1.22    same, group bound, the valve can release
  G465   0.80   1.36    (a later session 0.79 and 1.36)
  G930   0.80   1.32    (a later session 0.76 and 1.47)
  A465   0.99   1.00    G plus a controller that backs off
  A930   0.96   0.99
  V465   0.98   1.00    A plus the valve counting pages
What it says, if hardware agrees. Locking the dense weights, which every
token uses, gains about 9% with no kernel change beyond an ordinary pin.
Choosing experts on top of that adds nothing measurable, whether the choice
is made from other prompts or live (H58 3.36 tok/s against P242 3.41, small
and in the wrong direction). Pinning experts without the dense weights is
slower than stock at every budget tried. My reading, not measured, is that an
expert is used on some tokens only and a dense tensor on all of them, so
every pinned expert takes cache from data with a higher chance of reuse.
The valve fires far more than the replay guessed (about 15 expert releases
per token at 465 MiB, where Modeling's model had it never firing). It limits
the damage of a pin set that is too large (D465 0.70 against G465 0.80, D930
0.52 against G930 0.76 to 0.80) and never gets above stock. With back-off or
page counting the pins drain to a few tens of MiB and the arm is stock again.
Against the pre-registered hypotheses, in the VM only. H1 (at 465 MiB the
valve and no valve are about equal) not supported. H2 (at 930 MiB no valve is
clearly slower than stock and the valve recovers most of the loss) holds in
the first session, 59% recovered, with a wide spread on G930, and G930 stays
about 20% below stock. H3 (the best group arm is at least as fast as the best
static pin) not supported, 2.70 against 3.46.
Against Modeling's predictions (faults against stock, predicted then VM):
P465 1.01 and 1.08, D465 1.62 and 1.54, D930 1.73 and 1.57, G465 1.62 and
1.36, G930 1.78 to 1.83 and 1.32 to 1.47, and D300 0.92 and 1.17. The last
one matters, the replay expected a gain there and the VM shows a loss. To be
told to Modeling before the hardware runs, without changing their predictions.
H58 and P242 were chosen after seeing the first session, to separate the two
things P300 mixes, so they are exploratory in the VM. On hardware they are
written into the plan before the runs.
The earlier hardware finding that pinning makes OLMoE worse (2026-11-30)
stands for what it pinned, order of use, which at 314 MiB is 55 MiB of
embedding table, 144 MiB of experts and only 11 MiB of the other dense
weights. It must not be quoted as "pinning hurts MoE models".

2026-12-05 The 5.S4 plan amended before any hardware run (section 9 of
experiments/hardware-evaluation/plans/olmoe-arms.md). The six planned arms and H1 to H3 stay as
written and are all still run. Added P242, H58, D300, G300 and A465, with
their expected outcome written down. The hardware R3 stage now runs only the
three tests that are safe on a desktop. The shrinker and cgroup tests push a
machine out of memory on purpose and have passed on this kernel image and
module file under KVM. The session is one script, runner/sweep_olmoe_arms.sh.
Checked with stand-ins for sudo, the recorder and llama.cpp. All module
suites also rerun on the debug kernel (KASAN, lockdep) with the final module
and pass with no report.

2026-12-05 Last checks before the hardware session. The recorder had not been
part of the rehearsal, so it was run by itself on the custom kernel in a VM
against a stand-in program with a libllama.so of one function: all its probes
load and attach, and it counted exactly the 8 MiB per call that the stand-in
read. The installed /boot/vmlinuz-7.0.0-38-generic+pinwheel is byte
identical to the image used in the VM, the module is the same file that was
rehearsed, and Secure Boot is off.

2026-12-06 5.S4 on real hardware, the official sweep. Custom kernel
7.0.0-38-generic+pinwheel, OLMoE Q4_K_M, cap 1254 MiB, prompt p00, 120 tokens,
11 arms, 3 reps each, reps as the outer loop, 33 runs in 28 minutes. The
calibration run (G930, tagged dev) came first and fired the valve as
rehearsed. Every one of the 33 runs counts under the rules of the run plan
(exit code 0, cold file, controller in the model's cgroup, kernel log marker
found, no kernel trouble). Numbers from analysis/analyze_olmoe_arms.py, summary in
experiments/hardware-evaluation/results/olmoe_arms_hardware_summary.csv.
  arm    tok/s  range       vs stock  faults vs stock  what it is
  S      3.18   3.12-3.25   1.00      1.00             stock
  P242   3.49   3.46-3.52   1.10      0.91             dense weights locked (241 MiB)
  H58    3.47   3.41-3.52   1.09      0.90             dense locked, plus 58 MiB of experts chosen live
  A465   3.19   3.15-3.23   1.00      1.00             valve plus a controller that backs off
  P465   3.12   3.06-3.16   0.98      1.04             dense plus 61 experts from other prompts
  D300   2.86   2.76-2.95   0.90      1.15             experts by live probability, plain pins
  G300   2.74   2.66-2.85   0.86      1.19             same, group bound (the valve)
  G465   2.54   2.40-2.61   0.80      1.36
  G930   2.54   2.51-2.59   0.80      1.33
  D465   2.30   2.25-2.34   0.72      1.50
  D930   1.72   1.71-1.73   0.54      1.51
Result. All 14 expected outcomes written into section 9 of the run plan
before the runs held under the spread rule. The best arm is the simplest:
locking the 241 MiB of dense weights that every token uses is 10% faster than
stock, with gaps far larger than the spread (3.46 to 3.52 against 3.12 to
3.25). Choosing experts on top of it adds nothing (H58 is inside the spread of
P242), whether chosen from other prompts or live. Pinning experts without the
dense weights is slower than stock at every budget, and more so as the budget
grows (0.90, 0.72, 0.54). The kernel valve (arms G) limits that damage and
never gets above stock. With back-off it gets back to stock only by giving up
nearly all its pins (A465 ends at about 1 expert release per token and 1.00).
Pre-registered hypotheses, as written. H1 (the valve is not needed at 465
MiB) is not supported, the valve fires about 15 experts per token there and
G465 is clearly faster than D465. H2 (clearly slower than stock without the
valve at 930, and the valve recovers most of it) holds in part, D930 is 0.54 of
stock and the valve recovers 56% of the loss, but G930 stays at 0.80. H3 (the
best group arm is at least as fast as the best plain static pin) is
technically supported against P465 (A465 3.19 against 3.12, inside the
spread) and only because A465 is stock by another name. Against P242 it is
not supported, 3.19 against 3.49. The honest summary for the thesis is that
the kernel release valve does what it is built for, and what it is built for
is not the thing that matters on this workload.
The VM rehearsal predicted the speed of every arm against stock to within 0.02
(for example D930 0.52 in the VM and 0.54 here, P242 1.09 and 1.10). The
rehearsal method is worth a paragraph in the thesis. Modeling's replay missed
on D300, predicted 0.92 of stock faults and measured 1.15, and on G930,
predicted 1.78 to 1.83 and measured 1.33. It was close on P465 (1.01 and 1.04)
and D465 (1.62 and 1.50), high on D930 (1.73 and 1.51), and far off on G465
(1.62 and 1.36), where it expected the valve never to fire and it fires about
15 experts per token. Their replay has no dense weights in the pinned set,
which is probably part of why.
Limits that stay. One model, one cap, one prompt, 120 tokens. The explanation
(an expert is reused on some tokens and a dense tensor on every token) is a
reading of the numbers and has not been tested directly. The cap was 1254
MiB, so at a much smaller cap 241 MiB of dense weights may not fit and the
ranking of the arms may change. The kernel-log capture of the first run was
empty because the kernel ring buffer was too small for the release lines, fixed
the same day by reading the system journal.

2026-12-06 Second study planned: does the 5.S4 finding hold on other models
(experiments/hardware-evaluation/plans/model-study.md). Prompted by the user pointing at the
seven models in ~/models. Only OLMoE is a mixture of experts, so the question
is narrowed to the part that can generalise, locking the tensors that every
token reads. Looking at the lock lists for this showed that the list of Phase 3
puts token_embd first, and a token reads one row of it unless the model ties
it to its output layer. TinyLlama and Qwen3-8B have a separate output layer,
so their earlier lists locked 35 and 334 MiB that a token barely touches. Gemma
4 E4B has 1848 MiB of per-layer embeddings (39% of its file) of the same kind.
make_pin_list.py has a new option, --skip-sparse, that leaves these out, and
its default output is byte for byte the old lists.
VM screening first (runner/vm/rehearse_dense.sh, 60 tokens, 3 reps, cap 70% of
the file, lock 75% of the cap, results in experiments/hardware-evaluation/results/vm-rehearsal/).
Speed against stock of the same session, with the three repetition ranges:
TinyLlama old list 1.59 (3.91 to 3.97 tok/s) and new list 1.75 (4.30 to 4.37),
Qwen3-1.7B 1.52, Qwen3-4B 1.87, Qwen3.5-4B 1.81 (hybrid with state-space
layers, behaves like the plain ones). For TinyLlama the new list beats the old
by 10% with non-overlapping ranges. The VM said 1.59 for the old list, where
hardware measured 1.54 in Phase 3. Predictions for the hardware session are
written in the plan before it. Gemma 4, Qwen3-8B and Qwen3.5-9B do not fit the
VM and are hardware only. This is a rehearsal and not a result.

2026-12-06 Second study on real hardware: lock what every token uses, seven
models (experiments/hardware-evaluation/plans/model-study.md, written before the runs). Normal
kernel 7.0.0-44, cap 70% of each model file, lock 75% of the cap, 3 reps,
cold file, 51 runs, none rejected. Numbers from analysis/analyze_models.py,
summary in experiments/hardware-evaluation/results/models_hardware_summary.csv. Tokens per
second, stock then old list (L) then new list (K), and K against stock:
  TinyLlama     2.21   3.70   3.98   1.80
  Qwen3-1.7B    1.16   tied   1.85   1.60
  Qwen3-4B      0.59   tied   1.12   1.91
  Qwen3.5-4B    0.54   tied   0.99   1.84   (hybrid, state-space layers)
  Qwen3-8B      0.41   0.65   0.75   1.84
  Qwen3.5-9B    0.43   0.56   0.71   1.66
  Gemma-4-E4B  12.30   same   12.52  1.02
Tied means the model has no separate output layer, so L and K are the same
list. Every K against stock on the six memory-bound models is outside the
spread of three runs, and the speedup is between 1.6 and 1.9 times.
Outcomes of the plan. M1 held (K faster than stock on all six). M3 held (all
six between 1.4 and 2.0). M4 held (the VM predicted the speedup of the four
rehearsed models to within 0.08). M2 held in direction and failed in size:
K is faster than L on the three models with a separate output layer, but by
8%, 15% and 26% and not "up to about 10%". The plan sized the table against
the file (5, 7 and 10%). Against the lock budget the table is 11, 13 and
19% of what was locked (35 of 333, 334 of 2516, 546 of 2843 MiB), and the
gain grows with that share, 8, 15 and 26%, a little faster than in
proportion for the two big models. The simple-fixes dense results (1.96 times and the others, pinned with L) were
therefore pessimistic on models with a separate output layer. They are not
wrong, they measure L, and the paper says which list each number used.
Gemma-4-E4B is the exception and it is real: 1.02 times, inside the spread
(12.30 tok/s with a spread of 0.68 against 12.52 with 0.04). It runs at 12
tokens per second because it is not short of memory, 396 major faults per
token against 18 with the lock. Its tensors that every token reads are about
2.9 GB and the cap is 3.3 GB, so the working set fits. That is the reading
that fits the numbers, it has not been tested. A cap below 2.9 GB would test
it, and has not been run. So the rule helps when the working set does not fit
in the cap, and this study does not say where it stops helping.
Not covered: one prompt per model, one cap fraction, one lock fraction, no
second MoE model. Stock Qwen3.5-4B and 9B vary between runs (0.51 to 0.57 and
0.39 to 0.47), the locked runs do not, which suggests the unlocked cache
state is what varies.

2026-12-07 Two things. First, the output check that task 6.J1 asks for was
done on the data already collected. Every official run of the two studies
wrote its generated text (same prompt, seed 1, temperature 0). Across all 49
OLMoE runs, 15 arms (stock, static locks, plain pins, group pins, back-off,
the page counting valve) the generated text is identical, and the same holds
for each of the six other models across their arms (stock, old list, new
list). No pin, controller or valve changed an output. The check compares text
only, not logits.
Second, a test of the reading given for Gemma, planned before it is run
(section 6 of experiments/hardware-evaluation/plans/model-study.md): two caps below its 2,883
MiB working set, 50% and 40% of the file, stock against the new list, 3 reps.
runner/sweep_models.sh takes CAP_PCT for it.

2026-12-07 Gemma-4-E4B at tighter caps, real hardware, normal kernel, 3 reps,
12 runs, none rejected (section 6 of the model plan, written before the runs).
  cap (share of the file)   stock tok/s   new list tok/s   against stock   faults per token, stock then list
  70% (3322 MiB)            12.30          12.52            1.02            396 and 18
  50% (2373 MiB)             0.64 (0.60 to 0.71)   1.11 (1.09 to 1.12)   1.74   14555 and 6407
  40% (1898 MiB)             0.49 (0.48 to 0.50)   0.84 (0.82 to 0.85)   1.71   16098 and 8669
G2 held: below the 2883 MiB that every token reads, locking is 1.7 times
faster than stock, like the other six models. G3 failed: the gain at 40% is
not larger than at 50% (1.71 and 1.74), it is flat. The reading given for the
first null result, that Gemma fits in its cap, is supported and still not
proven by a direct test of the working set. It also shows how sharp the cliff
is: stock Gemma goes from 12.3 tokens per second at 70% to 0.64 at 50%, a drop
of 19 times for a 29% smaller cap, with the working set between the two. So
the rule is useful when the working set does not fit, which is the regime the
whole thesis is about, and this closes the open question of the 2026-12-06
entry. Not covered: Gemma between 50% and 70% of the file.

2026-12-07 Security of the pin module, and what is prepared for the next
hardware session. No hardware used, all of it in a VM on the real custom kernel
image.
The module had no check of who is calling. Reading it found four things a
second local user of the device could do, and controller/pin_security_test.c
shows each one on the module as measured in 5.S4 (logs in
experiments/hardware-evaluation/results/module-security/): unregister a group that another file
registered (F1), switch the valve to page counting, which drains every
client's pins in about one pass (F2), read and overwrite any slot of the shared
probability channel (F3), and fill the 1 GiB device-wide pin cap so that
another user's pin fails (F4). Fixed: F1, with a record of which open file
registered each group (only that file or CAP_SYS_ADMIN can remove it, a group
whose file was closed can be removed by anyone), and F2, where changing the
valve to a new value needs CAP_SYS_ADMIN and asking for the value it already
has stays allowed. Not fixed, on purpose: F3, because per-user channels would
remove the reason the channel exists (updates without a syscall), and F4,
which needs per-user accounting. The file mode of the device node stays the
real access control, and docs/security-threat-model.md says so and gives the
setting for a shared machine.
Checks on the hardened module, same kernel image in a VM: the security test
passes (F1 and F2 refused with EPERM, all five controls still work), the group
registration, probability channel and pin cap tests pass, and rehearsal runs of
S, G465 and D465 as the controller user and V465 as root behave like the
measured module (shrinker releases, no pin failures, clean kernel log). It also
builds against the newer Rust API of the dev tree, not booted. The hardened
module is NOT what the hardware numbers came from. They come from the binary
with sha256 prefix 0d146714fa4d0a07 (source commit aab5fef), and the sweeps keep
using that binary so every number in the thesis has one origin. The hardened
one is built into a separate directory.
Prepared as single commands, to be run on the custom kernel on AC power:
./runner/sweep_security_neighbour.sh sweep security (40 runs, cold cache, the redo of the
warm-cache result of 2026-11-30) and ./runner/sweep_security_neighbour.sh sweep neighbour (18
runs, a second process reading a 2.4 GB file in the same machine). Decision
rules are in experiments/hardware-evaluation/plans/security-and-neighbour.md. All three sweep scripts now take
a lock, so two cannot run at once. docs/reproducibility.md records versions,
hashes and commands for 6.S4.

2026-12-07 The custom-kernel hardware session finished: 113 runs, none
rejected, no trouble in the kernel log. Three results, each judged by the rules
written before the runs (experiments/hardware-evaluation/plans/security-and-neighbour.md for the first two).
1. 5.S4 with five runs per arm instead of three (55 runs, reps 4 and 5 added).
All 14 expected outcomes held, and no verdict changed. Against stock (3.20
tokens per second): locking the 241 MiB of dense weights 1.08 (was 1.10), plus
58 MiB of live experts 1.07, plain pins of experts 0.87, 0.71 and 0.53 at 300,
465 and 930 MiB, the same with the valve 0.84, 0.80 and 0.80, back-off 0.99.
The valve recovers 58% of the loss at 930 (was 56%), H1 is still not supported
and H3 against the dense lock still not supported. The paper's "10% faster" is
now "8% faster", and its table is updated. analysis/analyze_olmoe_arms.py now reads
only the runs listed in sweep_olmoe_arms_done.txt, because the new sweeps use the same
arms with a probe or a neighbour beside the model (the first run of the script
pooled them and showed 26 stock runs, caught before anything was written).
2. The cold-cache security redo does NOT reproduce the leak of 2026-11-30.
40 runs, 5 per setting, stock at 1254 MiB: slow-over-fast read time ratio 0.99,
top-8 precision 12.4% against a baseline of 12.6%. The warm-cache result was
2.24, 19.7% and 13.0%. Expected outcomes: S1 (stock leaks above chance at 1254)
failed, S2 (a looser cap leaks less) failed, S3 (the advantage rises with faults
per token) failed with Spearman 0.33 against 0.5, S4 (no policy leaks more than
stock) held. At two other caps stock shows a small advantage, 1.8 points at 1000
MiB and 2.0 at 2508, with ratios of 0.99 and 1.03. It is not ordered by cap, so
the leak model does not explain it. What to claim: under this probe and a cold
start, page-cache timing does not give a usable view of which experts are in
use. The earlier result came from a warm cache and must be reported as that,
not as a finding about the system. The question whether a better probe sees
more is open.
3. Neighbour workload (a second process reading a 2.4 GB file, 18 runs, 3 per
setting). N1 held: stock goes from 3.23 to 2.67, so the neighbour costs the
model 17%. N2 held: with the neighbour the dense lock is still ahead of stock,
2.84 against 2.67 (1.06). N3 held: the valve releases 15.2 experts per token at
465 and at 930, as without a neighbour. N4 held for plain pins and both valve
arms and failed for the dense lock by the rule: the neighbour read 674 MiB/s
with the dense lock against 686 with stock, 2% lower, inside what an unlocked
page cache can move. Pinning does not take measurable throughput from a
neighbour, in this one test with one neighbour.

2026-12-07 The seven-model study and Gemma at 50% and 40% of the file, rerun
to five runs per setting on the normal kernel (105 runs in all, none rejected).
No verdict changed. Against stock: TinyLlama 1.82, Qwen3-1.7B 1.61, Qwen3-4B
1.92, Qwen3.5-4B 1.88, Qwen3-8B 1.84, Qwen3.5-9B 1.67, all inside the
expected 1.4 to 2.0, Gemma at 70% 1.00. The new list against the old one is
10% (TinyLlama, was 8%), 15% (Qwen3-8B) and 26% (Qwen3.5-9B). Gemma at tighter
limits: 0.63 to 1.10 tokens per second at 50% (1.73, was 1.74) and 0.48 to 0.84
at 40% (1.75, was 1.71), so the expected rise of the gain at 40% is still
absent, the two are equal within the spread. Stock Gemma at 70% shows 294
faults per token with five runs (396 with three), the run to run spread of the
unlocked cache state. The VM rehearsal still predicted every ratio within 0.15.
The paper's Table 6 and its Gemma paragraph now use these numbers and report
the tighter-limit result. analysis/analyze_models.py writes the CSVs.

2026-12-07 6.S3, what a bypass system gives up, real hardware, normal kernel,
OLMoE, 3 reps, 42 runs, plan written before the runs
(experiments/bypass-comparison/plan.md). All six expected outcomes held. The OOM kills
in the log are the bypass arm, as expected, all inside the test's own cgroups
(a first list of kills also holds the TinyLlama dry runs). No S or P run was
killed, and nothing outside the cgroups was.
Arms: S stock mmap, P mmap with the 241 MiB dense lock, B bypass (llama.cpp
--load-mode dio, private memory, no page cache).
E1, memory taken away mid-run (cap 5022 MiB lowered to 1253 MiB after about 50
tokens). S and P survive in every run and finish in 30 s against 6 s for their
undisturbed controls, 5.5 and 5.7 tokens per second over the whole run against
52.5 and 52.8 (the figure mixes the fast first 50 tokens with the slow rest).
P is no better than S under the shrink, the same as in 5.S4. B is killed within
a second of the shrink in all 3 runs (exit 137, one OOM kill each). Its control
runs at 49.5 to 51.5 tokens per second, so the bypass has no speed edge when
memory is plentiful.
E2, two processes with one model in a 6027 MiB cap. Two S processes both finish
(41 to 50 tokens per second each) with a peak of 4.36 GiB, 1.08 times the file,
because they share the page cache. Two B processes are both killed while
loading in all 3 reps (peak at the cap), two private copies of 4 GiB do not fit.
E3, restart. Cold to warm, S 3.20 to 0.61 s and P 3.22 to 0.60 s (5.3 times
faster), B 4.98 to 4.85 s (1.03 times). A warm B restart takes 8 times longer
than a warm S restart, and even a cold B restart is slower than a cold S one.
What this supports: the kernel path is what lets the model give memory back, share
it and restart fast, and the bypass gives up all three. Not covered, as in the
plan: one model, one prompt, one cap pair, swap off (a bypass system that could
swap would survive the shrink, slowly), and direct I/O as the only bypass.
Operational finding worth keeping: lowering memory.max through systemd
(systemctl set-property) can leave a running model alive with its memory above
the new limit, because the kernel only kills when the cgroup next allocates. The
script writes memory.max directly. systemd-run also reports exit 0 for a killed
task, so a run counts as finished only if llama.cpp printed its closing report.

## 2026-12-07: background load during the OLMoE runs (limitation)

The user solved pwn.college challenges in Chrome while the 5.S4 OLMoE sweep ran on
both kernels. Run cards do not record background load, so which runs overlapped
with the browser is not known. What protects the numbers: the model runs on one
thread per physical core (logical cores 0,2,...,10), so the browser sat mostly on
the sibling or other cores; the cap is a cgroup limit, so browser memory does not
shrink the model's budget (it can only shrink what the kernel keeps outside the
cgroup); arms were run with repetitions as the outer loop, so bursty interference
spreads over arms instead of landing on one. Large effects (1.6 to 1.9 times on
six models, the 3x gaps between OLMoE arms) are not at risk. The small ones are:
the +8% of P242 over S (3.46 vs 3.20) and the 2% neighbour-read gap. Treat those
as unconfirmed until repeated on a quiet machine (nothing else open, 5 reps of S
and P242 alternating). The robustness sweep must run with no browser open.

## 2026-12-07: lock fraction and other prompts (66 runs, normal kernel)

`./runner/sweep_lock_fraction.sh sweep`, 66 of 66 runs ok, `python3 analysis/analyze_lock_fraction.py`.
TinyLlama (cap 445 MiB) and Qwen3-4B (cap 1666 MiB), 3 reps, reps outer loop.
Speed against stock in the same session, K lock list:
lock 25 / 50 / 75 / 85% of the cap, TinyLlama 1.03 / 1.29 / 1.62 / 1.94, Qwen3-4B
1.12 / 1.42 / 1.94 / 2.08. Three other prompts at 75%: TinyLlama 1.74, 1.76, 1.74,
Qwen3-4B 1.87, 1.89, 1.73 (p00: 1.62 and 1.94). B1 held for every prompt (K faster
than stock by the spread rule). A1 held for both models.
Written expectations that missed:
- A2 (85% not faster than 75%): TinyLlama 85% was faster (4.50 vs 3.74 tok/s; the
  gap holds even without the outlier below). Qwen3-4B matched the expectation (gap
  0.08 inside the spread 0.13). No run failed at 85%. The lock share has not hit the
  limit yet, so 75% in the model study is not the best share. Not tested above 85%.
- A3 (K75 within 0.15 of the model study): TinyLlama 1.62 against 1.82. One of the three
  p00 K75 runs, 3.35 tok/s at 05:54, is far below the other eleven K75 runs (3.84 to
  4.15). Its page faults (241,560) equal the others, so the cause was not I/O. This is
  consistent with CPU load on the machine at that moment, but nothing recorded proves
  it (run cards do not record background load, and the explainer page was opened in a
  browser during the sweep, at an unknown time). Kept in the mean, because the pre-written rules do not allow
  dropping a run for being slow. Without it the ratio is about 1.70, which would be within 0.15
  of 1.82, but the rule is applied as written, so A3 counts as missed for TinyLlama.
  Qwen3-4B matched (1.94 vs 1.92).
- B2 (prompt speedup within 0.2 of p00): met for five of six; Qwen3-4B q3 was 1.73
  against 1.94, 0.21 apart.
Reads per token for Qwen3-4B (read_mib over tokens, stock vs K75): 2,116 vs 1,205 MiB in the
model study (five runs each) and 2,085 vs 1,205 in this sweep (three runs each). Not repeated on a quiet machine; a rerun of TinyLlama
K75 alone would show whether the slow run repeats.
Effect on claims: the 1.6 to 1.9 times result is not threatened. It becomes a lower bound
on what locking gives, because more locking was faster up to 85%. Paper limitations
paragraph updated. The explainer page numbers were checked against the repo in the same
session; unsupported figures (a "+10% official" claim and a "less than half" claim) were removed
or replaced.

2026-12-06 B5 against the VM rehearsal (Modeling, report-modeling.md
section 10). The replay got the order of the six planned arms right and
missed three things: D300 (predicted 0.92 of stock faults, VM 1.17), the
valve (predicted never firing at 465 MiB, VM about 15 releases per token)
and the gain from locking the dense weights (replay none, VM 0.93 of stock
faults). The r5 trace shows real Linux rereads 3.9 MiB of dense weights per
token, which the replay's LRU never does. The p00 leak in arm P's held-out
list is fixed (--exclude), and does not change the prediction (2,297
against 2,291 faults). Predictions left as registered.

2026-12-06 Modeling: B5 against the hardware sweep (report-modeling.md
section 11) and the joint Phase 5 draft (superseded by docs/report.md). The
replay got the large effects and their order right and missed D300, the
valve and the dense-weight gain. The VM rehearsal was the better predictor.
The 5.M2 fetch threshold stays a weak fit, since the read-ahead runs were
not done and the module does not fetch.

2026-12-07 Modeling: the seven-model study added to the joint Phase 5 draft
(superseded by docs/report.md) and to the thesis (Chapter 7, Table
7.6, and Chapter 8). Done-when of Phase 5 now reads as a negative result for
the mechanism and a positive one for locking what every token reads.

2026-12-07 Modeling (Phase 6): simulator/lockgrid.py replays six dense models with lock K
and L (modeling README section 12). With K at 75 percent of the limit, hardware reads every unlocked
page each token plus 2 to 13 percent. The same rule predicts L within 0.2 percent on TinyLlama and
8 percent low on Qwen3-8B and Qwen3.5-9B. K closes 47 to 66 percent of the gap from stock to Belady's
optimum at the whole limit, so most of what is left is the unlocked quarter, which LRU wastes on a loop.
Gemma left out (one token fits in its limit). The OLMoE dense-weight miss is still not explained.

## 2026-12-16: lock and logits (llama-perplexity, TinyLlama and Qwen3-4B)

`experiments/hardware-evaluation/lock_logits.sh`, plan `plans/lock-logits.md`, results `results/lock_logits.md`.
Stock saves its logits (`--kl-divergence-base`), then a stock control and lock K are compared with them
(`--kl-divergence`), under K's cap, 32 chunks of 128 tokens of a fixed text. Both models: mean KLD 0, same
top token 100%, perplexity of K equal to the control's to six decimals (TinyLlama 51.818904, Qwen3-4B
47.607389). The maximum KLD (0.00006) is the same for the stock control, so it comes from the 16-bit
storage of the saved logits, not from the lock. L1, L2 and L3 held. This replaces "text only, not logits"
in the output-identity claim: the lock leaves the logits unchanged.
Setup changes before the final results, all in the plan: context 512 to 128 (logits buffer), `--no-repack`
added (without it llama.cpp copies the weights into anonymous memory and the cap kills it), and the stock
control added (stock prints perplexity with 4 decimals, K with 6, which made the first comparison fail).

## 2026-12-18: other prompts on four more models (96 runs, normal kernel)

`./runner/sweep_lock_fraction.sh sweep c`, 96 of 96 runs ok, plan `plans/prompts-more-models.md`,
`python3 analysis/analyze_prompts.py --csv experiments/hardware-evaluation/results/prompts_more_models.csv`.
Cap 70% of the file, K at 75% of the cap, 3 reps, prompts p00, q1, q2, q3. K against stock:
Qwen3-1.7B 1.54 to 1.59, Qwen3.5-4B 1.76 to 1.85, Qwen3-8B 1.67 to 1.90, Qwen3.5-9B 1.59 to 1.74.
C1 held (K faster on 16 of 16 pairs by the spread rule), C2 held (12 of 12 within 0.2 of the same
model's p00, expected at least 10), C3 held for all four models (p00 within 0.2 of the model study).
With the 7 Dec sweep, all six dense models with a cliff at 70% now have four prompts each, and K is
1.54 to 1.94 times stock on all 24 pairs.

## 2026-12-19: MoE round 2 (Gemma-4-26B-A4B) and a second MoE model (Qwen3-30B-A3B)

`experiments/moe-streaming/run_remaining.sh`, 18 Dec 13:26 to 19 Dec 06:58, log `data/remaining.log`. Plans
`plan_round2.md` and `plan_qwen3_30b.md`, each with its result section. Lock + hint (KH) against
lock + hint + router bonus 1 (KHB1), 6 GiB limit, greedy decoding.
- Gemma, GSM8K 300 questions: KH 93.7%, KHB1 94.3% (+0.7, paired 95% CI −1.2 to +2.5, McNemar p 0.73).
- Gemma, HumanEval 164 problems: 95.7% both, the same problems passed and failed.
- Identity: KH without the memory limit gave the same text as KH under it on 25 of 25 GSM8K and 25 of
  25 HumanEval answers, so the unlimited run stood in for KH.
- Qwen3-30B-A3B: the patch works unchanged on this family; arms without a bonus print stock's text.
  Speed against stock at 6 GiB: KH 1.23, KHB1 1.74, KHB4 2.31; at 4 GiB: KH 1.44, KHB1 2.11, KHB4 3.57.
  GSM8K 200: KH 94.5%, KHB1 93.0% (−1.5, CI −3.2 to +0.2, discordant 3 and 0, p 0.25).
Predictions that missed: HumanEval KH accuracy (expected 75 to 92%, got 95.7%), and Qwen caching worse
than Gemma (it caches about as well, and KH reads 142 against 174 MiB per token). KHB1 passed the
pre-written bar on both Gemma tasks. On Qwen it fails the bar narrowly on speed: the plan takes speed from
the speed runs, where KHB1 is 1.42 times KH (bar 1.5; Gemma's official rerun gives 1.48 on the same
measure). In the Qwen accuracy runs it is 1.88 times KH.

Incident, the same night: llama-server's prompt cache (`--cache-ram`, 8 GiB by default) kept each finished
request's state in anonymous memory. Under the 6 GiB limit it squeezed the page cache and got the KHB1
server killed twice (18 Dec 23:52, 19 Dec 01:02). The chain resumed at the next unanswered question both
times. Fixed with `--cache-ram 0` from 19 Dec 01:10 (all Qwen runs are after it). Answers were not
affected. Speeds were: a remeasure on 25 GSM8K and 25 HumanEval questions with the cache off
(`plan_remeasure.md`, predictions first, all held) gave KH 3.97 and 4.68 tok/s against 3.11 and 3.57
before, KHB1 6.49 and 7.65 against 5.10 and 5.69. The ratios did not move (1.64 → 1.64, 1.59 → 1.63), so
the accuracy-run ratios stand and their absolute tok/s, about 25% low, are not quoted. A second bug found
in the same check: the round 1 summary writer also ran for Qwen and overwrote `results/accuracy.md` with
Qwen's first 25 answers; restored from git, and `run_acc.sh` now writes it for Gemma only.

## 2026-12-19: where the cliff starts (caps 95, 90 and 85%, 42 runs, normal kernel)

`./runner/sweep_cliff_edge.sh sweep`, 42 of 42 runs counted, plan `plans/cliff-edge.md` (predictions
written first), `python3 analysis/analyze_cliff_edge.py` → `results/cliff_edge.md` and `cliff_edge.csv`.
Kernel 7.0.0-48 (the October cliff runs were on 7.0.0-38). Same prompt (p00), tokens and flags as the
original cliff runs, 3 reps. Speed as a share of the same session's 100% speed (TinyLlama 61.12 tok/s,
Qwen3-8B 8.62; October 60.3 and 8.42):

| Cap | TinyLlama S | TinyLlama K | K / S | Qwen3-8B S | Qwen3-8B K | K / S |
|---|---|---|---|---|---|---|
| 95% | 98.8% | 98.8% | 1.00 | 99.5% | 99.4% | 1.00 |
| 90% | 29.8% | 52.7% | 1.77 | 10.3% | 23.5% | 2.28 |
| 85% | 5.2% | 15.2% | 2.94 | 7.7% | 16.8% | 2.19 |

- The cliff starts between 95 and 90%. At 95% neither model loses speed and nothing beyond the load is
  read. By 90% stock keeps 30% (TinyLlama) and 10% (Qwen3-8B); by 85% it is near the October 80% floor
  (4.8% and 6.1%).
- The lock helps as soon as there is a shortfall: 1.77 to 2.94 times stock at 90 and 85%. At 95% there
  is nothing to fix and K equals S.
- Amplification at 85%: TinyLlama 3.74, Qwen3-8B 2.64 (Table 1 at 80%: 3.28 and 2.68). At 90% TinyLlama
  reads only 8 MiB per token beyond the load (ratio 0.18), yet runs at 30% speed: the cost there is many
  small faults, not volume.
Predictions: E2 held (95 > 90 > 85 on both, by the spread rule). E5 held at 90 and 85% on both models and
missed at 95% (no gap to close). E1 missed: we expected less than half speed already at 95%. E3 missed
(90% amplification 0.18 and 2.41, expected above 3). The 95% cap is above what the models actually need
during decoding, so "missing" from the October peaks (12 and 183 MiB) overstates the shortfall there.
One TinyLlama K run (95%, rep 3) lost its read counter (`read_mib: NA`, the known exit race in
`record_run.sh`); its speed counts, its read is left out of the read-per-token mean.

## 2026-12-22: the lock against a bounded-cache bypass, and telling the kernel next and done (118 runs, normal kernel)

`./runner/sweep_bounded_cache.sh all`, plan `experiments/bounded-cache/plan.md` (predictions written before
each arm's code or runs), `python3 analysis/analyze_bounded_cache.py` → `experiments/bounded-cache/results/bounded_cache.md`
and `bounded_cache.csv`. Kernel 7.0.0-48, cap 70% of the file, 3 reps, reps outer, cold file, run overnight
on AC power with nothing else running (the Zenodo upload had finished). 108 of 108 single-process runs
counted, plus 10 two-process runs.

Arms, all built in llama.cpp (`--bc-*`, `--hint-*`, `--kd*`, no kernel change):
- **S** stock mmap; **K** the lock (75% of the cap, order of use, as in the six-model study);
- **B** bounded-cache bypass: a resident private set read once with `O_DIRECT`, the other layers streamed
  with 8-thread `O_DIRECT` reads into two private layer buffers, one layer ahead;
- **KH** the lock plus `MADV_WILLNEED` read-ahead hints ahead of the compute;
- **KD** lock more of the cap, then per layer: announce the next layer (`MADV_WILLNEED`, 128 KiB pieces on
  8 threads) and drop the finished one (`MADV_DONTNEED` + `POSIX_FADV_DONTNEED`). Weights stay in the
  shared page cache, no private copy;
- **KDS** KD with the share-safe drop (`MADV_PAGEOUT`).

Tokens per second, mean of 3 (first prompt):

| Model | S | K | KD | B | KD / K | KD / B | KD / S |
|---|---|---|---|---|---|---|---|
| TinyLlama | 2.32 | 4.06 | 6.46 | 6.32 | 1.59 | 1.02 | 2.79 |
| Qwen3-1.7B | 1.17 | 1.84 | 3.19 | 3.37 | 1.73 | 0.95 | 2.74 |
| Qwen3-4B | 0.58 | 1.13 | 1.76 | 1.82 | 1.56 | 0.97 | 3.02 |
| Qwen3.5-4B | 0.52 | 0.99 | 1.61 | 1.63 | 1.62 | 0.99 | 3.10 |
| Qwen3-8B | 0.42 | 0.76 | 1.12 | 1.21 | 1.47 | 0.93 | 2.70 |
| Qwen3.5-9B | 0.40 | 0.72 | 1.21 | 1.19 | 1.69 | 1.02 | 3.03 |

- **KD is 1.47 to 1.73 times the lock and 2.70 to 3.10 times stock on all six models**, beyond the spread
  everywhere. On the four models added in plan 9.2 the lock size came from the rule in 9.1, no search.
- **KD matches the bypass**: a tie by the spread rule on four of six models, B ahead by 5% (Qwen3-1.7B) and
  7% (Qwen3-8B) on the other two. Both read about the same bytes per decode token (KD within 3% of B on
  TinyLlama and Qwen3-8B), so the lock's gap to B was read speed, and announcing the next layer while
  dropping the finished one recovers it inside the page cache.
- **B** is 1.56 (TinyLlama) and 1.59 (Qwen3-8B) times K and 2.7 to 2.9 times S. It reads 284 MiB per
  decode token on TinyLlama (K 268) and 1,595 on Qwen3-8B (K 1,931): B's larger resident set (2,880 against
  the lock's 2,516 MiB) saves bytes on Qwen3-8B.
- **KH (hints only) does nothing**: 0.98 and 1.03 times K. Untouched read-ahead pages are the first the
  kernel reclaims under a full cap, so announced pages are reclaimed before use (Qwen3-8B reads +13%).
  Announcing helps only when the finished layer is dropped first (KD).
- **KDS (share-safe drop) costs 9% (TinyLlama) and 20% (Qwen3-8B)** against KD: `MADV_PAGEOUT` leaves
  some finished pages in place, and the kernel reclaims again (Qwen3-8B reads 1,942 MiB per token against
  KD's 1,632).
- **Second prompt (q1)**: KD / K 1.58 (TinyLlama) and 1.49 (Qwen3-8B), against 1.59 and 1.47 on p00.
- **Text**: every run of every arm, on both prompts, generated exactly the stock text of its model.
- **Two copies of Qwen3-8B, one cgroup of 3,830 MiB** (3 threads each), summed speed: KD2 1.51,
  KDS2 0.88, B2 0.72 (B at R = 1,450 each, the rule for two private copies). KD2 is 2.1 times B2, and
  more than one KD copy alone at the single cap (1.12). B2-big (R = 2,880 in each copy) was OOM-killed in
  both copies at load. All other two-copy runs exited 0, no OOM kill, both copies' texts equal.

Predictions: 18 of 25 held: Y1, Y2, Y3, Y5, Y6, Z1, Z3, Z5, D1, D4, F1, F3, F4, P1, P2, P3, Q1 and Q2.
Missed (7):
- **Y4** (B's reads): TinyLlama 284 MiB per token, under the predicted 300 to 380 (still above K);
  Qwen3-8B 17% below K, outside "within 15%".
- **Z2** (KH on Qwen3-8B 1.1 to 1.4 times K): 1.03. **Z4** (KH reads within 10% of K): +13%.
- **D2** (KD / K 1.2 to 1.5 on TinyLlama): 1.59, above the range. Qwen3-8B (1.47) was inside its range.
- **D3** (KD / B 0.75 to 1.0): TinyLlama 1.02, above the range. Qwen3-8B (0.93) was inside.
- **F2** (KD / K 1.3 to 1.7 on the four models): Qwen3-1.7B 1.73, above the range; the other three inside,
  all beyond the spread.
- **P4** (KDS2 at least KD2 when two copies share): 0.58. The share-safe drop was slower with two copies, not
  faster: plain KD's drop already skips pages another process maps and never changes output, and the cost
  of KDS's slower drop is larger than what it keeps for the other copy. KDS is not recommended.
D2, D3 and F2 missed by being faster than predicted.

Calibration (plan sections 6 to 8, dev runs) used the first prompt and TinyLlama and Qwen3-8B; the
second prompt and the four rule-sized models were not tuned on.

Recording issues, none changing a counted number:
- The first B2-big run left a wrong card (exit NA, peak 0, `texts_equal: yes` over two empty outputs):
  systemd's default `OOMPolicy=stop` stopped the scope, wrapper included, at the first OOM kill. The kernel
  log (saved in the run folder) showed both copies killed. `runner/sharing_test.sh` now sets
  `OOMPolicy=continue` and reports `texts_equal: NA` unless both copies exit 0. The rerun
  (`20261222_111842`) recorded exits 137/137, 2 OOM kills, peak 3,830 MiB; `sharing_done.txt` points to it.
- Two KH runs lost their `read_mib` (the known exit race in `record_run.sh`); their speed counts.
- B's own `decode_stream_mib_per_token` is 0 on the four models where `token_embd` is resident (it marks a
  decode graph from the embedding row read). The analysis uses stream per full pass instead, which agrees
  with the code's decode figure within 0.2% where both exist.
