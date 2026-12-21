#!/usr/bin/env python3
"""Scores controller/expert_cache_probe.c's output against the ground-truth
routing from llama-completion --log-experts (controller/expert-log.patch).

For every non-warmup row in experts.csv, finds the probe round for that
layer at or after the row's timestamp, and compares the probe's resident
set against the true expert_ids: precision = correct / resident, recall
= correct / 8. Also reports the same comparison against a random OTHER
row's probe sample, to separate "the probe tracks this token" from "most
experts are usually resident anyway" (docs/research-log.md, 2026-11-30).

Usage:
  python3 controller/score_expert_probe.py probe.csv experts.csv
"""
import csv, sys, random
from bisect import bisect_left

probe_path, experts_path = sys.argv[1], sys.argv[2]

# probe[layer] = sorted list of (timestamp_ns, mask_int)
probe = {l: [] for l in range(16)}
with open(probe_path) as f:
    next(f)
    for line in f:
        ts, layer, mask_hex = line.rstrip('\n').split(',')
        probe[int(layer)].append((int(ts), int(mask_hex, 16)))
for l in probe: probe[l].sort()

ts_list = {l: [t for t, _ in probe[l]] for l in range(16)}

def mask_at_or_after(layer, t):
    lst = ts_list[layer]
    i = bisect_left(lst, t)
    if i >= len(lst):
        i = len(lst) - 1
    return probe[layer][i][1]

rows = []
with open(experts_path) as f:
    r = csv.DictReader(f)
    for row in r:
        if row['phase'] == 'warmup':
            continue
        rows.append(row)

random.seed(0)
precisions, recalls = [], []
rand_precisions, rand_recalls = [], []
n = 0
for row in rows:
    layer = int(row['layer'])
    t = int(row['timestamp_ns'])
    true_experts = set(int(x) for x in row['expert_ids'].split())
    mask = mask_at_or_after(layer, t)
    resident = set(k for k in range(64) if mask & (1 << k))
    if not resident:
        continue
    hit = len(resident & true_experts)
    precisions.append(hit / len(resident))
    recalls.append(hit / len(true_experts))

    # baseline: same layer's mask, but from a random OTHER row's probe timestamp,
    # i.e. "what if you just guessed the resident set for a random different moment"
    other = random.choice(rows)
    while other is row:
        other = random.choice(rows)
    mask2 = mask_at_or_after(layer, int(other['timestamp_ns']))
    resident2 = set(k for k in range(64) if mask2 & (1 << k))
    if resident2:
        hit2 = len(resident2 & true_experts)
        rand_precisions.append(hit2 / len(resident2))
        rand_recalls.append(hit2 / len(true_experts))
    n += 1

def mean(x): return sum(x) / len(x) if x else float('nan')

print(f"non-warmup rows scored: {n}")
print(f"mean |resident set| per sample: {mean([bin(mask_at_or_after(int(r['layer']), int(r['timestamp_ns']))).count('1') for r in rows]):.1f} of 64")
print(f"probe vs TRUE routing   -> precision {mean(precisions)*100:.1f}%  recall {mean(recalls)*100:.1f}%")
print(f"probe vs RANDOM moment  -> precision {mean(rand_precisions)*100:.1f}%  recall {mean(rand_recalls)*100:.1f}%  (same probe data, wrong timestamp: isolates real signal from 'experts are just usually resident')")
print(f"chance baseline (uniform random 8 of 64): recall {8/64*100:.1f}%")

# decode only, since prefill tokens share a batch
decode = [r for r in rows if r['phase'] == 'decode']
dp, dr = [], []
for row in decode:
    layer = int(row['layer']); t = int(row['timestamp_ns'])
    true_experts = set(int(x) for x in row['expert_ids'].split())
    mask = mask_at_or_after(layer, t)
    resident = set(k for k in range(64) if mask & (1 << k))
    if resident:
        hit = len(resident & true_experts)
        dp.append(hit/len(resident)); dr.append(hit/len(true_experts))
print(f"decode-only ({len(decode)} rows) -> precision {mean(dp)*100:.1f}%  recall {mean(dr)*100:.1f}%")
