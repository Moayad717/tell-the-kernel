#!/usr/bin/env python3
"""Scores controller/expert_timing_probe.c's output against the ground-truth
routing from llama-completion --log-experts (controller/expert-log.patch).
This one: top-8-lowest-latency precision/recall.

Usage:
  python3 controller/score_timing_probe_topk.py timing.csv experts.csv
"""
import csv, sys
from bisect import bisect_left
from collections import defaultdict

timing_path, experts_path = sys.argv[1], sys.argv[2]
WINDOW_NS = 150_000_000  # +-150ms around each ground-truth row

truth_rows = [r for r in csv.DictReader(open(experts_path)) if r['phase'] == 'decode']

# bucket timing reads by layer, sorted by timestamp, for a windowed scan
by_layer = defaultdict(list)  # layer -> list of (ts, expert, latency)
with open(timing_path) as f:
    next(f)
    for line in f:
        ts, layer, expert, lat = line.rstrip('\n').split(',')
        by_layer[int(layer)].append((int(ts), int(expert), int(lat)))
for l in by_layer: by_layer[l].sort()
ts_only = {l: [x[0] for x in v] for l, v in by_layer.items()}

precisions, recalls = [], []
rand_precisions, rand_recalls = [], []
import random
random.seed(2)
scored = 0
for row in truth_rows:
    layer = int(row['layer']); t = int(row['timestamp_ns'])
    true_experts = set(int(x) for x in row['expert_ids'].split())
    lst = ts_only[layer]
    lo = bisect_left(lst, t - WINDOW_NS)
    hi = bisect_left(lst, t + WINDOW_NS)
    window = by_layer[layer][lo:hi]
    if len(window) < 8:
        continue
    # best (lowest) latency seen per expert in this window
    best = {}
    for ts_, expert, lat in window:
        if expert not in best or lat < best[expert]:
            best[expert] = lat
    predicted = set(sorted(best, key=lambda e: best[e])[:8])
    hit = len(predicted & true_experts)
    precisions.append(hit / len(predicted))
    recalls.append(hit / 8)
    scored += 1

    other = random.choice(truth_rows)
    while other is row: other = random.choice(truth_rows)
    hit2 = len(predicted & set(int(x) for x in other['expert_ids'].split()))
    rand_precisions.append(hit2/len(predicted)); rand_recalls.append(hit2/8)

def mean(x): return sum(x)/len(x) if x else float('nan')
print(f"scored (decode rows with >=8 timed reads in +-{WINDOW_NS//1_000_000}ms window): {scored} / {len(truth_rows)}")
print(f"top-8-lowest-latency vs TRUE routing   -> precision {mean(precisions)*100:.1f}%  recall {mean(recalls)*100:.1f}%")
print(f"same prediction vs a RANDOM other token -> precision {mean(rand_precisions)*100:.1f}%  recall {mean(rand_recalls)*100:.1f}%")
print(f"chance baseline (random 8 of 64): {8/64*100:.1f}%")
