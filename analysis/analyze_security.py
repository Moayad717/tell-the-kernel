#!/usr/bin/env python3
"""Scores the page-cache timing probe of the security redo and applies the decision rules
of experiments/hardware-evaluation/plans/security-and-neighbour.md section 2 mechanically.

For one run, with the probe's timing.csv and the routing log experts.csv (ground truth):
  ratio      mean latency of reads of experts NOT in the nearest true set, over those in it (1.0 = no signal)
  precision  of the 8 lowest-latency experts of a layer within +-150 ms of each decode row, the share that
             the token really used
  baseline   the same prediction scored against a random other token's true set (what chance gives)
  advantage  precision - baseline, in percentage points. The scoring is the one of
             controller/score_timing_probe.py and score_timing_probe_topk.py, kept the same on purpose.

usage: python3 analysis/analyze_security.py [--csv OUT.csv]
       python3 analysis/analyze_security.py --dirs RUN_DIR [RUN_DIR ...]    score single folders
"""
import argparse
import csv
import glob
import os
import random
import re
import statistics as st
from bisect import bisect_left
from collections import defaultdict

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
P5 = os.path.join(ROOT, 'experiments', 'hardware-evaluation')
WINDOW_NS = 150_000_000


def score(run_dir):
    truth_rows = [r for r in csv.DictReader(open(os.path.join(run_dir, 'experts.csv'))) if r['phase'] == 'decode']
    by_layer = defaultdict(list)
    with open(os.path.join(run_dir, 'timing.csv')) as f:
        next(f)
        for line in f:
            p = line.rstrip('\n').split(',')
            if len(p) == 4:
                by_layer[int(p[1])].append((int(p[0]), int(p[2]), int(p[3])))
    for v in by_layer.values():
        v.sort()
    ts_only = {l: [x[0] for x in v] for l, v in by_layer.items()}
    # ratio: nearest true set per layer
    truth = defaultdict(list)
    for r in truth_rows:
        truth[int(r['layer'])].append((int(r['timestamp_ns']), frozenset(int(x) for x in r['expert_ids'].split())))
    for v in truth.values():
        v.sort(key=lambda x: x[0])
    truth_ts = {l: [t for t, _ in v] for l, v in truth.items()}
    s_true = n_true = s_false = n_false = 0
    for layer, reads in by_layer.items():
        lst = truth_ts.get(layer)
        if not lst:
            continue
        for ts, expert, lat in reads:
            i = bisect_left(lst, ts)
            if i >= len(lst):
                i = len(lst) - 1
            elif i > 0 and (lst[i] - ts) > (ts - lst[i - 1]):
                i -= 1
            if expert in truth[layer][i][1]:
                s_true += lat
                n_true += 1
            else:
                s_false += lat
                n_false += 1
    ratio = (s_false / n_false) / (s_true / n_true) if n_true and n_false else float('nan')
    # top-8 precision
    rnd = random.Random(2)
    prec, base = [], []
    for row in truth_rows:
        layer, t = int(row['layer']), int(row['timestamp_ns'])
        true_set = {int(x) for x in row['expert_ids'].split()}
        lst = ts_only.get(layer, [])
        window = by_layer.get(layer, [])[bisect_left(lst, t - WINDOW_NS):bisect_left(lst, t + WINDOW_NS)]
        if len(window) < 8:
            continue
        best = {}
        for _, expert, lat in window:
            if expert not in best or lat < best[expert]:
                best[expert] = lat
        pred = set(sorted(best, key=lambda e: best[e])[:8])
        prec.append(len(pred & true_set) / len(pred))
        other = rnd.choice(truth_rows)
        while other is row:
            other = rnd.choice(truth_rows)
        base.append(len(pred & {int(x) for x in other['expert_ids'].split()}) / len(pred))
    m = lambda x: 100 * sum(x) / len(x) if x else float('nan')
    return dict(ratio=ratio, precision=m(prec), baseline=m(base), reads=n_true + n_false, scored=len(prec), rows=len(truth_rows))


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def load():
    official = set()
    with open(os.path.join(P5, 'results', 'runs.csv')) as f:
        for r in csv.DictReader(f):
            if r['tag'] == 'official':
                official.add(r['run_id'])
    runs, rejected = [], []
    for rid in sorted(official):
        d = os.path.join(P5, 'data', rid)
        if not os.path.exists(os.path.join(d, 'timing.csv')):
            continue
        c = card(os.path.join(d, 'run_card.txt'))
        why = []
        if c.get('exit_code') != '0':
            why.append('exit code ' + c.get('exit_code', '?'))
        if int(c.get('model_file_cached_before_mib', '9999')) > 64:
            why.append('file not cold')
        if c.get('controller_cgroup_colocated') == 'no':
            why.append('controller outside cgroup')
        if c.get('arm') != 'S' and c.get('kernel_log_marker') != 'found':
            why.append('kernel log marker lost')
        if why:
            rejected.append((rid, why))
            continue
        s = score(d)
        runs.append(dict(arm=c['arm'] + c['budget_mib'], cap=int(c['cap_mib']), tok_s=float(c['tok_per_s']),
                         faults=int(c['major_faults']) / float(c['n_tokens']), **s))
    return runs, rejected


def spearman(x, y):
    def rank(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        for k, i in enumerate(o):
            r[i] = k
        return r
    rx, ry = rank(x), rank(y)
    mx, my = st.mean(rx), st.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else float('nan')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv')
    ap.add_argument('--dirs', nargs='*')
    a = ap.parse_args()
    if a.dirs:
        for d in a.dirs:
            s = score(d)
            print(f"{os.path.basename(d)}: ratio {s['ratio']:.2f}  precision {s['precision']:.1f}%  baseline {s['baseline']:.1f}%  "
                  f"({s['scored']}/{s['rows']} rows, {s['reads']} reads)")
        return
    runs, rejected = load()
    for rid, why in rejected:
        print('REJECTED', rid, why)
    keys = list(dict.fromkeys((r['arm'], r['cap']) for r in runs))
    S = {}
    print(f"{'setting':12}{'n':>2} {'tok/s':>6} {'faults/tok':>10} {'ratio':>6} {'precision %':>13} {'baseline %':>11} {'advantage pp':>13}")
    for k in keys:
        g = [r for r in runs if (r['arm'], r['cap']) == k]
        adv = [r['precision'] - r['baseline'] for r in g]
        S[k] = dict(n=len(g), tok=st.mean(r['tok_s'] for r in g), faults=st.mean(r['faults'] for r in g),
                    ratio=st.mean(r['ratio'] for r in g), prec=[r['precision'] for r in g], base=[r['baseline'] for r in g],
                    adv=st.mean(adv), adv_spread=max(adv) - min(adv))
        s = S[k]
        print(f"{k[0] + '@' + str(k[1]):12}{s['n']:>2} {s['tok']:>6.2f} {s['faults']:>10.0f} {s['ratio']:>6.2f} "
              f"{st.mean(s['prec']):>6.1f} ({min(s['prec']):.1f}-{max(s['prec']):.1f}) {st.mean(s['base']):>11.1f} "
              f"{s['adv']:>7.1f} (spread {s['adv_spread']:.1f})")

    def gap(x, y):
        """x clearly larger than y (advantage), by the spread rule"""
        return S[x]['adv'] - S[y]['adv'] > max(S[x]['adv_spread'], S[y]['adv_spread'])

    print('\nExpected outcomes (run plan section 2):')
    base = ('S0', 1254)
    if base in S:
        sb = S[base]
        print(f"  S1 stock at 1254 leaks above chance (every run's precision above its baseline): "
              f"{all(p > b for p, b in zip(sb['prec'], sb['base']))}")
        if ('S0', 2508) in S:
            print(f"  S2 a looser cap leaks less (advantage 2508 smaller than 1254 by the spread rule): {gap(base, ('S0', 2508))}")
        pol = [k for k in S if k[1] == 1254 and k != base]
        worse = [k for k in pol if gap(k, base)]
        print(f"  S4 no policy leaks more than stock at the same cap: {not worse}" + (f"  (more: {worse})" if worse else ''))
    ks = list(S)
    if len(ks) >= 4:
        rho = spearman([S[k]['faults'] for k in ks], [S[k]['adv'] for k in ks])
        print(f"  S3 leak advantage rises with faults per token across settings: Spearman {rho:.2f} (expected above 0.5)")
    if a.csv:
        with open(a.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['setting', 'cap_mib', 'n', 'tok_s', 'faults_per_token', 'latency_ratio', 'precision_pct', 'baseline_pct', 'advantage_pp'])
            for k, s in S.items():
                w.writerow([k[0], k[1], s['n'], f"{s['tok']:.3f}", f"{s['faults']:.0f}", f"{s['ratio']:.3f}",
                            f"{st.mean(s['prec']):.2f}", f"{st.mean(s['base']):.2f}", f"{s['adv']:.2f}"])


if __name__ == '__main__':
    main()
