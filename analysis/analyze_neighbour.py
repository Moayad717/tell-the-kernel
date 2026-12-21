#!/usr/bin/env python3
"""Scores the neighbour test (runner/sweep_security_neighbour.sh neighbour) and applies the decision rules of
experiments/hardware-evaluation/plans/security-and-neighbour.md section 3 mechanically.

Settings: an arm of the comparison, with or without an unrelated reader in its own 1 GiB cgroup
(the control S- has none). A difference counts only if the gap between two means is larger than the
larger of their spreads (max - min over the runs).

usage: python3 analysis/analyze_neighbour.py [--csv OUT.csv]
"""
import argparse
import csv
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
P5 = os.path.join(ROOT, 'experiments', 'hardware-evaluation')


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv')
    a = ap.parse_args()
    done = os.path.join(P5, 'data', 'sweep_neighbour_done.txt')
    runs = []
    for line in open(done):
        rid = line.split()[-1]
        c = card(os.path.join(P5, 'data', rid, 'run_card.txt'))
        if c.get('exit_code') != '0' or int(c.get('model_file_cached_before_mib', '9999')) > 64:
            print('REJECTED', rid)
            continue
        nb = c.get('neighbour') == '1'
        runs.append(dict(key=c['arm'] + c['budget_mib'] + ('N' if nb else '-'), tok_s=float(c['tok_per_s']),
                         faults=int(c['major_faults']) / float(c['n_tokens']),
                         rel=float(c.get('controller_released_by_kernel', 0)) / max(float(c.get('controller_tokens', 1)), 1),
                         nb_mibs=float(c['neighbour_bytes']) / 1048576 / float(c['neighbour_seconds']) if nb else 0.0))
    keys = list(dict.fromkeys(r['key'] for r in runs))
    S = {}
    print(f"{'setting':8}{'n':>2} {'tok/s':>6} {'min-max':>12} {'faults/tok':>10} {'released/tok':>12} {'neighbour MiB/s':>16}")
    for k in keys:
        g = [r for r in runs if r['key'] == k]
        t = [r['tok_s'] for r in g]
        n = [r['nb_mibs'] for r in g]
        S[k] = dict(t=st.mean(t), ts=max(t) - min(t), n=st.mean(n), ns=max(n) - min(n), rel=st.mean(r['rel'] for r in g))
        print(f"{k:8}{len(g):>2} {S[k]['t']:>6.2f} {min(t):>5.2f}-{max(t):<5.2f} {st.mean(r['faults'] for r in g):>10.0f} "
              f"{S[k]['rel']:>12.1f} {(st.mean(n) if k.endswith('N') else float('nan')):>16.1f}")

    def cmp(x, y, key='t', sp='ts'):
        gap, tol = S[x][key] - S[y][key], max(S[x][sp], S[y][sp])
        return 'higher' if gap > tol else 'lower' if gap < -tol else 'same'

    print('\nExpected outcomes (run plan section 3):')
    if 'S0N' in S and 'S0-' in S:
        print(f"  N1 a neighbour slows stock: S+neighbour vs S control is '{cmp('S0N', 'S0-')}' (expected lower)")
    if 'P242N' in S and 'S0N' in S:
        print(f"  N2 the dense lock still wins next to a neighbour: P242 vs S, both with neighbour, is '{cmp('P242N', 'S0N')}' (expected higher)")
    for k in ('G465N', 'G930N'):
        if k in S:
            print(f"  N3 {k} releases {S[k]['rel']:.1f} experts per token (the runs without a neighbour: about 15 at 465 and 930): "
                  f"within 20% of 15 = {abs(S[k]['rel'] - 15) <= 3}")
    for k in ('P242N', 'D465N', 'G465N', 'G930N'):
        if k in S and 'S0N' in S:
            print(f"  N4 neighbour throughput with the model under {k} vs under stock: '{cmp(k, 'S0N', 'n', 'ns')}' (expected same or higher)")
    if a.csv:
        with open(a.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['setting', 'tok_s', 'tok_s_spread', 'released_per_token', 'neighbour_mib_s'])
            for k, s in S.items():
                w.writerow([k, f"{s['t']:.3f}", f"{s['ts']:.3f}", f"{s['rel']:.2f}", f"{s['n']:.1f}"])


if __name__ == '__main__':
    main()
