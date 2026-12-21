#!/usr/bin/env python3
"""Scores controller/expert_timing_probe.c's output against the ground-truth
routing from llama-completion --log-experts (controller/expert-log.patch).
This one: mean latency, true vs false experts.

Usage:
  python3 controller/score_timing_probe.py timing.csv experts.csv
"""
import csv, sys
from bisect import bisect_left

timing_path, experts_path = sys.argv[1], sys.argv[2]

# per layer: sorted list of (timestamp_ns, frozenset(true_expert_ids)), decode only
truth = {l: [] for l in range(16)}
with open(experts_path) as f:
    for row in csv.DictReader(f):
        if row['phase'] != 'decode':
            continue
        truth[int(row['layer'])].append((int(row['timestamp_ns']), frozenset(int(x) for x in row['expert_ids'].split())))
for l in truth: truth[l].sort()
truth_ts = {l: [t for t, _ in truth[l]] for l in range(16)}

def true_set_at(layer, t):
    lst = truth_ts[layer]
    if not lst: return None
    i = bisect_left(lst, t)
    if i >= len(lst): i = len(lst) - 1
    elif i > 0 and (lst[i] - t) > (t - lst[i-1]):
        i -= 1  # nearest, not just "at or after", since timing reads are free-running
    return truth[layer][i][1]

sum_true, n_true = 0, 0
sum_false, n_false = 0, 0
sum_true_sq, sum_false_sq = 0, 0

with open(timing_path) as f:
    next(f)
    for line in f:
        parts = line.rstrip('\n').split(',')
        if len(parts) != 4: continue
        ts, layer, expert, lat = parts
        layer = int(layer); expert = int(expert); lat = int(lat)
        ts_set = true_set_at(layer, int(ts))
        if ts_set is None: continue
        if expert in ts_set:
            sum_true += lat; sum_true_sq += lat*lat; n_true += 1
        else:
            sum_false += lat; sum_false_sq += lat*lat; n_false += 1

def stats(s, sq, n):
    if n == 0: return float('nan'), float('nan')
    mean = s / n
    var = sq / n - mean*mean
    return mean, var**0.5 if var > 0 else 0.0

mt, st = stats(sum_true, sum_true_sq, n_true)
mf, sf = stats(sum_false, sum_false_sq, n_false)
print(f"reads where expert WAS in the nearest true set:     n={n_true:>10}  mean latency={mt/1000:.2f} us  stdev={st/1000:.2f} us")
print(f"reads where expert was NOT in the nearest true set: n={n_false:>10}  mean latency={mf/1000:.2f} us  stdev={sf/1000:.2f} us")
print(f"ratio (false/true): {mf/mt:.3f}  (1.0 = no timing signal at all)")
