#!/usr/bin/env python3
"""Checks whether Linux evicts OLMoE experts as whole units by accident,
or partially (some of an expert's pages evicted, some kept).

This is the kill test for the "group-aware residency" idea: if Linux already
treats experts as coherent units most of the time, explicit grouping buys
little. If evictions are frequently partial, that is real, measured waste
page-level reclaim causes, and a grouping mechanism has something real to fix.

Dependency-free (no pandas/numpy), reads the trace once, streaming.

Usage:
  python3 analysis/expert_eviction_atomicity.py \
      --trace experiments/page-traces/data/<run>/page_reads.csv.gz \
      --expert-map experiments/page-traces/results/maps/expert_map_olmoe.csv
"""

import argparse
import csv
import gzip
from bisect import bisect_right
from collections import defaultdict


def load_expert_ranges(path):
    """Sorted list of (start, end, layer, expert_id), for a binary-search lookup."""
    ranges = []
    with open(path, encoding='utf-8') as f:
        for row in csv.DictReader(f):
            start = int(row['file_offset'])
            end = start + int(row['length'])
            ranges.append((start, end, int(row['layer']), int(row['expert_id'])))
    ranges.sort()
    return ranges


def find_expert(ranges, starts, offset):
    """Which expert (if any) owns this offset. starts is the parallel list of range starts."""
    i = bisect_right(starts, offset) - 1
    if i < 0:
        return None
    start, end, layer, expert_id = ranges[i]
    if start <= offset < end:
        return (layer, expert_id)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--trace', required=True)
    ap.add_argument('--expert-map', required=True)
    a = ap.parse_args()

    ranges = load_expert_ranges(a.expert_map)
    starts = [r[0] for r in ranges]

    # resident[expert] = set of currently-resident file_offsets belonging to it
    resident = defaultdict(set)
    # group by token, not by exact timestamp: the real question is whether
    # one token's worth of processing evicts a whole expert or only part of
    # it, not whether two evict rows share an identical nanosecond
    pending_evicts = defaultdict(set)  # expert -> set of offsets evicted this token
    last_token = None

    fractions = []  # one entry per (expert, token): fraction of its resident set evicted that token

    def flush_token():
        for expert, evicted_offsets in pending_evicts.items():
            before = resident[expert]
            if not before:
                continue
            frac = len(evicted_offsets & before) / len(before)
            fractions.append(frac)
            resident[expert] = before - evicted_offsets
        pending_evicts.clear()

    n_rows = 0
    with gzip.open(a.trace, 'rt') as f:
        header = f.readline()
        for line in f:
            n_rows += 1
            parts = line.rstrip('\n').split(',')
            token_index = parts[2]
            offset = int(parts[3])
            kind = parts[6]

            if token_index != last_token:
                flush_token()
                last_token = token_index

            expert = find_expert(ranges, starts, offset)
            if expert is None:
                continue

            if kind == 'add':
                resident[expert].add(offset)
            elif kind == 'evict':
                pending_evicts[expert].add(offset)

    flush_token()

    fractions.sort()
    n = len(fractions)
    if n == 0:
        print('No expert-owned eviction events found. Check the expert map matches this model.')
        return

    def pct(p):
        return fractions[int(p * (n - 1))]

    whole = sum(1 for x in fractions if x >= 0.99)
    none_ = sum(1 for x in fractions if x <= 0.01)
    partial = n - whole - none_

    print(f'rows read: {n_rows}')
    print(f'expert eviction bursts: {n}')
    print(f'  evicted ~100% of the expert\'s resident pages: {whole} ({whole/n*100:.1f}%)')
    print(f'  evicted ~0% (shouldn\'t happen, check logic): {none_} ({none_/n*100:.1f}%)')
    print(f'  evicted a PARTIAL fraction (real waste): {partial} ({partial/n*100:.1f}%)')
    print(f'  median fraction evicted: {pct(0.5):.3f}')
    print(f'  10th/90th percentile: {pct(0.1):.3f} / {pct(0.9):.3f}')


if __name__ == '__main__':
    main()
