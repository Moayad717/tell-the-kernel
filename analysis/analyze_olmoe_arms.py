#!/usr/bin/env python3
"""Reads the official hardware runs (experiments/hardware-evaluation/data/*_arm*) and applies the
decision rules of experiments/hardware-evaluation/plans/olmoe-arms.md, sections 6 and 9, mechanically.

A run counts only if: exit code 0, tag official, model file cold at the start (64 MiB or
less cached), controller in the model's cgroup (controller arms), kernel log marker found
and no trouble lines. A difference between two arms counts only if the gap between their
means is larger than the larger of their two spreads (max - min over the 3 reps).

usage: python3 analysis/analyze_olmoe_arms.py [--csv OUT.csv]
"""
import argparse
import csv
import glob
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
DATA = os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'data')
RUNS = os.path.join(ROOT, 'experiments', 'hardware-evaluation', 'results', 'runs.csv')
N_TOKENS = 120


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def load():
    official = set()
    with open(RUNS) as f:
        for r in csv.DictReader(f):
            if r['tag'] == 'official':
                official.add(r['run_id'])
    # only the runs of the sweep itself: the security and neighbour sweeps use the same
    # arms with a probe or a neighbour running beside the model, so they are not comparable
    sweep = set()
    with open(os.path.join(DATA, 'sweep_olmoe_arms_done.txt')) as f:
        for line in f:
            sweep.add(line.split()[-1])
    runs, rejected = [], []
    for d in sorted(glob.glob(os.path.join(DATA, '*_arm*'))):
        rid = os.path.basename(d)
        if rid not in official or rid not in sweep:
            continue
        c = card(os.path.join(d, 'run_card.txt'))
        arm = c.get('arm', '?') + c.get('budget_mib', '')
        why = []
        if c.get('exit_code') != '0':
            why.append('exit code ' + c.get('exit_code', '?'))
        if int(c.get('model_file_cached_before_mib', '9999')) > 64:
            why.append('file not cold')
        if c.get('controller_cgroup_colocated', 'NA') == 'no':
            why.append('controller outside cgroup')
        if c.get('arm') != 'S' and c.get('kernel_log_marker') != 'found':
            why.append('kernel log marker lost')
        kl = os.path.join(d, 'kernel_log.txt')
        if os.path.exists(kl) and re.search(r'out of memory|oom-kill|BUG:|WARNING:', open(kl).read(), re.I):
            why.append('kernel log shows trouble')
        if 'tok_per_s' not in c or c['tok_per_s'] == 'NA':
            why.append('no speed')
        if why:
            rejected.append((rid, why))
            continue
        runs.append(dict(
            arm=arm, run=rid, tok_s=float(c['tok_per_s']), faults=int(c['major_faults']) / N_TOKENS,
            read_mib=float(c['read_mib']) / N_TOKENS,
            released=float(c['controller_released_by_kernel']) / N_TOKENS if 'controller_released_by_kernel' in c else 0.0,
            pinned=float(c.get('controller_max_pinned_mib', 0))))
    return runs, rejected


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv')
    a = ap.parse_args()
    runs, rejected = load()
    for rid, why in rejected:
        print('REJECTED', rid, why)
    arms = list(dict.fromkeys(r['arm'] for r in runs))
    S = {k: [r[k] for r in runs if r['arm'] == 'S0'] for k in ('tok_s', 'faults', 'read_mib')}
    base = {k: st.mean(v) for k, v in S.items()}
    stats = {}
    print(f"{'arm':6}{'n':>2} {'tok/s mean':>10} {'min-max':>12} {'x stock':>8} {'faults/tok':>11} {'x stock':>8} {'MiB/tok':>8} {'rel/tok':>8}")
    for arm in arms:
        g = [r for r in runs if r['arm'] == arm]
        t = [r['tok_s'] for r in g]
        f = [r['faults'] for r in g]
        m = [r['read_mib'] for r in g]
        stats[arm] = dict(mean=st.mean(t), spread=max(t) - min(t), n=len(g), faults=st.mean(f), read=st.mean(m),
                          rel=st.mean(r['released'] for r in g))
        print(f"{arm:6}{len(g):>2} {st.mean(t):>10.2f} {min(t):>5.2f}-{max(t):<5.2f} {st.mean(t) / base['tok_s']:>8.2f} "
              f"{st.mean(f):>11.0f} {st.mean(f) / base['faults']:>8.2f} {st.mean(m):>8.0f} {stats[arm]['rel']:>8.1f}")

    def cmp(x, y):
        """'faster' if x is clearly faster than y, 'slower', or 'same' (inside the spread)."""
        gap = stats[x]['mean'] - stats[y]['mean']
        tol = max(stats[x]['spread'], stats[y]['spread'])
        return 'faster' if gap > tol else 'slower' if gap < -tol else 'same'

    print('\nExpected outcomes written before the runs (run plan section 9), judged by the spread rule:')
    chk = [
        ('E1 P242 faster than S', cmp('P242', 'S0') == 'faster'),
        ('E1 P465 not faster than S', cmp('P465', 'S0') != 'faster'),
        ('E2 H58 not faster than P242', cmp('H58', 'P242') != 'faster'),
        ('E3 D300 slower than S', cmp('D300', 'S0') == 'slower'),
        ('E3 D465 slower than S', cmp('D465', 'S0') == 'slower'),
        ('E3 D930 slower than S', cmp('D930', 'S0') == 'slower'),
        ('E3 D465 slower than D300', cmp('D465', 'D300') == 'slower'),
        ('E3 D930 slower than D465', cmp('D930', 'D465') == 'slower'),
        ('E4 G465 faster than D465', cmp('G465', 'D465') == 'faster'),
        ('E4 G930 faster than D930', cmp('G930', 'D930') == 'faster'),
        ('E4 G465 slower than S', cmp('G465', 'S0') == 'slower'),
        ('E4 G930 slower than S', cmp('G930', 'S0') == 'slower'),
        ('E4 G300 not faster than D300', cmp('G300', 'D300') != 'faster'),
        ('E5 A465 equals S', cmp('A465', 'S0') == 'same'),
    ]
    for name, ok in chk:
        print(f"  {'held ' if ok else 'FAILED'}  {name}")

    print('\nPre-registered hypotheses (section 1):')
    print(f"  H1 at 465 valve ~ no valve: G465 vs D465 is '{cmp('G465', 'D465')}'  "
          f"-> {'supported' if cmp('G465', 'D465') == 'same' else 'not supported'}")
    lost = stats['S0']['mean'] - stats['D930']['mean']
    got = stats['G930']['mean'] - stats['D930']['mean']
    print(f"  H2 at 930: D930 vs S is '{cmp('D930', 'S0')}'; valve recovers {100 * got / lost:.0f}% of the loss "
          f"(G930 is '{cmp('G930', 'S0')}' than stock)")
    for ref in ('P465', 'P242'):
        best = max(('G300', 'G465', 'G930', 'A465'), key=lambda x: stats[x]['mean'])
        print(f"  H3 best group arm ({best}, {stats[best]['mean']:.2f}) vs {ref} ({stats[ref]['mean']:.2f}): "
              f"'{cmp(best, ref)}' -> {'supported' if cmp(best, ref) != 'slower' else 'not supported'}")

    print("\nModeling's predicted faults against stock (B5), against measured:")
    pred = {'P465': '1.01', 'D300': '0.92', 'D465': '1.62', 'G465': '1.62', 'D930': '1.73', 'G930': '1.78-1.83'}
    for arm, p in pred.items():
        print(f"  {arm:5} predicted {p:>9}   measured {stats[arm]['faults'] / base['faults']:.2f}")
    if a.csv:
        with open(a.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['arm', 'n', 'tok_s_mean', 'tok_s_spread', 'speed_vs_stock', 'faults_per_token', 'faults_vs_stock',
                        'read_mib_per_token', 'released_per_token'])
            for arm in arms:
                s = stats[arm]
                w.writerow([arm, s['n'], f"{s['mean']:.3f}", f"{s['spread']:.3f}", f"{s['mean'] / base['tok_s']:.3f}",
                            f"{s['faults']:.0f}", f"{s['faults'] / base['faults']:.3f}", f"{s['read']:.1f}", f"{s['rel']:.2f}"])


if __name__ == '__main__':
    main()
