#!/usr/bin/env python3
"""Reads the official runs of runner/sweep_models.sh and applies the decision rules of
experiments/hardware-evaluation/plans/model-study.md mechanically.

Arms: S stock, L the order-of-use lock list of the simple-fixes study, K the same without the sparsely read
tables. A difference counts only if the gap between two means is larger than the larger of their
spreads (max - min of the 3 repetitions). A run counts only if its card shows exit code 0 and a
cold model file at the start.

usage: python3 analysis/analyze_models.py [--csv OUT.csv]
"""
import argparse
import csv
import os
import re
import statistics as st

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
P5 = os.path.join(ROOT, 'experiments', 'hardware-evaluation')
# key -> (file name stem in the run id, size in MiB), caps as in runner/sweep_models.sh
MODELS = {
    'tinyllama': 'tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf', 'qwen3_1_7b': 'Qwen3-1.7B-Q4_K_M.gguf',
    'qwen3_4b': 'Qwen3-4B-Q4_K_M.gguf', 'qwen35_4b': 'Qwen3.5-4B-Q4_K_M.gguf',
    'qwen3': 'Qwen3-8B-Q4_K_M.gguf', 'qwen35_9b': 'Qwen3.5-9B-Q4_K_M.gguf',
    'gemma4_e4b': 'gemma-4-E4B-it-Q4_K_M.gguf'}
UNTIED = ('tinyllama', 'qwen3', 'qwen35_9b')


def card(path):
    d = {}
    for line in open(path, errors='replace'):
        m = re.match(r'^([A-Za-z_ .]+):\s*(.*)$', line)
        if m:
            d[m.group(1).strip()] = m.group(2).strip()
    return d


def load(pct):
    official = set()
    with open(os.path.join(P5, 'results', 'runs.csv')) as f:
        for r in csv.DictReader(f):
            if r['tag'] == 'official':
                official.add(r['run_id'])
    # only the runs of this sweep: other sweeps on the same models (lock fraction, other prompts) share the folder
    done_name = 'sweep_models_done.txt' if pct == 70 else f'sweep_models_done_cap{pct}.txt'
    done_path = os.path.join(P5, 'data', done_name)
    if os.path.exists(done_path):
        with open(done_path) as f:
            official &= {line.split()[-1] for line in f if line.strip()}
    runs, rejected = [], []
    for rid in sorted(official):
        key = next((k for k, fn in MODELS.items() if f'_{fn}_cap' in rid), None)
        if key is None or '_arm' in rid:
            continue
        size = os.path.getsize(os.path.expanduser(f'~/models/{MODELS[key]}')) // 1048576
        if f'_cap{size * pct // 100}mib_' not in rid:
            continue
        m = re.search(r'_pin\d+mib_([KL])_r\d+$', rid)
        arm = m.group(1) if m else 'S'
        if arm == 'S' and '_pin' in rid:
            continue
        path = os.path.join(P5, 'data', rid, 'run_card.txt')
        if not os.path.exists(path):
            continue
        c = card(path)
        n = float(c['n_tokens'])
        why = []
        if c.get('exit_code') != '0':
            why.append('exit code ' + c.get('exit_code', '?'))
        if int(c.get('model_file_cached_before_mib', '9999')) > 64:
            why.append('file not cold')
        if c.get('tok_per_s', 'NA') == 'NA':
            why.append('no speed')
        if why:
            rejected.append((rid, why))
            continue
        runs.append(dict(model=key, arm=arm, tok_s=float(c['tok_per_s']), faults=int(c['major_faults']) / n,
                         read_mib=float(c['read_mib']) / n))
    return runs, rejected


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--csv')
    ap.add_argument('--cap-pct', type=int, default=70, help='cap as a percent of the model file')
    a = ap.parse_args()
    runs, rejected = load(a.cap_pct)
    for rid, why in rejected:
        print('REJECTED', rid, why)
    stats = {}
    print(f"{'model':12}{'arm':>4}{'n':>3} {'tok/s':>7} {'min-max':>12} {'x stock':>8} {'faults/tok':>11} {'MiB/tok':>8}")
    for key in MODELS:
        base = None
        for arm in ('S', 'L', 'K'):
            g = [r for r in runs if r['model'] == key and r['arm'] == arm]
            if not g:
                continue
            t = [r['tok_s'] for r in g]
            s = stats[(key, arm)] = dict(mean=st.mean(t), spread=max(t) - min(t), n=len(g),
                                         faults=st.mean(r['faults'] for r in g), read=st.mean(r['read_mib'] for r in g))
            base = base or s['mean']
            print(f"{key:12}{arm:>4}{len(g):>3} {s['mean']:>7.2f} {min(t):>5.2f}-{max(t):<5.2f} {s['mean'] / base:>8.2f} "
                  f"{s['faults']:>11.0f} {s['read']:>8.0f}")

    def cmp(key, x, y):
        sx, sy = stats[(key, x)], stats[(key, y)]
        gap, tol = sx['mean'] - sy['mean'], max(sx['spread'], sy['spread'])
        return 'faster' if gap > tol else 'slower' if gap < -tol else 'same'

    print('\nExpected outcomes (run plan, section 3), judged by the spread rule:')
    done = [k for k in MODELS if (k, 'S') in stats and (k, 'K') in stats]
    for k in done:
        gain = stats[(k, 'K')]['mean'] / stats[(k, 'S')]['mean']
        print(f"  M1 {k:11} K vs stock: {cmp(k, 'K', 'S'):6} x{gain:.2f}   M3 within 1.4 to 2.0: {1.4 <= gain <= 2.0}")
    for k in UNTIED:
        if (k, 'L') in stats and (k, 'K') in stats:
            print(f"  M2 {k:11} K vs L: {cmp(k, 'K', 'L'):6} x{stats[(k, 'K')]['mean'] / stats[(k, 'L')]['mean']:.2f}")
    vm = {('tinyllama', 'L'): 1.59, ('tinyllama', 'K'): 1.75, ('qwen3_1_7b', 'K'): 1.52, ('qwen3_4b', 'K'): 1.87,
          ('qwen35_4b', 'K'): 1.81}
    for (k, arm), want in vm.items():
        if (k, arm) in stats and (k, 'S') in stats:
            got = stats[(k, arm)]['mean'] / stats[(k, 'S')]['mean']
            print(f"  M4 {k:11} {arm} VM said x{want:.2f}, hardware x{got:.2f}: {'within 0.15' if abs(got - want) <= 0.15 else 'OFF'}")
    if a.csv:
        with open(a.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['model', 'arm', 'n', 'tok_s_mean', 'tok_s_spread', 'faults_per_token', 'read_mib_per_token'])
            for (k, arm), s in stats.items():
                w.writerow([k, arm, s['n'], f"{s['mean']:.3f}", f"{s['spread']:.3f}", f"{s['faults']:.0f}", f"{s['read']:.1f}"])


if __name__ == '__main__':
    main()
